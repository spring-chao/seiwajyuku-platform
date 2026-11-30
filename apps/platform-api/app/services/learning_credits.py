"""G5 learning-credit ledger and read-only settlement preview.

The ledger is append-only from the business point of view.  A correction is a
new reversal/adjustment entry; an existing posted entry is never repriced in
place.  This module deliberately keeps the first release narrow: it computes
group-meeting and course proposals and only posts them when the explicit
settlement flag is enabled.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from app.core.settings import get_settings
from app.db import connect, execute, fetch_all, fetch_one, transaction
from app.services.audit import write_audit
from app.services.credit_rule_mapping import bound_course_rule_version, bound_generic_rule
from app.services.credit_ledger_directory import ledger_org_catalog, name_pattern
from app.services.iam import accessible_org_ids, user_context
from app.services.study_membership import CURRENT_CLASS_ID_SQL, CURRENT_GROUP_ID_SQL


STANDARD_LEARNING = "STANDARD_LEARNING"
EXTENSION_ACTIVITY = "EXTENSION_ACTIVITY"
GROUP_MEETING_ATTENDANCE = "GROUP_MEETING_ATTENDANCE"
COURSE_COMPLETION = "COURSE_COMPLETION"
MANUAL_ADJUSTMENT = "MANUAL_ADJUSTMENT"
OCCURRED_EXACT_DATE = "EXACT_DATE"
OCCURRED_MONTH = "MONTH"
OCCURRED_YEAR = "YEAR"


class LearningCreditError(ValueError):
    """A learning-credit request failed a business validation."""


class LearningCreditFeatureDisabled(LearningCreditError):
    """Formal posting is closed by the explicit deployment feature flag."""


class LearningCreditSchemaUnavailable(LearningCreditError):
    """A partial period-schema upgrade cannot be read safely."""


def _ledger_read_source(connection: Any) -> str:
    # Inspect columns without reading business rows or running a migration.
    cursor = execute(connection, "SELECT * FROM learning_credit_entries WHERE 1=0")
    columns = {column[0] for column in cursor.description}
    period_columns = {"occurred_precision", "occurred_year", "occurred_month"}
    present = columns & period_columns
    if present == period_columns:
        return "learning_credit_entries"
    if present or "occurred_at" not in columns:
        raise LearningCreditSchemaUnavailable("学分账本期间结构尚未就绪")
    # The original ledger records exact dates. Project their year/month only
    # for reads; never manufacture dates for later MONTH/YEAR entries.
    if isinstance(connection, sqlite3.Connection):
        year = "CAST(strftime('%Y',occurred_at) AS INTEGER)"
        month = "CAST(strftime('%m',occurred_at) AS INTEGER)"
    else:
        year, month = "YEAR(occurred_at)", "MONTH(occurred_at)"
    return (
        "(SELECT *, 'EXACT_DATE' AS occurred_precision, "
        f"{year} AS occurred_year, {month} AS occurred_month FROM learning_credit_entries)"
    )


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _db_timestamp(connection, value: datetime | None = None) -> str:
    parsed = value or datetime.now(UTC)
    if isinstance(connection, sqlite3.Connection):
        return parsed.astimezone(UTC).isoformat()
    return parsed.astimezone(UTC).replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S")


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _decode(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(value or "{}")
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, json.JSONDecodeError):
        return {}


def _write_allowed() -> None:
    settings = get_settings()
    if settings.deployment_read_only or (
        settings.is_production and not settings.allow_production_mutations
    ):
        raise LearningCreditError("当前环境不允许写入")


def _settlement_enabled() -> None:
    if not get_settings().learning_credit_settlement_enabled:
        raise LearningCreditFeatureDisabled("学分正式结算尚未开启")
    _write_allowed()


def _scope_allows(actor_user_id: int, class_org_unit_id: str | None) -> bool:
    if not class_org_unit_id:
        return True
    allowed = accessible_org_ids(actor_user_id)
    return allowed is None or class_org_unit_id in allowed


def _require_preview_permission(actor_user_id: int) -> None:
    user = user_context(actor_user_id) or {}
    if "plans:credit_settlement_preview" not in user.get("permissions", []):
        raise PermissionError("无权预览学分结算")


def _bound_generic_rule(
    connection, version_id: int | None, rule_key: str
) -> dict[str, Any] | None:
    """Resolve a rule from the binding's frozen generic policy id."""

    return bound_generic_rule(connection, version_id, rule_key)


def _session_context(connection, session_id: int) -> dict[str, Any] | None:
    row = execute(
        connection,
        "SELECT s.*, c.name AS class_name, g.name AS group_name, "
        "lc.learning_cycle_index AS cycle_index, lc.group_meeting_policy, "
        "b.id AS binding_id, b.credit_rule_version_id, "
        "b.course_credit_rule_version_id, "
        "p.plan_key, p.version_label, p.status AS plan_status, "
        "v.status AS generic_rule_version_status, v.version_label AS generic_rule_version_label, "
        "cv.plan_key AS course_rule_plan_key, "
        "cv.version_label AS course_rule_version_label, "
        "cv.status AS course_rule_version_status "
        "FROM study_meeting_sessions s "
        "JOIN org_units c ON c.id=s.class_org_unit_id "
        "JOIN org_units g ON g.id=s.study_group_org_unit_id "
        "JOIN class_learning_cycles lc ON lc.id=s.learning_cycle_id "
        "JOIN class_learning_bindings b ON b.id=lc.binding_id "
        "JOIN learning_plan_versions p ON p.id=b.plan_version_id "
        "LEFT JOIN learning_credit_rule_versions v ON v.id=b.credit_rule_version_id "
        "LEFT JOIN learning_plan_credit_rule_versions cv "
        "ON cv.id=b.course_credit_rule_version_id "
        "WHERE s.id=? LIMIT 1",
        (session_id,),
    ).fetchone()
    return dict(row) if row else None


def _existing_entry(connection, idempotency_key: str) -> dict[str, Any] | None:
    row = execute(
        connection,
        "SELECT * FROM learning_credit_entries WHERE idempotency_key=? LIMIT 1",
        (idempotency_key,),
    ).fetchone()
    return dict(row) if row else None


