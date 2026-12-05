from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

from app.db import execute, transaction
from app.services.learning_cycles import _active_binding, _cycle_at, _latest_binding
from app.services.wechat_learning import _now_for_database

from app.services.teaching_goal_catalog import GOALS
from app.services.study_membership import CURRENT_CLASS_ID_SQL, group_roster
from app.services.iam import accessible_org_ids

CHINA_TIME = timezone(timedelta(hours=8))


def _reminder_month() -> str:
    return datetime.now(CHINA_TIME).strftime("%Y-%m")


def _member_classes(connection, member_id: int):
    return execute(
        connection,
        f"SELECT o.id, o.name FROM members m JOIN org_units o ON o.id={CURRENT_CLASS_ID_SQL} "
        "WHERE m.id=? AND m.status='ACTIVE'",
        (member_id,),
    ).fetchall()


def _progress(connection, class_id: str, now: str, *, for_update=False):
    binding = _active_binding(connection, class_id, for_update=for_update)
    if not binding:
        latest = _latest_binding(connection, class_id)
        if latest and latest["status"] == "COMPLETED":
            binding = latest
    cycle = _cycle_at(connection, binding["id"], now) if binding else None
    return binding, int(cycle["learning_cycle_index"]) if cycle else 0


def get_member_goals(member_id: int) -> list[dict]:
    month = _reminder_month()
    result = []
    with transaction() as connection:
        now = _now_for_database(connection)
        for org in _member_classes(connection, member_id):
            binding, cycle = _progress(connection, org["id"], now)
            if not cycle:
                continue
            answers = {
                row["goal_code"]: row for row in execute(
                    connection,
                    "SELECT goal_code, achieved, deferred_month FROM teaching_goal_responses "
                    "WHERE binding_id=? AND member_id=?",
                    (binding["id"], member_id),
                ).fetchall()
            }
            for code, stage, question in GOALS:
                if stage > cycle:
                    break
                answer = answers.get(code)
                achieved = answer["achieved"] if answer else None
                deferred = answer["deferred_month"] if answer else None
                same_year = (stage - 1) // 12 == (cycle - 1) // 12
                result.append({
                    "key": f'{binding["id"]}-{code}',
                    "binding_id": binding["id"],
                    "class_name": org["name"],
                    "code": code,
                    "stage": stage,
                    "question": question,
                    "year": (stage - 1) // 12 + 1,
                    "achieved": None if achieved is None else bool(achieved),
                    "prompt": (
                        binding["status"] == "ACTIVE" and achieved is None and deferred != month
                        and (same_year or deferred is not None)
                    ),
                })
    return result


def save_member_goal(member_id: int, binding_id: int, code: str, decision: str) -> None:
    stage = next((stage for goal, stage, _ in GOALS if goal == code), None)
    if stage is None or decision not in ("yes", "no", "later"):
        raise ValueError("教学目标或选项无效")
    with transaction() as connection:
        now = _now_for_database(connection)
        for org in _member_classes(connection, member_id):
            binding, cycle = _progress(connection, org["id"], now, for_update=True)
            if binding and binding["id"] == binding_id and cycle >= stage:
                break
        else:
            raise PermissionError("当前无法填写该教学目标")

        later = decision == "later"
        achieved = None if later else int(decision == "yes")
        month = _reminder_month() if later else None
        # A deferred request from another device must never clear an answer.
        if isinstance(connection, sqlite3.Connection):
            conflict = (
                "ON CONFLICT(binding_id, member_id, goal_code) DO UPDATE "
                "SET deferred_month=excluded.deferred_month, updated_at=excluded.updated_at "
                "WHERE teaching_goal_responses.achieved IS NULL" if later else
                "ON CONFLICT(binding_id, member_id, goal_code) DO UPDATE "
                "SET achieved=excluded.achieved, deferred_month=NULL, updated_at=excluded.updated_at"
            )
        else:
            conflict = (
                "ON DUPLICATE KEY UPDATE deferred_month=IF(achieved IS NULL, VALUES(deferred_month), deferred_month), "
                "updated_at=IF(achieved IS NULL, VALUES(updated_at), updated_at)" if later else
                "ON DUPLICATE KEY UPDATE achieved=VALUES(achieved), deferred_month=NULL, updated_at=VALUES(updated_at)"
            )
        execute(
            connection,
            "INSERT INTO teaching_goal_responses "
            "(binding_id, member_id, goal_code, achieved, deferred_month, updated_at) "
            "VALUES(?, ?, ?, ?, ?, ?) " + conflict,
            (binding_id, member_id, code, achieved, month, now),
        )


def get_class_goal_report(user_id: int, class_id: str) -> dict:
    allowed = accessible_org_ids(user_id, "plans:read")
    if allowed is not None and class_id not in allowed:
        raise PermissionError("无权查看该班级")
    with transaction() as connection:
        roster_ids = {row["member_id"] for row in group_roster(connection, class_id=class_id, include_ungrouped=True)}
        binding, cycle = _progress(connection, class_id, _now_for_database(connection))
        rows = execute(
            connection,
            "SELECT member_id, goal_code, achieved FROM teaching_goal_responses "
            "WHERE binding_id=? AND achieved IS NOT NULL",
            (binding["id"],),
        ).fetchall() if cycle else []

    counts: dict[str, list[int]] = {}
    for row in rows:
        if row["member_id"] in roster_ids:
            counts.setdefault(row["goal_code"], [0, 0])[int(row["achieved"])] += 1
    total = len(roster_ids)
    items = []
    for code, stage, question in GOALS:
        if stage > cycle:
            break
        no, yes = counts.get(code, [0, 0])
        items.append({
            "code": code, "stage": stage, "question": question,
            "yes": yes, "no": no, "unanswered": total - yes - no,
            "achievement_rate": yes / total if total else None,
            "response_rate": (yes + no) / total if total else None,
        })
    return {"roster_count": total, "items": items}
