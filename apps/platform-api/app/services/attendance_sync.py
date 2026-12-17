"""attendance_sync service - incremental pull from signin system.

The platform pulls attendance data from the signin system (cloud function)
via machine-to-machine API using SIGNIN_SERVICE_API_KEY.

Flow:
1. GET /ops/v1/attendance/sessions?cursor=... → sessions
2. GET /ops/v1/attendance/records?cursor=... → records
3. Upsert into attendance_event_groups, attendance_sessions, attendance_records
4. Calculate scores for each record
5. Track sync state in attendance_sync_runs
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx

from app.core.settings import get_settings
from app.db import execute, fetch_one, transaction
from app.services.attendance_scoring import (
    normalize_activity_type,
    score_is_applicable,
    upsert_score_record,
)


class DeletedAttendanceEvent(ValueError):
    """A retained deletion marker must never be resurrected by a source pull."""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _db_datetime(value: Any) -> str | None:
    """Normalize external ISO timestamps for MySQL DATETIME columns."""
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value).strip()
        try:
            parsed = datetime.fromisoformat(
                f"{text[:-1]}+00:00" if text.endswith(("Z", "z")) else text
            )
        except ValueError:
            return text
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(UTC).replace(tzinfo=None)
    return parsed.isoformat(sep=" ", timespec="microseconds")


def _score_is_applicable(
    member_id: int | None, score_eligible: bool, activity_type: str | None
) -> bool:
    """Backward-compatible wrapper for the shared scoring eligibility rule."""
    return score_is_applicable(member_id, score_eligible, activity_type)


def _normalize_attendance_status(record_data: dict[str, Any]) -> str:
    """Normalize source check-in fields without losing the source attendance fact."""
    raw_status = record_data.get("attendance_status") or record_data.get("checkin_status")
    if raw_status in (None, ""):
        return "PRESENT" if bool(record_data.get("checked_in")) else "ABSENT"

    normalized = str(raw_status).strip().upper()
    aliases = {
        "已签到": "PRESENT",
        "签到": "PRESENT",
        "CHECKED_IN": "PRESENT",
        "CHECKED-IN": "PRESENT",
        "LATE": "PRESENT",
        "迟到": "PRESENT",
        "未签到": "ABSENT",
        "REGISTERED_ABSENT": "ABSENT",
        "NOT_REGISTERED": "ABSENT",
        "人工签到": "MANUAL_PRESENT",
        "MANUAL": "MANUAL_PRESENT",
    }
    normalized = aliases.get(normalized, normalized)
    if normalized not in {
        "PRESENT",
        "ABSENT",
        "LEAVE",
        "MANUAL_PRESENT",
        "INVALIDATED",
        "UNMATCHED",
    }:
        return "PRESENT" if bool(record_data.get("checked_in")) else "ABSENT"
    return normalized


def _sync_run_start(source_key: str, cursor_before: str | None) -> int:
    now = _now()
    with transaction() as connection:
        cursor = execute(
            connection,
            "INSERT INTO attendance_sync_runs"
            "(source_key, cursor_before, status, started_at) "
            "VALUES (?, ?, 'RUNNING', ?)",
            (source_key, cursor_before, now),
        )
        return cursor.lastrowid


def _sync_run_finish(
    run_id: int,
    *,
    cursor_after: str | None,
    received_sessions: int,
    received_records: int,
    inserted: int,
    updated: int,
    ignored: int,
    errors: int,
    status: str = "SUCCESS",
    error_summary: str | None = None,
) -> None:
    now = _now()
    with transaction() as connection:
        execute(
            connection,
            "UPDATE attendance_sync_runs SET cursor_after=?, received_sessions=?, "
            "received_records=?, inserted_count=?, updated_count=?, ignored_count=?, "
            "error_count=?, status=?, finished_at=?, error_summary=? WHERE id=?",
            (
                cursor_after, received_sessions, received_records,
                inserted, updated, ignored, errors,
                status, now, error_summary, run_id,
            ),
        )


def _upsert_event_group(
    connection, *, source_key: str, external_group_id: str, group_data: dict, now: str
) -> int:
    deleted = execute(connection, "SELECT id FROM attendance_event_groups "
                      "WHERE source_key=? AND external_group_id=? AND status='DELETED'",
                      (source_key, external_group_id)).fetchone()
    if deleted:
        raise DeletedAttendanceEvent("活动已删除")
    org_unit_id = str(group_data.get("org_unit_id") or "").strip()
    event_date = group_data.get("event_date")
    if not external_group_id:
        raise ValueError("签到场次缺少 external_group_id")
    if not org_unit_id:
        raise ValueError(f"签到活动 {external_group_id} 缺少 org_unit_id")
    if not event_date:
        raise ValueError(f"签到活动 {external_group_id} 缺少 event_date")
    org_exists = execute(
        connection, "SELECT id FROM org_units WHERE id=?", (org_unit_id,)
    ).fetchone()
    if not org_exists:
        raise ValueError(f"签到活动组织不存在: {org_unit_id}")
    existing = execute(
        connection,
        "SELECT id FROM attendance_event_groups "
        "WHERE source_key=? AND external_group_id=?",
        (source_key, external_group_id),
    ).fetchone()
    fields = {
        "org_unit_id": org_unit_id,
        "study_org_unit_id": group_data.get("study_org_unit_id"),
        "title": group_data.get("title"),
        "activity_type": normalize_activity_type(group_data.get("activity_type")),
        "event_date": event_date,
        "status": str(group_data.get("status") or "ACTIVE").upper(),
        "source_updated_at": _db_datetime(group_data.get("updated_at")),
        "updated_at": now,
    }
    if existing:
        group_id = existing["id"] if hasattr(existing, "keys") else existing[0]
        set_clause = ", ".join(f"{k}=?" for k in fields)
        execute(
            connection,
            f"UPDATE attendance_event_groups SET {set_clause} WHERE id=?",
            (*fields.values(), group_id),
        )
        return group_id
    cursor = execute(
        connection,
        "INSERT INTO attendance_event_groups"
        "(source_key, external_group_id, org_unit_id, study_org_unit_id, title, "
        "activity_type, event_date, status, source_updated_at, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            source_key, external_group_id, fields["org_unit_id"],
            fields["study_org_unit_id"], fields["title"],
            fields["activity_type"], fields["event_date"],
            fields["status"], fields["source_updated_at"],
            now, now,
        ),
    )
    return cursor.lastrowid


def _upsert_session(
    connection, *, event_group_id: int, session_data: dict, now: str
) -> int:
    external_session_id = session_data.get("external_session_id", session_data.get("session_id"))
    existing = execute(
        connection,
        "SELECT id FROM attendance_sessions "
        "WHERE event_group_id=? AND external_session_id=?",
        (event_group_id, external_session_id),
    ).fetchone() if external_session_id else None

    fields = {
        "session_code": str(session_data.get("session_code") or "MORNING").upper(),
        "session_name": session_data.get("session_name"),
        "session_order": session_data.get("session_order", 0),
        "checkin_start_at": _db_datetime(session_data.get("checkin_start_at")),
        "scheduled_start_at": _db_datetime(session_data.get("scheduled_start_at")),
        "scheduled_end_at": _db_datetime(session_data.get("scheduled_end_at")),
        "checkin_end_at": _db_datetime(session_data.get("checkin_end_at")),
        "status": str(session_data.get("status") or "ACTIVE").upper(),
        "source_revision": session_data.get("revision"),
        "source_updated_at": _db_datetime(session_data.get("updated_at")),
        "finalized_at": _db_datetime(session_data.get("finalized_at")),
        "updated_at": now,
    }
    if existing:
        session_id = existing["id"] if hasattr(existing, "keys") else existing[0]
        set_clause = ", ".join(f"{k}=?" for k in fields)
        execute(
            connection,
            f"UPDATE attendance_sessions SET {set_clause} WHERE id=?",
            (*fields.values(), session_id),
        )
        return session_id
    cursor = execute(
        connection,
        "INSERT INTO attendance_sessions"
        "(event_group_id, external_session_id, session_code, session_name, session_order, "
        "checkin_start_at, scheduled_start_at, scheduled_end_at, checkin_end_at, "
        "status, source_revision, source_updated_at, finalized_at, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            event_group_id, external_session_id, fields["session_code"],
            fields["session_name"], fields["session_order"],
            fields["checkin_start_at"], fields["scheduled_start_at"],
            fields["scheduled_end_at"], fields["checkin_end_at"],
            fields["status"], fields["source_revision"],
            fields["source_updated_at"], fields["finalized_at"],
            now, now,
        ),
    )
    return cursor.lastrowid


def _upsert_record(
    connection, *, session_id: int, record_data: dict, now: str
) -> tuple[int, bool, int | None, str, bool]:
    """Upsert a record and return its effective scoring identity and status."""
    from app.services.attendance_confirmation import lock_group
    parent = execute(connection, "SELECT event_group_id FROM attendance_sessions WHERE id=?", (session_id,)).fetchone()
    if parent:
        lock_group(connection, parent['event_group_id'])
    external_record_id = record_data.get("external_record_id") or record_data.get("record_id")
    existing = None
    if external_record_id:
        existing = execute(
            connection,
            "SELECT id, source_revision, member_id, member_code_snapshot, participant_type, "
            "attendance_status, score_eligible, checked_at, checkin_source "
            "FROM attendance_records "
            "WHERE attendance_session_id=? AND external_record_id=?",
            (session_id, external_record_id),
        ).fetchone()

    # Check revision: skip if incoming revision is older
    incoming_revision = record_data.get("revision")
    if existing and incoming_revision is not None:
        existing_rev = existing["source_revision"]
        if existing_rev is not None and int(incoming_revision) < int(existing_rev):
            record_data["checked_at"] = existing["checked_at"]
            return (
                existing["id"],
                False,
                existing["member_id"],
                existing["attendance_status"],
                bool(existing["score_eligible"]),
            )

    member_id = record_data.get("member_id")
    member_code = str(record_data.get("member_code") or "").strip()
    if member_id:
        matched = execute(
            connection, "SELECT id FROM members WHERE id=?", (member_id,)
        ).fetchone()
        member_id = matched["id"] if matched else None
    elif member_code:
        matched = execute(
            connection, "SELECT id FROM members WHERE member_code=?", (member_code,)
        ).fetchone()
        member_id = matched["id"] if matched else None

    participant_type = str(record_data.get("participant_type") or "MEMBER").upper()
    attendance_status = _normalize_attendance_status(record_data)
    checked_at = _db_datetime(record_data.get("checked_at"))
    if (
        existing and existing["member_id"] and checked_at
        and existing["participant_type"] == participant_type == "MEMBER"
        and existing["attendance_status"] == attendance_status == "PRESENT"
        and existing["checkin_source"] == record_data.get("checkin_source") == "MANUAL"
        and _db_datetime(existing["checked_at"]) == checked_at
        and record_data.get("member_identity_source") == "MANUAL_REGISTRATION_LOOKUP"
    ):
        # A later rename or change of phone must not move a previously linked
        # check-in. A stable source ID or an explicit staff relink can correct it.
        member_id = existing["member_id"]
        member_code = existing["member_code_snapshot"]
    # Revoking a manually matched scan can remove its only source identity.
    # Keep the linked member so the original provisional score is zeroed.
    if (existing and existing["member_id"] and record_data.get("attendance_voided")
            and attendance_status == "ABSENT" and participant_type == "MEMBER"):
        member_id = existing["member_id"]
        member_code = existing["member_code_snapshot"]
    score_eligible = bool(record_data.get("score_eligible", True))
    if participant_type == "MEMBER" and member_id is None:
        # Keep the source check-in fact for raw 签到率. The unresolved identity
        # is still fail-closed for class/center participation and scoring because
        # both require member_id and organization relations.
        score_eligible = False

    fields = {
        "external_registration_id": record_data.get("external_registration_id"),
        "member_id": member_id,
        "member_code_snapshot": member_code or None,
        "name_snapshot": record_data.get("name"),
        "participant_type": participant_type,
        "score_eligible": 1 if score_eligible else 0,
        "attendance_status": attendance_status,
        "checked_at": checked_at,
        "checkin_source": record_data.get("checkin_source"),
        "source_revision": incoming_revision,
        "source_updated_at": _db_datetime(record_data.get("updated_at")),
        "updated_at": now,
    }

    if existing:
        record_id = existing["id"] if hasattr(existing, "keys") else existing[0]
        if existing["checked_at"] and fields["checked_at"]:
            fields["checked_at"] = min(_db_datetime(existing["checked_at"]), fields["checked_at"])
        # Source refreshes must not erase a staff makeup (or its actual arrival
        # time). Keep source revisions current while preserving audited facts.
        manual = execute(connection,
            "SELECT r.attendance_status, r.checked_at, r.checkin_source, r.member_id, r.score_eligible FROM attendance_records r "
            "WHERE r.id=? AND r.checkin_source='STAFF_MAKEUP'", (record_id,)).fetchone()
        if manual:
            fields.update(attendance_status=manual["attendance_status"],
                          checked_at=manual["checked_at"], checkin_source=manual["checkin_source"],
                          member_id=manual["member_id"], score_eligible=manual["score_eligible"])
            attendance_status = manual["attendance_status"]
            member_id = manual["member_id"]
            score_eligible = bool(manual["score_eligible"])
        record_data["checked_at"] = fields["checked_at"]
        set_clause = ", ".join(f"{k}=?" for k in fields)
        execute(
            connection,
            f"UPDATE attendance_records SET {set_clause} WHERE id=?",
            (*fields.values(), record_id),
        )
        return (record_id, False, member_id, attendance_status, score_eligible)

    cursor = execute(
        connection,
        "INSERT INTO attendance_records"
        "(attendance_session_id, external_record_id, external_registration_id, member_id, "
        "member_code_snapshot, name_snapshot, participant_type, score_eligible, "
        "attendance_status, checked_at, checkin_source, source_revision, source_updated_at, "
        "received_at, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            session_id, external_record_id, fields["external_registration_id"],
            fields["member_id"], fields["member_code_snapshot"],
            fields["name_snapshot"], fields["participant_type"],
            fields["score_eligible"], fields["attendance_status"],
            fields["checked_at"], fields["checkin_source"],
            fields["source_revision"], fields["source_updated_at"],
            now, now, now,
        ),
    )
    return (
        cursor.lastrowid,
        True,
        member_id,
        attendance_status,
        score_eligible,
    )


def sync_from_signin(cursor: str | None = None, *, event_id: str | None = None,
                     registration_id: str | None = None,
                     platform_events_only: bool = False) -> dict[str, Any]:
    """Pull attendance data from the signin system.

    Returns sync summary with next cursor.
    """
    settings = get_settings()
    if registration_id and not event_id:
        raise ValueError("报名增量必须指定所属活动")
    if not settings.signin_api_base_url or not settings.signin_service_api_key:
        raise ValueError("签到服务地址或密钥未配置 (SIGNIN_API_BASE_URL / SIGNIN_SERVICE_API_KEY)")

    source_key = "signin"
    run_id = _sync_run_start(source_key, cursor)
    base_url = settings.signin_api_base_url.rstrip("/")
    headers = {"X-API-Key": settings.signin_service_api_key}

    try:
        # Step 1: Pull sessions
        sessions_url = f"{base_url}/ops/v1/attendance/sessions"
        params = {"limit": 200}
        if event_id:
            params["event_id"] = event_id
        if cursor:
            params["cursor"] = cursor

        received_sessions = 0
        received_records = 0
        inserted = 0
        updated = 0
        ignored = 0
        errors = 0
        error_messages: list[str] = []
        next_cursor = None

        with httpx.Client(timeout=30.0) as client:
            def session_items():
                nonlocal next_cursor
                seen_cursors = {cursor}
                while True:
                    resp = client.get(sessions_url, params=params, headers=headers)
                    resp.raise_for_status()
                    sessions_data = resp.json()
                    next_cursor = sessions_data.get("next_cursor")
                    for item in sessions_data.get("items", []):
                        if not platform_events_only or item.get("source_system") == "PLATFORM_MANAGEMENT":
                            yield item
                    if not platform_events_only or not next_cursor:
                        return
                    if next_cursor in seen_cursors:
                        raise ValueError("签到场次分页游标重复")
                    seen_cursors.add(next_cursor)
                    params["cursor"] = next_cursor

            # Pull records for each session
            records_url = f"{base_url}/ops/v1/attendance/records"
            now = _now()

            for session_item in session_items():
                received_sessions += 1
                try:
                    with transaction() as connection:
                        # Upsert event group
                        group_data = session_item.get("event_group", {})
                        external_group_id = group_data.get("external_group_id") or session_item.get("event_id")
                        group_id = _upsert_event_group(
                            connection,
                            source_key=source_key,
                            external_group_id=external_group_id,
                            group_data=group_data,
                            now=now,
                        )
                        # Upsert session
                        session_id = _upsert_session(
                            connection,
                            event_group_id=group_id,
                            session_data=session_item,
                            now=now,
                        )

                    # Pull every records page for this session.
                    records_cursor: str | None = None
                    while True:
                        rec_params = {
                            "session_id": session_item.get("session_id"),
                            "limit": 500,
                        }
                        if registration_id:
                            rec_params["registration_id"] = registration_id
                        if records_cursor:
                            rec_params["cursor"] = records_cursor
                        rec_resp = client.get(
                            records_url, params=rec_params, headers=headers
                        )
                        rec_resp.raise_for_status()
                        records_data = rec_resp.json()

                        for record_data in records_data.get("items", []):
                            received_records += 1
                            try:
                                with transaction() as connection:
                                    (
                                        record_id,
                                        was_inserted,
                                        member_id,
                                        attendance_status,
                                        score_eligible,
                                    ) = _upsert_record(
                                        connection,
                                        session_id=session_id,
                                        record_data=record_data,
                                        now=now,
                                    )
                                if was_inserted:
                                    inserted += 1
                                else:
                                    updated += 1

                                if _score_is_applicable(
                                    member_id,
                                    score_eligible,
                                    group_data.get("activity_type"),
                                ):
                                    upsert_score_record(
                                        attendance_record_id=record_id,
                                        member_id=member_id,
                                        session_code=session_item.get(
                                            "session_code", "MORNING"
                                        ),
                                        attendance_status=attendance_status,
                                        checked_at=record_data.get("checked_at"),
                                        scheduled_start_at=session_item.get(
                                            "scheduled_start_at"
                                        ),
                                        score_eligible=score_eligible,
                                        activity_type=normalize_activity_type(
                                            group_data.get("activity_type")
                                        ),
                                        source_updated_at=_db_datetime(
                                            record_data.get("updated_at")
                                        ),
                                    )
                                else:
                                    ignored += 1
                            except Exception as exc:
                                errors += 1
                                error_messages.append(
                                    f"record {record_data.get('external_record_id')}: {exc}"
                                )
                        records_cursor = records_data.get("next_cursor")
                        if not records_cursor:
                            break
                except DeletedAttendanceEvent:
                    ignored += 1
                except Exception as exc:
                    errors += 1
                    error_messages.append(
                        f"session {session_item.get('session_id')}: {exc}"
                    )

        status = "PARTIAL" if errors else "SUCCESS"
        _sync_run_finish(
            run_id,
            cursor_after=next_cursor,
            received_sessions=received_sessions,
            received_records=received_records,
            inserted=inserted,
            updated=updated,
            ignored=ignored,
            errors=errors,
            status=status,
            error_summary="; ".join(error_messages[:20]) or None,
        )

        return {
            "run_id": run_id,
            "received_sessions": received_sessions,
            "received_records": received_records,
            "inserted": inserted,
            "updated": updated,
            "ignored": ignored,
            "errors": errors,
            "status": status,
            "next_cursor": next_cursor,
            "has_more": bool(next_cursor),
        }

    except Exception as exc:
        _sync_run_finish(
            run_id,
            cursor_after=None,
            received_sessions=0,
            received_records=0,
            inserted=0,
            updated=0,
            ignored=0,
            errors=1,
            status="ERROR",
            error_summary=str(exc),
        )
        raise