def _normalized_entry_time(value: Any) -> str | None:
    if value is None:
        return None
    # MySQL DATETIME(0) returns a datetime, while SQLite retains the source
    # date string. Both represent a date-only fact as midnight.
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed.replace(microsecond=0, tzinfo=None).isoformat()


def _entry_payload(row: Any) -> dict[str, Any]:
    result = dict(row)
    result["id"] = int(result["id"])
    if result.get("member_id") is not None:
        result["member_id"] = int(result["member_id"])
    if result.get("learning_cycle_id") is not None:
        result["learning_cycle_id"] = int(result["learning_cycle_id"])
    precision = str(result.get("occurred_precision") or OCCURRED_EXACT_DATE)
    occurred_year = result.get("occurred_year")
    occurred_month = result.get("occurred_month")
    if occurred_year is not None:
        result["occurred_year"] = int(occurred_year)
    if occurred_month is not None:
        result["occurred_month"] = int(occurred_month)
    result["occurred_precision"] = precision
    if precision == OCCURRED_EXACT_DATE and result.get("occurred_at"):
        result["period_display"] = str(result["occurred_at"])[:10]
    elif precision == OCCURRED_MONTH and occurred_year is not None and occurred_month is not None:
        result["period_display"] = f"{int(occurred_year):04d}年{int(occurred_month)}月"
    elif precision == OCCURRED_YEAR and occurred_year is not None:
        result["period_display"] = f"{int(occurred_year):04d}年"
    else:
        result["period_display"] = None
    return result


def _occurrence_fields(item: dict[str, Any]) -> tuple[str | None, str, int, int | None]:
    """Validate an exact date, month, or year period without guessing."""

    occurred_at = item.get("occurred_at")
    precision = str(item.get("occurred_precision") or (OCCURRED_EXACT_DATE if occurred_at else ""))
    supplied_year = item.get("occurred_year")
    supplied_month = item.get("occurred_month")
    if precision == OCCURRED_EXACT_DATE:
        if not occurred_at:
            raise LearningCreditError("EXACT_DATE 必须提供 occurred_at")
        text = occurred_at.isoformat() if isinstance(occurred_at, (date, datetime)) else str(occurred_at)
        try:
            parsed = date.fromisoformat(text[:10])
        except ValueError as exc:
            raise LearningCreditError("occurred_at 必须是有效日期") from exc
        year = int(supplied_year or parsed.year)
        month = int(supplied_month or parsed.month)
        if year != parsed.year or month != parsed.month:
            raise LearningCreditError("occurred_at 与 occurred_year/occurred_month 不一致")
        return text, OCCURRED_EXACT_DATE, year, month
    if precision == OCCURRED_MONTH:
        if occurred_at is not None:
            raise LearningCreditError("MONTH 不允许携带 occurred_at")
        if supplied_year is None or supplied_month is None:
            raise LearningCreditError("MONTH 必须同时提供 occurred_year 和 occurred_month")
        year, month = int(supplied_year), int(supplied_month)
        if not 2000 <= year <= 2100 or not 1 <= month <= 12:
            raise LearningCreditError("MONTH 的年份或月份无效")
        return None, OCCURRED_MONTH, year, month
    if precision == OCCURRED_YEAR:
        if occurred_at is not None or supplied_month is not None or supplied_year is None:
            raise LearningCreditError("YEAR 必须只提供 occurred_year")
        year = int(supplied_year)
        if not 2000 <= year <= 2100:
            raise LearningCreditError("YEAR 的年份无效")
        return None, OCCURRED_YEAR, year, None
    raise LearningCreditError("occurred_precision 必须是 EXACT_DATE、MONTH 或 YEAR")


def _attendance_proposals(connection, session: dict[str, Any]) -> list[dict[str, Any]]:
    attendees = execute(
        connection,
        "SELECT a.member_id, m.name AS member_name "
        "FROM study_meeting_attendances a JOIN members m ON m.id=a.member_id "
        "WHERE a.study_meeting_session_id=? ORDER BY a.member_id",
        (session["id"],),
    ).fetchall()
    exact_version = _bound_generic_rule(
        connection,
        session.get("credit_rule_version_id"),
        GROUP_MEETING_ATTENDANCE,
    )
    rule = (exact_version or {}).get("rule") or {}
    # A missing frozen generic policy is a mapping failure, not permission to
    # reuse the JSON default.  Keep the proposal visible with zero points so a
    # DRY-RUN cannot imply that an unmapped round is ready for settlement.
    raw_points = rule.get("points") if rule.get("points") is not None else None
    points = float(raw_points) if raw_points is not None else 0.0
    rule_status = (exact_version or {}).get("rule_version_status") if rule else "UNRESOLVED"
    rule_version_label = (exact_version or {}).get("rule_version")
    rule_snapshot = {
        "rule_key": GROUP_MEETING_ATTENDANCE,
        "credit_category": STANDARD_LEARNING,
        "settlement_model": "CYCLE_ONCE",
        "points": points,
        "plan_key": session["plan_key"],
        "plan_version": session["version_label"],
        "rule_set_key": (exact_version or {}).get("rule_set_key"),
        "rule_version": rule_version_label,
        "rule_version_id": (exact_version or {}).get("rule_version_id"),
        "rule_version_status": rule_status,
        "source": "course-credit-rules-2026.json",
    }
    result: list[dict[str, Any]] = []
    for attendee in attendees:
        member_id = int(attendee["member_id"])
        key = f"GROUP_MEETING:{member_id}:{int(session['learning_cycle_id'])}"
        existing = _existing_entry(connection, key)
        reasons: list[str] = []
        if session["status"] != "SUBMITTED":
            reasons.append("学习会尚未提交")
        if session.get("group_meeting_policy") != "REQUIRED":
            reasons.append(f"当前周期小组会政策为{session.get('group_meeting_policy')}")
        if rule_status not in {"PUBLISHED", "RETIRED"}:
            reasons.append("小组会规则版本未发布或未绑定")
        if not exact_version:
            reasons.append("RULE_MAPPING_MISSING:班级尚未冻结小组会学分规则版本")
        elif rule.get("points") is None:
            reasons.append("小组会学分规则未配置有效分值")
        if existing:
            reasons.append("该学员在本学习周期已有账本记录")
        result.append({
            "entry_kind": "GROUP_MEETING_ATTENDANCE",
            "member_id": member_id,
            "member_name": attendee["member_name"],
            "points": float(points),
            "credit_category": STANDARD_LEARNING,
            "credit_type": GROUP_MEETING_ATTENDANCE,
            "source_type": "STUDY_MEETING_ATTENDANCE",
            "source_id": str(session["id"]),
            "learning_cycle_id": int(session["learning_cycle_id"]),
            "class_org_unit_id": session["class_org_unit_id"],
            "rule_key": GROUP_MEETING_ATTENDANCE,
            "rule_version": str(rule_version_label or ""),
            "rule_version_id": (
                exact_version["rule_version_id"] if exact_version else None
            ),
            "rule_snapshot": rule_snapshot,
            "idempotency_key": key,
            "existing_entry": _entry_payload(existing) if existing else None,
            "eligible": not reasons or reasons == ["该学员在本学习周期已有账本记录"],
            "postable": not reasons,
            "status": "SKIPPED_DUPLICATE" if existing else ("READY" if not reasons else "BLOCKED"),
            "reasons": reasons,
        })
    return result


