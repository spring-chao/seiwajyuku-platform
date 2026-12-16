from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment

from app.db import execute, transaction
from app.services.audit import write_audit
from app.services.credit_source_exports import _safe_text, _sheet
from app.services.learning_cycle_schedule import parse_utc_datetime

from app.services.learning_cycles import _active_binding, _cycle_at, _latest_binding
from app.services.wechat_learning import _now_for_database

from app.services.teaching_goal_catalog import GOALS
from app.services.study_membership import CURRENT_CLASS_ID_SQL, group_roster
from app.services.iam import accessible_org_ids

CHINA_TIME = timezone(timedelta(hours=8))


def _reminder_month() -> str:
    return datetime.now(CHINA_TIME).strftime("%Y-%m")


def _month(at):
    return parse_utc_datetime(at).astimezone(CHINA_TIME).strftime("%Y-%m")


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
    result = []
    with transaction() as connection:
        now = _now_for_database(connection)
        slot = _reminder_month()
        for org in _member_classes(connection, member_id):
            binding, cycle = _progress(connection, org["id"], now)
            if not cycle:
                continue
            answers = {
                row["goal_code"]: row for row in execute(
                    connection,
                    "SELECT goal_code, achieved, deferred_month, updated_at FROM teaching_goal_responses "
                    "WHERE binding_id=? AND member_id=?",
                    (binding["id"], member_id),
                ).fetchall()
            }
            key = hashlib.sha256(f"{member_id}:{binding['id']}".encode()).hexdigest()[:24]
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
                    "reminder_key": key,
                    "reminder_slot": slot,
                    "prompt": (
                        binding["status"] == "ACTIVE" and deferred != slot
                        and (achieved is None or _month(answer["updated_at"]) != slot)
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

        if not later:
            record_goal_progress(connection, org["id"], now)


def get_class_goal_report(user_id: int, class_id: str) -> dict:
    allowed = accessible_org_ids(user_id, "plans:read")
    if allowed is not None and class_id not in allowed:
        raise PermissionError("无权查看该班级")
    with transaction() as connection:
        return _class_report(connection, class_id, _now_for_database(connection))


def _class_report(connection, class_id, now, *, include_members=False):
    roster = group_roster(connection, class_id=class_id, include_ungrouped=True)
    roster_ids = {row["member_id"] for row in roster}
    binding, cycle = _progress(connection, class_id, now)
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
    opened = {item["code"] for item in items}
    by_member = {}
    for row in rows:
        if row["goal_code"] in opened:
            by_member.setdefault(row["member_id"], []).append(int(row["achieved"]))
    groups = {}
    for member in roster:
        group = groups.setdefault(member["group_org_unit_id"], {
            "name": _safe_text(member["group_name"] or "未分组"), "members": 0, "yes": 0, "no": 0,
        })
        answers = by_member.get(member["member_id"], [])
        group["members"] += 1
        group["yes"] += sum(answers)
        group["no"] += len(answers) - sum(answers)
    summary = {"name": "全班合计", "members": total,
               "yes": sum(i["yes"] for i in items), "no": sum(i["no"] for i in items)}
    for group in [summary, *groups.values()]:
        possible = group["members"] * len(items)
        answered = group["yes"] + group["no"]
        group.update(unanswered=possible - answered,
                     achievement_rate=group["yes"] / possible if possible else None,
                     response_rate=answered / possible if possible else None)
    report = {"roster_count": total, "items": items, "summary": summary,
            "groups": sorted(groups.values(), key=lambda group: group["name"]),
            "class_name": _safe_text(roster[0]["class_name"]) if roster else ""}

    if include_members:
        answers = {(r["member_id"], r["goal_code"]): bool(r["achieved"]) for r in rows}
        report.update(cycle=cycle, month=_month(now))
        report["people"] = [
            ([_safe_text(m["class_name"]), _safe_text(m["group_name"] or "未分组"),
              _safe_text(m["member_code"]), _safe_text(m["name"])],
             [answers.get((m["member_id"], item["code"])) for item in items])
            for m in roster
        ]
    return report


def _personal_sheets(book, report):
    identity = ["班级", "小组", "学员编号", "学员姓名"]
    summary, details = [], []
    for person, answers in report["people"]:
        yes, no = answers.count(True), answers.count(False)
        total = len(answers)
        summary.append([*person, total, yes, no, total - yes - no,
                        yes / total if total else None, (yes + no) / total if total else None])
        for goal, answer in zip(report["items"], answers):
            status = "未填写" if answer is None else "已完成" if answer else "未完成"
            details.append([*person, (goal["stage"] - 1) // 12 + 1, goal["stage"], goal["question"], status])
    sheet = _sheet(book, "个人汇总", [*identity, "应评项数", "已完成", "未完成（已评）", "未填写",
                                    "达成率", "填报率"], summary)
    sheet.freeze_panes = "E2"
    for row in sheet.iter_rows(min_row=2, min_col=9, max_col=10):
        for cell in row:
            cell.number_format = "0.0%"
    detail = _sheet(book, "个人明细", [*identity, "学年", "学习阶段", "教学目标", "自评结果"], details)
    detail.freeze_panes = "E2"
    detail.column_dimensions["G"].width = 72
    wrap = Alignment(wrap_text=True, vertical="center")
    for row in detail.iter_rows(min_row=2, min_col=7, max_col=7):
        row[0].alignment = wrap
        detail.row_dimensions[row[0].row].height = 44


def export_class_goals(user_id: int, class_id: str, *, include_members=False) -> bytes:
    permissions = ["plans:read", "exports:normal"]
    if include_members:
        permissions.append("members:read")
    for permission in permissions:
        allowed = accessible_org_ids(user_id, permission)
        if allowed is not None and class_id not in allowed:
            raise PermissionError("无权导出该班级")
    with transaction() as connection:
        report = _class_report(connection, class_id, _now_for_database(connection),
                               include_members=include_members)
    book = Workbook()
    book.remove(book.active)
    labels = ["已达成", "未达成", "未填写", "达成率", "填报率"]
    fields = ("yes", "no", "unanswered", "achievement_rate", "response_rate")
    for name, headers, rows, keys in (
        ("班级与小组", ["小组", "在册人数"], [report["summary"], *report["groups"]], ("name", "members")),
        ("目标明细", ["学习阶段", "教学目标"], report["items"], ("stage", "question")),
    ):
        values = [[report["class_name"], *(row[k] for k in (*keys, *fields))] for row in rows]
        sheet = _sheet(book, name, ["班级", *headers, *labels], values)
        sheet.freeze_panes = "D2"
        if name == "目标明细":
            sheet.column_dimensions["C"].width = 64
        for row in list(sheet.rows)[1:]:
            if name == "目标明细":
                row[2].alignment = Alignment(wrap_text=True, vertical="center")
                sheet.row_dimensions[row[2].row].height = 44
            for cell in row[-2:]:
                cell.number_format = "0.0%"
    if include_members:
        from app.services.teaching_goal_matrix import add_goal_matrices
        add_goal_matrices(book, report)
        _personal_sheets(book, report)
    stream = BytesIO()
    book.save(stream)
    with transaction() as connection:
        write_audit(connection, actor_user_id=user_id, action="learning.teaching_goals.export",
                    resource_type="teaching_goals", org_unit_id=class_id,
                    after={"items": len(report["items"]), "members": report["roster_count"],
                           "include_members": include_members})
    return stream.getvalue()


PROGRESS_ACTION = "learning.teaching_goals.progress"


def record_goal_progress(connection, class_id, now, actor=None):
    """Keep a non-identifying monthly history alongside the mutable responses."""
    report = _class_report(connection, class_id, now)
    write_audit(connection, actor_user_id=actor, action=PROGRESS_ACTION,
                resource_type="teaching_goal_month", resource_id=_month(now), org_unit_id=class_id,
                after={"yes": report["summary"]["yes"],
                       "possible": report["roster_count"] * len(report["items"])})


def _visible_units(connection, allowed):
    units = {row["id"]: row for row in execute(connection,
        "SELECT id,name,parent_id,unit_type,is_active FROM org_units").fetchall()}
    result = {}
    for cid, unit in units.items():
        if unit["unit_type"] not in ("CLASS", "SPECIAL_COHORT") or not unit["is_active"]:
            continue
        if allowed is not None and cid not in allowed:
            continue
        parent, seen = units.get(unit["parent_id"]), set()
        while parent and parent["unit_type"] not in ("REGIONAL_CENTER", "GUIDANCE_GROUP"):
            if parent["id"] in seen:
                parent = None
                break
            seen.add(parent["id"])
            parent = units.get(parent["parent_id"])
        result[cid] = {"class_id": cid, "class_name": _safe_text(unit["name"]),
                       "center_id": parent["id"] if parent else "",
                       "center_name": _safe_text(parent["name"]) if parent else "未分配分中心"}
    return result


def _current_counts(connection, ids, now):
    # Batch the current month across all visible classes.
    marks = ",".join("?" for _ in ids)
    bindings = execute(connection, f"""
        SELECT b.class_org_unit_id AS cid,b.id,lc.learning_cycle_index AS stage,b.status
        FROM class_learning_bindings b LEFT JOIN class_learning_cycles lc
          ON lc.binding_id=b.id AND lc.cycle_status IN ('OPEN','CLOSED') AND lc.opened_at<=?
        WHERE b.class_org_unit_id IN ({marks})
        ORDER BY CASE WHEN b.status='ACTIVE' THEN 0 ELSE 1 END,
                 CASE WHEN b.status='ACTIVE' THEN b.started_at ELSE b.updated_at END DESC,
                 b.id DESC,lc.opened_at DESC,lc.learning_cycle_index DESC
    """, (now, *ids)).fetchall()
    latest = {}
    for row in bindings:
        latest.setdefault(row["cid"], row)
    active = {row["id"]: (cid, {code for code, stage, _ in GOALS if stage <= row["stage"]})
              for cid, row in latest.items() if row["status"] in ("ACTIVE", "COMPLETED") and row["stage"]}
    if not active:
        return {}
    roster = {cid: set() for cid in ids}
    for row in execute(connection, f"SELECT m.id,c.id AS cid FROM members m JOIN org_units c "
                       f"ON c.id={CURRENT_CLASS_ID_SQL} WHERE m.status='ACTIVE' AND c.id IN ({marks})", ids).fetchall():
        roster[row["cid"]].add(row["id"])
    result = {cid: [0, len(roster[cid]) * len(codes)] for cid, codes in active.values()}
    binding_marks = ",".join("?" for _ in active)
    for row in execute(connection, "SELECT binding_id,member_id,goal_code FROM teaching_goal_responses "
                       f"WHERE achieved=1 AND binding_id IN ({binding_marks})", tuple(active)).fetchall():
        cid, codes = active[row["binding_id"]]
        if row["member_id"] in roster[cid] and row["goal_code"] in codes:
            result[cid][0] += 1
    return result


def _rate_row(unit, counts):
    yes, possible = map(sum, zip(*counts))
    return {**unit, "months": [n / d if d else None for n, d in counts],
            "yes": yes, "possible": possible, "annual_rate": yes / possible if possible else None}


def annual_goal_report(user_id, year, *, exporting=False):
    allowed = accessible_org_ids(user_id, "plans:read")
    if exporting:
        scope = accessible_org_ids(user_id, "exports:normal")
        if scope is not None:
            allowed = scope if allowed is None else allowed & scope
    with transaction() as c:
        units = _visible_units(c, allowed)
        if not units:
            raise PermissionError("没有可统计的班级")
        now = _now_for_database(c)
        current = _month(now)
        counts = {cid: [[0, 0] for _ in range(12)] for cid in units}
        keys = sorted(units)
        for offset in range(0, len(keys), 400):
            ids = tuple(keys[offset:offset + 400])
            marks = ",".join("?" for _ in ids)
            history = execute(c, f"""
                SELECT org_unit_id,resource_id,after_json FROM audit_logs WHERE id IN (
                    SELECT MAX(id) FROM audit_logs WHERE action=? AND resource_type='teaching_goal_month'
                    AND resource_id>=? AND resource_id<=? AND resource_id<?
                    AND org_unit_id IN ({marks}) GROUP BY org_unit_id,resource_id
                )
            """, (PROGRESS_ACTION, f"{year}-01", f"{year}-12", current, *ids)).fetchall()
            for row in history:
                data = json.loads(row["after_json"])
                counts[row["org_unit_id"]][int(row["resource_id"][-2:])-1] = [data["yes"], data["possible"]]
            if year == int(current[:4]):
                for cid, pair in _current_counts(c, ids, now).items():
                    counts[cid][int(current[-2:])-1] = pair
        centers, classes = {}, []
        for cid, unit in units.items():
            classes.append(_rate_row(unit, counts[cid]))
            center = centers.setdefault(unit["center_id"], [[0, 0] for _ in range(12)])
            for totals, (yes, possible) in zip(center, counts[cid]):
                totals[0] += yes
                totals[1] += possible
        center_names = {u["center_id"]: u["center_name"] for u in units.values()}
        rollup = [_rate_row({"center_id": key, "center_name": center_names[key]}, values)
                  for key, values in centers.items()]
        if exporting:
            write_audit(c, actor_user_id=user_id, action="learning.teaching_goals.annual_export",
                        resource_type="teaching_goal_year", resource_id=str(year),
                        after={"classes": len(classes), "centers": len(rollup)})
    return {"year": year, "centers": sorted(rollup, key=lambda r: r["center_name"]),
            "classes": sorted(classes, key=lambda r: (r["center_name"], r["class_name"]))}


def annual_goal_excel(user_id, year):
    report = annual_goal_report(user_id, year, exporting=True)
    book = Workbook()
    book.remove(book.active)
    for label, key in (("分中心", "centers"), ("班级", "classes")):
        headers = ["分中心", "班级", *(f"{m}月" for m in range(1, 13)), "年度达成率", "累计达成项", "累计应评项"]
        values = [[row["center_name"], row.get("class_name", "分中心合计"), *row["months"],
                   row["annual_rate"], row["yes"], row["possible"]] for row in report[key]]
        sheet = _sheet(book, f"{year}年{label}达成率", headers, values)
        for row in list(sheet.rows)[1:]:
            for cell in row[2:15]:
                cell.number_format = "0.0%"
        for letter in "CDEFGHIJKLMNO":
            sheet.column_dimensions[letter].width = 14
    stream = BytesIO()
    book.save(stream)
    return stream.getvalue()