def _course_rows(connection, session: dict[str, Any]) -> list[dict[str, Any]]:
    rows = execute(
        connection,
        "SELECT c.*, r.member_id, r.completion_status AS member_completion_status, r.completed_at AS member_completed_at, "
        "r.confirmed_by_user_id, r.confirmation_source, r.note AS completion_note, "
        "m.name AS member_name "
        "FROM study_meeting_courses c "
        "JOIN study_meeting_course_completions r ON r.study_meeting_course_id=c.id "
        "JOIN members m ON m.id=r.member_id "
        "WHERE c.study_meeting_session_id=? ORDER BY c.id, r.member_id",
        (session["id"],),
    ).fetchall()
    return [{**dict(row), "completion_status": row["member_completion_status"]} for row in rows]


def _course_proposals(connection, session: dict[str, Any]) -> list[dict[str, Any]]:
    rows = _course_rows(connection, session)
    if not rows:
        # Legacy single-course rows have no authoritative per-member completion
        # fact.  Keep them visible to DRY-RUN, but never manufacture points.
        if session.get("course_key"):
            attendees = execute(
                connection,
                "SELECT a.member_id, m.name AS member_name "
                "FROM study_meeting_attendances a JOIN members m ON m.id=a.member_id "
                "WHERE a.study_meeting_session_id=? ORDER BY a.member_id",
                (session["id"],),
            ).fetchall()
            return [{
                "entry_kind": "COURSE_COMPLETION",
                "member_id": int(item["member_id"]),
                "member_name": item["member_name"],
                "course_key": session["course_key"],
                "course_name": session.get("course_name_snapshot"),
                "points": 0,
                "credit_category": STANDARD_LEARNING,
                "credit_type": COURSE_COMPLETION,
                "idempotency_key": f"COURSE:{int(item['member_id'])}:{session['course_key']}:{int(session['binding_id'])}",
                "eligible": False,
                "postable": False,
                "status": "BLOCKED",
                "reasons": ["旧课程记录缺少逐人课程完成事实"],
            } for item in attendees]
        return []

    result: list[dict[str, Any]] = []
    course_rule_version_id = session.get("course_credit_rule_version_id")
    course_version = bound_course_rule_version(
        connection,
        int(course_rule_version_id) if course_rule_version_id is not None else None,
    )
    generic = _bound_generic_rule(
        connection,
        session.get("credit_rule_version_id"),
        COURSE_COMPLETION,
    )
    generic_status = (generic or {}).get("rule_version_status") if (generic or {}).get("rule") else "UNRESOLVED"
    course_rule_status = str(course_version["status"]).upper() if course_version else "MISSING"
    generic_rule_version_label = (generic or {}).get("rule_version")
    for row in rows:
        points = row.get("course_credit_snapshot")
        row_rule_version_id = row.get("credit_rule_version_id")
        mapping_missing = not course_version or row_rule_version_id is None
        mapping_mismatch = bool(
            course_version
            and row_rule_version_id is not None
            and int(row_rule_version_id) != int(course_version["id"])
        )
        points_value = (
            float(points)
            if points is not None and not mapping_missing and not mapping_mismatch
            else 0.0
        )
        reference = _decode(row.get("rule_reference_json"))
        for_key = f"COURSE:{int(row['member_id'])}:{row['course_key']}:{int(session['binding_id'])}"
        existing = _existing_entry(connection, for_key)
        reasons: list[str] = []
        if session["status"] != "SUBMITTED":
            reasons.append("学习会尚未提交")
        if row.get("completion_status") != "CONFIRMED":
            reasons.append("课程实际完成尚未确认")
        if points is None or row.get("course_rule_status") != "CONFIGURED":
            reasons.append("该课程当前没有已确认总部学分")
        if mapping_missing:
            reasons.append("RULE_MAPPING_MISSING:班级尚未冻结课程积分规则版本")
        if mapping_mismatch:
            reasons.append("课程快照与班级冻结的课程积分规则版本不一致")
        if course_version and course_rule_status not in {"PUBLISHED", "RETIRED", "ARCHIVED"}:
            reasons.append("该绑定的课程积分版本未发布")
        if generic_status not in {"PUBLISHED", "RETIRED"}:
            reasons.append("课程完成规则版本未发布或未绑定")
        snapshot_course_version_id = reference.get("course_rule_version_id")
        if (
            course_version
            and snapshot_course_version_id is not None
            and int(snapshot_course_version_id) != int(course_version["id"])
        ):
            reasons.append("课程快照规则版本与班级冻结版本不一致")
        if reference.get("binding_plan_key") and reference.get("binding_plan_key") != session["plan_key"]:
            reasons.append("课程快照与班级学习计划版本不一致")
        if reference.get("binding_version_label") and reference.get("binding_version_label") != session["version_label"]:
            reasons.append("课程快照与班级学习计划版本不一致")
        if existing:
            reasons.append("该学员在本学习轮次已有课程账本记录")
        no_credit = (
            points is not None
            and float(points) == 0
            and row.get("course_rule_status") == "CONFIGURED"
            and not mapping_missing
            and not mapping_mismatch
        )
        if no_credit:
            reasons = [reason for reason in reasons if "没有已确认总部学分" not in reason]
        result.append({
            "entry_kind": "COURSE_COMPLETION",
            "member_id": int(row["member_id"]),
            "member_name": row.get("member_name"),
            "course_key": row["course_key"],
            "course_name": row.get("course_name_snapshot"),
            "points": points_value,
            "credit_category": STANDARD_LEARNING,
            "credit_type": COURSE_COMPLETION,
            "source_type": "STUDY_MEETING_COURSE",
            "source_id": str(row["id"]),
            "learning_cycle_id": int(session["learning_cycle_id"]),
            "class_org_unit_id": session["class_org_unit_id"],
            "rule_key": row["course_key"],
            "rule_version": str(generic_rule_version_label or ""),
            # The ledger FK points to the generic rule version.  The course
            # row's credit_rule_version_id is the plan-specific course-rule
            # version and is retained inside the frozen snapshot separately.
            "rule_version_id": session.get("credit_rule_version_id"),
            "rule_snapshot": {
                "rule_key": row["course_key"],
                "credit_type": COURSE_COMPLETION,
                "settlement_model": "COURSE_COMPLETION",
                "points": points,
                "course_name": row.get("course_name_snapshot"),
                "course_rule_status": row.get("course_rule_status"),
                "course_rule_version_status": course_rule_status,
                "course_rule_version_id": course_version["id"] if course_version else row.get("credit_rule_version_id"),
                "course_rule_plan_key": course_version["plan_key"] if course_version else reference.get("course_rule_plan_key"),
                "course_rule_version_label": course_version["version_label"] if course_version else reference.get("course_rule_version_label"),
                "rule_version_status": generic_status,
                "generic_rule_set_key": (generic or {}).get("rule_set_key"),
                "generic_rule_version": generic_rule_version_label,
                "generic_rule_version_id": session.get("credit_rule_version_id"),
                "plan_key": session["plan_key"],
                "plan_version": session["version_label"],
                "source_reference": reference,
            },
            "idempotency_key": for_key,
            "existing_entry": _entry_payload(existing) if existing else None,
            "eligible": not reasons or reasons == ["该学员在本学习轮次已有课程账本记录"],
            "postable": not reasons and not no_credit,
            "status": (
                "NO_CREDIT" if no_credit and not existing else
                "SKIPPED_DUPLICATE" if existing else
                "READY" if not reasons else "BLOCKED"
            ),
            "reasons": reasons,
        })
    return result


def _ledger_count(connection) -> int:
    row = execute(connection, "SELECT COUNT(*) AS count FROM learning_credit_entries").fetchone()
    return int(row["count"] or 0)


def _write_proof(connection, before: int) -> dict[str, Any]:
    after = _ledger_count(connection)
    return {
        "writes_performed": False,
        "ledger_entries_before": before,
        "ledger_entries_after": after,
        "ledger_entries_delta": after - before,
    }


def _build_study_meeting_preview(connection, session_id: int) -> dict[str, Any]:
    session = _session_context(connection, session_id)
    if not session:
        raise LearningCreditError("学习会记录不存在")
    entries = _attendance_proposals(connection, session) + _course_proposals(connection, session)
    from app.services.study_meeting_resubmissions import proposals as revision_proposals
    entries = revision_proposals(connection,session,entries)
    proposed = [item for item in entries if item["postable"]]
    blocked_reasons: list[str] = []
    for item in entries:
        if item["status"] == "BLOCKED":
            blocked_reasons.extend(item.get("reasons", []))
    unique_reasons = list(dict.fromkeys(blocked_reasons))
    group_points = sum(item["points"] for item in proposed if item["entry_kind"] == "GROUP_MEETING_ATTENDANCE")
    course_points = sum(item["points"] for item in proposed if item["entry_kind"] == "COURSE_COMPLETION")
    return {
        "mode": "DRY_RUN",
        "persisted": False,
        "settlement_enabled": get_settings().learning_credit_settlement_enabled,
        # A blocked course must not prevent an otherwise valid group
        # attendance entry from being settled. Settlement remains item-level:
        # only proposals marked postable are written.
        "formal_settlement_allowed": bool(proposed),
        "session": {
            "id": int(session["id"]),
            "session_code": session["session_code"],
            "status": session["status"],
            "class_org_unit_id": session["class_org_unit_id"],
            "class_name": session["class_name"],
            "study_group_org_unit_id": session["study_group_org_unit_id"],
            "group_name": session["group_name"],
            "learning_cycle_id": int(session["learning_cycle_id"]),
            "cycle_index": int(session["cycle_index"]),
            "meeting_date": session["meeting_date"],
            "plan_key": session["plan_key"],
            "plan_version": session["version_label"],
        },
        "entries": entries,
        "totals": {
            "group_meeting_points": group_points,
            "course_points": course_points,
            "proposed_points": group_points + course_points,
            "proposed_entry_count": len(proposed),
            "blocked_entry_count": sum(item["status"] == "BLOCKED" for item in entries),
            "duplicate_entry_count": sum(item["status"] == "SKIPPED_DUPLICATE" for item in entries),
            "no_credit_entry_count": sum(item["status"] == "NO_CREDIT" for item in entries),
        },
        "blocking_reasons": unique_reasons,
    }


def dry_run_study_meeting_settlement(*, actor_user_id: int, session_id: int) -> dict[str, Any]:
    _require_preview_permission(actor_user_id)
    connection = connect()
    try:
        session = _session_context(connection, session_id)
        if not session:
            raise LearningCreditError("学习会记录不存在")
        if not _scope_allows(actor_user_id, session["class_org_unit_id"]):
            raise PermissionError("学习会记录不在当前组织授权范围内")
        before = _ledger_count(connection)
        preview = _build_study_meeting_preview(connection, session_id)
        preview["write_proof"] = _write_proof(connection, before)
        return preview
    finally:
        connection.close()


def dry_run_study_meetings(
    *, actor_user_id: int, class_org_unit_id: str | None = None,
    learning_cycle_id: int | None = None, limit: int = 30,
) -> dict[str, Any]:
    """Build an ephemeral reconciliation batch for submitted meetings.

    The result is intentionally bounded so operations can compare a 20-30
    person sample with the existing manual workbook without creating staging
    rows or ledger entries.
    """

    _require_preview_permission(actor_user_id)
    if limit < 1 or limit > 500:
        raise LearningCreditError("DRY-RUN数量必须在1到500之间")
    connection = connect()
    try:
        before = _ledger_count(connection)
        conditions = ["s.status='SUBMITTED'"]
        params: list[Any] = []
        if class_org_unit_id:
            conditions.append("s.class_org_unit_id=?")
            params.append(class_org_unit_id)
        if learning_cycle_id is not None:
            conditions.append("s.learning_cycle_id=?")
            params.append(learning_cycle_id)
        rows = execute(
            connection,
            "SELECT s.id, s.class_org_unit_id FROM study_meeting_sessions s "
            "WHERE " + " AND ".join(conditions) + " ORDER BY s.meeting_date, s.id LIMIT ?",
            (*params, limit),
        ).fetchall()
        sessions: list[dict[str, Any]] = []
        for row in rows:
            if not _scope_allows(actor_user_id, row["class_org_unit_id"]):
                continue
            sessions.append(_build_study_meeting_preview(connection, int(row["id"])))
        totals = {
            "session_count": len(sessions),
            "proposed_points": sum(item["totals"]["proposed_points"] for item in sessions),
            "proposed_entry_count": sum(item["totals"]["proposed_entry_count"] for item in sessions),
            "blocked_entry_count": sum(item["totals"]["blocked_entry_count"] for item in sessions),
            "duplicate_entry_count": sum(item["totals"]["duplicate_entry_count"] for item in sessions),
        }
        result = {
            "mode": "DRY_RUN",
            "persisted": False,
            "class_org_unit_id": class_org_unit_id,
            "learning_cycle_id": learning_cycle_id,
            "limit": limit,
            "sessions": sessions,
            "totals": totals,
        }
        result["write_proof"] = _write_proof(connection, before)
        return result
    finally:
        connection.close()


def list_credit_entries(
    *, actor_user_id: int, member_id: int | None = None,
    member_name: str | None = None, center_id: str | None = None,
    class_id: str | None = None, group_id: str | None = None,
    occurred_from: str | None = None, occurred_to: str | None = None,
    credit_category: str | None = None, source_type: str | None = None,
) -> list[dict[str, Any]]:
    _require_preview_permission(actor_user_id)
    if credit_category and credit_category not in {STANDARD_LEARNING, EXTENSION_ACTIVITY}:
        raise LearningCreditError("学分类别无效")
    conditions = ["1=1"]
    params: list[Any] = []
    if member_id is not None:
        conditions.append("e.member_id=?")
        params.append(member_id)
    if member_name and member_name.strip():
        conditions.append("m.name LIKE ? ESCAPE '!'")
        params.append(name_pattern(member_name.strip()))
    if occurred_from:
        try:
            lower = date.fromisoformat(occurred_from[:10])
        except ValueError as exc:
            raise LearningCreditError("occurred_from 必须是有效日期") from exc
        conditions.append(
            "(e.occurred_year>? OR (e.occurred_year=? AND "
            "(e.occurred_month IS NULL OR e.occurred_month>=?)))"
        )
        params.extend((lower.year, lower.year, lower.month))
    if occurred_to:
        try:
            upper = date.fromisoformat(occurred_to[:10])
        except ValueError as exc:
            raise LearningCreditError("occurred_to 必须是有效日期") from exc
        conditions.append(
            "(e.occurred_year<? OR (e.occurred_year=? AND "
            "(e.occurred_month IS NULL OR e.occurred_month<=?)))"
        )
        params.extend((upper.year, upper.year, upper.month))
    if credit_category:
        conditions.append("e.credit_category=?")
        params.append(credit_category)
    if source_type:
        conditions.append("e.source_type=?")
        params.append(source_type)
    allowed = accessible_org_ids(actor_user_id)
    if allowed is not None:
        if not allowed:
            return []
        placeholders = ",".join("?" for _ in allowed)
        conditions.append(f"e.class_org_unit_id IN ({placeholders})")
        params.extend(sorted(allowed))
    connection = connect()
    try:
        if center_id:
            scoped_classes = [
                row["id"] for row in ledger_org_catalog(connection, allowed)["classes"] if row["center_id"] == center_id
            ]
            if not scoped_classes:
                return []
            conditions.append("e.class_org_unit_id IN (" + ",".join("?" for _ in scoped_classes) + ")")
            params.extend(scoped_classes)
        if class_id:
            conditions.append("e.class_org_unit_id=?")
            params.append(class_id)
        if group_id:
            conditions.append(f"{CURRENT_GROUP_ID_SQL}=? AND e.class_org_unit_id={CURRENT_CLASS_ID_SQL}")
            params.append(group_id)
        source = _ledger_read_source(connection)
        rows = execute(
            connection,
            "SELECT e.*, m.name AS member_name, reversal.id AS reversal_entry_id "
            "FROM " + source + " e "
            "JOIN members m ON m.id=e.member_id "
            "LEFT JOIN learning_credit_entries reversal ON reversal.reversal_of_entry_id=e.id "
            "WHERE " + " AND ".join(conditions) +
            " ORDER BY e.occurred_year DESC, (e.occurred_month IS NULL) ASC, "
            "e.occurred_month DESC, e.occurred_at DESC, e.id DESC LIMIT 1000",
            tuple(params),
        ).fetchall()
    finally:
        connection.close()
    from app.services.credit_source_exports import entry_sources_batch
    trace_connection = connect()
    try:
        entries = [dict(row) for row in rows]
        traces = entry_sources_batch(trace_connection, entries)
        return [
            {**_entry_payload(row), "import_sources": traces.get(row["id"], []),
             **({"manual_reason": _decode(row["rule_snapshot_json"]).get("reason")}
                if row["source_type"] == MANUAL_ADJUSTMENT else {})}
            for row in entries
        ]
    finally:
        trace_connection.close()


def member_credit_summary(*, actor_user_id: int, member_id: int) -> dict[str, Any]:
    _require_preview_permission(actor_user_id)
    allowed = accessible_org_ids(actor_user_id)
    if allowed is None:
        rows = fetch_all(
            "SELECT credit_category, COALESCE(SUM(points), 0) AS points "
            "FROM learning_credit_entries WHERE member_id=? AND status IN ('POSTED', 'REVERSED') "
            "GROUP BY credit_category",
            (member_id,),
        )
    elif allowed:
        placeholders = ",".join("?" for _ in allowed)
        rows = fetch_all(
            "SELECT credit_category, COALESCE(SUM(points), 0) AS points "
            "FROM learning_credit_entries WHERE member_id=? AND status IN ('POSTED', 'REVERSED') "
            f"AND class_org_unit_id IN ({placeholders}) GROUP BY credit_category",
            (member_id, *sorted(allowed)),
        )
    else:
        rows = []
    values = {str(row["credit_category"]): float(row["points"] or 0) for row in rows}
    standard = values.get(STANDARD_LEARNING, 0)
    extension = values.get(EXTENSION_ACTIVITY, 0)
    period_conditions = ["member_id=?", "status IN ('POSTED', 'REVERSED')"]
    period_params: list[Any] = [member_id]
    if allowed is not None:
        if not allowed:
            period_rows: list[dict[str, Any]] = []
        else:
            placeholders = ",".join("?" for _ in allowed)
            period_conditions.append(f"class_org_unit_id IN ({placeholders})")
            period_params.extend(sorted(allowed))
            period_rows = fetch_all(
                "SELECT occurred_precision, COUNT(*) AS entry_count, COALESCE(SUM(points), 0) AS points "
                "FROM learning_credit_entries WHERE " + " AND ".join(period_conditions) +
                " GROUP BY occurred_precision ORDER BY occurred_precision",
                tuple(period_params),
            )
    else:
        period_rows = fetch_all(
            "SELECT occurred_precision, COUNT(*) AS entry_count, COALESCE(SUM(points), 0) AS points "
            "FROM learning_credit_entries WHERE " + " AND ".join(period_conditions) +
            " GROUP BY occurred_precision ORDER BY occurred_precision",
            tuple(period_params),
        )
    from app.services.credit_opening_balances import opening_summary
    connection = connect()
    try:
        opening = opening_summary(connection, member_id=member_id, allowed=allowed)
    finally:
        connection.close()
    return {
        "member_id": member_id,
        "standard_learning_points": standard,
        "extension_activity_points": extension,
        "total_points": standard + extension + float(opening["total_points"]),
        "opening_balance_points": opening["total_points"],
        "opening_balance_cutoff_date": opening["cutoff_date"],
        "period_breakdown": [
            {
                "occurred_precision": str(row["occurred_precision"]),
                "entry_count": int(row["entry_count"]),
                "points": float(row["points"] or 0),
            }
            for row in period_rows
        ],
    }


def credit_ledger_overview(*, actor_user_id: int) -> dict[str, Any]:
    """Return exact ledger aggregates within the actor's credit-preview scope."""

    _require_preview_permission(actor_user_id)
    conditions = ["status IN ('POSTED', 'REVERSED')"]
    params: list[Any] = []
    allowed = accessible_org_ids(actor_user_id)
    if allowed is not None:
        if not allowed:
            return {
                "entry_count": 0,
                "total_points": "0.00",
                "categories": [],
                "credit_types": [],
            }
        placeholders = ",".join("?" for _ in allowed)
        conditions.append(f"class_org_unit_id IN ({placeholders})")
        params.extend(sorted(allowed))
    where = " AND ".join(conditions)
    totals = fetch_one(
        "SELECT COUNT(*) AS entry_count, COALESCE(SUM(points),0) AS total_points "
        "FROM learning_credit_entries WHERE " + where,
        tuple(params),
    ) or {"entry_count": 0, "total_points": 0}
    categories = fetch_all(
        "SELECT credit_category,COUNT(*) AS entry_count,COALESCE(SUM(points),0) AS points "
        "FROM learning_credit_entries WHERE " + where + " GROUP BY credit_category ORDER BY credit_category",
        tuple(params),
    )
    credit_types = fetch_all(
        "SELECT credit_type,COUNT(*) AS entry_count,COALESCE(SUM(points),0) AS points "
        "FROM learning_credit_entries WHERE " + where + " GROUP BY credit_type ORDER BY credit_type",
        tuple(params),
    )
    from app.services.credit_opening_balances import opening_summary
    connection = connect()
    try:
        opening = opening_summary(connection, allowed=allowed)
    finally:
        connection.close()
    if opening["entry_count"]:
        categories.append({"credit_category": "OPENING_BALANCE", "entry_count": opening["entry_count"], "points": opening["total_points"]})
        credit_types.append({"credit_type": "CONFIRMED_OPENING_BALANCE", "entry_count": opening["entry_count"], "points": opening["total_points"]})
    return {
        "entry_count": int(totals["entry_count"]) + opening["entry_count"],
        "total_points": format(Decimal(str(totals["total_points"] or 0)) + Decimal(opening["total_points"]), ".2f"),
        "opening_balance_points": opening["total_points"],
        "categories": [
            {
                "credit_category": str(row["credit_category"]),
                "entry_count": int(row["entry_count"]),
                "points": format(Decimal(str(row["points"] or 0)), ".2f"),
            }
            for row in categories
        ],
        "credit_types": [
            {
                "credit_type": str(row["credit_type"]),
                "entry_count": int(row["entry_count"]),
                "points": format(Decimal(str(row["points"] or 0)), ".2f"),
            }
            for row in credit_types
        ],
    }


def _insert_entry(connection, item: dict[str, Any], *, status: str, actor_user_id: int | None) -> dict[str, Any]:
    now = _db_timestamp(connection)
    posted_at = now if status == "POSTED" else None
    occurred_at, occurred_precision, occurred_year, occurred_month = _occurrence_fields(item)
    if status == "POSTED":
        from app.services.credit_opening_balances import guard_regular_post
        guard_regular_post(connection, item, (occurred_at, occurred_precision, occurred_year, occurred_month))
    try:
        cursor = execute(
            connection,
            "INSERT INTO learning_credit_entries "
            "(member_id, credit_category, credit_type, points, source_type, source_id, "
            "class_org_unit_id, learning_cycle_id, rule_key, rule_version, rule_version_id, "
            "rule_snapshot_json, occurred_at, occurred_precision, occurred_year, occurred_month, "
            "posted_at, status, idempotency_key, "
            "reversal_of_entry_id, created_by, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                int(item["member_id"]), item["credit_category"], item["credit_type"], item["points"],
                item["source_type"], str(item["source_id"]), item.get("class_org_unit_id"),
                item.get("learning_cycle_id"), item["rule_key"], str(item["rule_version"]),
                item.get("rule_version_id"), _json(item["rule_snapshot"]), occurred_at,
                occurred_precision, occurred_year, occurred_month,
                posted_at, status, item["idempotency_key"], item.get("reversal_of_entry_id"),
                actor_user_id, now, now,
            ),
        )
        row = execute(connection, "SELECT * FROM learning_credit_entries WHERE id=?", (cursor.lastrowid,)).fetchone()
        return _entry_payload(row)
    except Exception as exc:
        # The unique idempotency key is the concurrency boundary.  A duplicate
        # request returns the original entry; unrelated integrity failures are
        # still raised and roll back the transaction.
        if "unique" not in str(exc).lower() and "duplicate" not in str(exc).lower():
            raise
        existing = _existing_entry(connection, item["idempotency_key"])
        if not existing:
            raise
        expected_occurred = _occurrence_fields(item)
        existing_occurred = (
            _normalized_entry_time(existing["occurred_at"]),
            existing.get("occurred_precision") or OCCURRED_EXACT_DATE,
            int(existing["occurred_year"]) if existing.get("occurred_year") is not None else None,
            int(existing["occurred_month"]) if existing.get("occurred_month") is not None else None,
        )
        expected_period = (
            _normalized_entry_time(expected_occurred[0]),
            expected_occurred[1], expected_occurred[2], expected_occurred[3],
        )
        fields = (
            "member_id", "credit_category", "credit_type", "source_type", "source_id",
            "class_org_unit_id", "learning_cycle_id", "rule_key", "rule_version",
            "rule_version_id", "reversal_of_entry_id",
        )
        if (
            any(str(existing.get(k)) != str(item.get(k)) for k in fields)
            or Decimal(str(existing["points"])) != Decimal(str(item["points"]))
            or _json(_decode(existing["rule_snapshot_json"])) != _json(item["rule_snapshot"])
            or existing_occurred != expected_period
            or existing["status"] not in {status, "REVERSED"}
        ):
            raise LearningCreditError("幂等键已关联不同学分事实") from None
        return _entry_payload(existing)


def _rule_version_is_frozen_for_item(
    connection, *, item: dict[str, Any], rule_version_id: int
) -> bool:
    """Allow a retired policy only for an already-bound learning round."""

    if item.get("learning_cycle_id") is not None:
        row = execute(
            connection,
            "SELECT 1 FROM class_learning_cycles lc "
            "JOIN class_learning_bindings b ON b.id=lc.binding_id "
            "WHERE lc.id=? AND b.credit_rule_version_id=? LIMIT 1",
            (item["learning_cycle_id"], rule_version_id),
        ).fetchone()
        # A supplied cycle is the strongest binding boundary.  Do not fall
        # back to another round on the same class if this cycle disagrees.
        return bool(row)
    if item.get("class_org_unit_id"):
        row = execute(
            connection,
            "SELECT 1 FROM class_learning_bindings "
            "WHERE class_org_unit_id=? AND credit_rule_version_id=? LIMIT 1",
            (item["class_org_unit_id"], rule_version_id),
        ).fetchone()
        return bool(row)
    return False


def _validate_post_rule(connection, item, rule) -> None:
    version_status = str(rule["version_status"]).upper() if rule else ""
    version_allowed = version_status == "PUBLISHED" or (
        version_status == "RETIRED"
        and _rule_version_is_frozen_for_item(
            connection,
            item=item,
            rule_version_id=int(rule["version_id"]),
        )
    )
    if not rule or not version_allowed or rule["rule_status"] != "ACTIVE":
        raise LearningCreditError(
            "只有数据库中已发布，或已绑定且已退役的启用规则才能正式入账"
        )
    if str(rule["version_label"]) != str(item["rule_version"]):
        raise LearningCreditError("学分规则版本标签与数据库不一致")
    if (
        str(rule["credit_category"]) != str(item["credit_category"])
        or str(rule["credit_type"]) != str(item["credit_type"])
    ):
        raise LearningCreditError("学分规则类别或类型与数据库不一致")


def post_credit_entry(*, actor_user_id: int, item: dict[str, Any]) -> dict[str, Any]:
    _settlement_enabled()
    user = user_context(actor_user_id) or {}
    permissions = set(user.get("permissions", []))
    if not {"plans:credit_settlement_manage", "plans:credit_settlement_post"}.issubset(permissions):
        raise PermissionError("无权正式入账学分")
    if not item.get("rule_version") or not item.get("rule_snapshot"):
        raise LearningCreditError("正式入账必须冻结学分规则快照")
    if not item.get("rule_version_id") or not item.get("rule_key"):
        raise LearningCreditError("正式入账必须绑定学分规则版本和规则键")
    with transaction() as connection:
        rule = execute(
            connection,
            "SELECT v.id AS version_id, v.version_label, v.status AS version_status, "
            "r.rule_key, r.credit_category, r.credit_type, r.status AS rule_status "
            "FROM learning_credit_rule_versions v "
            "JOIN learning_credit_rules r ON r.rule_version_id=v.id "
            "WHERE v.id=? AND r.rule_key=? LIMIT 1",
            (item["rule_version_id"], item["rule_key"]),
        ).fetchone()
        _validate_post_rule(connection, item, rule)
        return _insert_entry(connection, item, status="POSTED", actor_user_id=actor_user_id)



def post_reading_entries(*, connection, actor_user_id: int, items: list[dict]) -> list[dict]:
    """Write a bounded reading group atomically, retaining every member/day key.

    Caller owns the transaction, member locks, scope and frozen-source preview.
    No commit or cross-request cache is allowed here. Unique conflicts roll back
    the whole step; the ordinary reconciliation path handles a later resume.
    """
    _settlement_enabled()
    user = user_context(actor_user_id) or {}
    if not {"plans:credit_settlement_manage", "plans:credit_settlement_post"}.issubset(set(user.get("permissions", []))):
        raise PermissionError("无权正式入账学分")
    if not items or len(items) > 25:
        raise LearningCreditError("读书批量入账每段最多25条")
    rules = {}
    for item in items:
        if (item.get("credit_type") != "DAILY_READING" or item.get("source_type") != "LEARNING_ACTIVITY_DAILY_READING"
            or not item.get("rule_version") or not item.get("rule_snapshot")
            or not item.get("rule_version_id") or not item.get("rule_key")):
            raise LearningCreditError("读书入账必须绑定冻结规则和每日来源")
        key = (item["rule_version_id"], item["rule_key"])
        if key not in rules:
            rules[key] = execute(connection,
                "SELECT v.id AS version_id,v.version_label,v.status AS version_status,"
                "r.rule_key,r.credit_category,r.credit_type,r.status AS rule_status "
                "FROM learning_credit_rule_versions v JOIN learning_credit_rules r ON r.rule_version_id=v.id "
                "WHERE v.id=? AND r.rule_key=? LIMIT 1", key).fetchone()
        _validate_post_rule(connection, item, rules[key])
    from app.services.credit_opening_balances import guard_regular_posts
    guard_regular_posts(connection, items)
    keys = [item["idempotency_key"] for item in items]
    if len(set(keys)) != len(keys):
        raise LearningCreditError("读书入账包含重复的学员日期")
    placeholders = ",".join("?" for _ in keys)
    existing = execute(connection, "SELECT id FROM learning_credit_entries WHERE idempotency_key IN (" + placeholders + ")", tuple(keys)).fetchall()
    if existing:
        # Retain the original exact-field conflict semantics for retries.
        return [_insert_entry(connection, item, status="POSTED", actor_user_id=actor_user_id) for item in items]
    now = _db_timestamp(connection)
    values = []
    for item in items:
        occurred_at, precision, year, month = _occurrence_fields(item)
        values.extend((int(item["member_id"]), item["credit_category"], item["credit_type"], item["points"],
            item["source_type"], str(item["source_id"]), item.get("class_org_unit_id"), item.get("learning_cycle_id"),
            item["rule_key"], str(item["rule_version"]), item["rule_version_id"], _json(item["rule_snapshot"]),
            occurred_at, precision, year, month, now, "POSTED", item["idempotency_key"],
            item.get("reversal_of_entry_id"), actor_user_id, now, now))
    execute(connection, "INSERT INTO learning_credit_entries "
        "(member_id,credit_category,credit_type,points,source_type,source_id,class_org_unit_id,learning_cycle_id,"
        "rule_key,rule_version,rule_version_id,rule_snapshot_json,occurred_at,occurred_precision,occurred_year,"
        "occurred_month,posted_at,status,idempotency_key,reversal_of_entry_id,created_by,created_at,updated_at) VALUES "
        + ",".join("(" + ",".join("?" for _ in range(23)) + ")" for _ in items), tuple(values))
    rows = execute(connection, "SELECT * FROM learning_credit_entries WHERE idempotency_key IN (" + placeholders + ")", tuple(keys)).fetchall()
    by_key = {row["idempotency_key"]: _entry_payload(row) for row in rows}
    return [by_key[key] for key in keys]


def settle_study_meeting(*, actor_user_id: int, session_id: int) -> dict[str, Any]:
    """Reject the retired direct-post path; study credits require an approved batch."""

    del actor_user_id, session_id
    raise LearningCreditError("学习会学分必须通过统一结算批次审批后入账")


def reverse_credit_entry(*, actor_user_id: int, entry_id: int, reason: str) -> dict[str, Any]:
    _settlement_enabled()
    user = user_context(actor_user_id) or {}
    permissions = set(user.get("permissions", []))
    if not {"plans:credit_settlement_manage", "plans:credit_settlement_reverse"}.issubset(permissions):
        raise PermissionError("无权冲销学分")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 1000:
        raise LearningCreditError("冲销必须填写原因，且不超过1000字")
    with transaction() as connection:
        original = execute(connection, "SELECT * FROM learning_credit_entries WHERE id=?", (entry_id,)).fetchone()
        if not original:
            raise LearningCreditError("学分账本记录不存在")
        original = dict(original)
        if not original.get("class_org_unit_id"):
            raise PermissionError("无组织范围的学分记录不能由当前权限冲销")
        if not _scope_allows(actor_user_id, original["class_org_unit_id"]):
            raise PermissionError("学分记录不在当前组织授权范围内")
        if original.get("reversal_of_entry_id") is not None:
            raise LearningCreditError("冲销记录不能再次冲销")
        existing = _existing_entry(connection, f"REVERSAL:{entry_id}")
        if existing:
            return _entry_payload(existing)
        if original["status"] != "POSTED":
            raise LearningCreditError("只有已正式入账记录可以冲销")
        reversal_key = f"REVERSAL:{entry_id}"
        item = {
            "member_id": original["member_id"],
            "credit_category": original["credit_category"],
            "credit_type": original["credit_type"],
            "points": -float(original["points"]),
            "source_type": "REVERSAL",
            "source_id": str(entry_id),
            "class_org_unit_id": original["class_org_unit_id"],
            "learning_cycle_id": original["learning_cycle_id"],
            "rule_key": original["rule_key"],
            "rule_version": original["rule_version"],
            "rule_version_id": original["rule_version_id"],
            "rule_snapshot": {**_decode(original["rule_snapshot_json"]), "reversal_reason": reason.strip()},
            "occurred_at": original["occurred_at"],
            "occurred_precision": original.get("occurred_precision") or OCCURRED_EXACT_DATE,
            "occurred_year": original.get("occurred_year"),
            "occurred_month": original.get("occurred_month"),
            "idempotency_key": reversal_key,
            "reversal_of_entry_id": entry_id,
        }
        reversal = _insert_entry(connection, item, status="POSTED", actor_user_id=actor_user_id)
        # The original row is an immutable posted fact.  A reversal is a new
        # negative entry linked by reversal_of_entry_id; changing the original
        # status would make the ledger only partially append-only.
        write_audit(
            connection,
            actor_user_id=actor_user_id,
            action="learning_credit.entry.reverse",
            resource_type="learning_credit_entry",
            resource_id=str(entry_id),
            org_unit_id=original["class_org_unit_id"],
            purpose=reason.strip(),
            before={"status": original["status"], "points": original["points"]},
            after={"status": original["status"], "reversal_entry_id": reversal["id"], "points": reversal["points"]},
        )
        return reversal
