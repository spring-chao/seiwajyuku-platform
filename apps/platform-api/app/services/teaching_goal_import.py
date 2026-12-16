"""Preview and apply one class worksheet against its current formal roster."""
from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from io import BytesIO
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from app.db import execute, transaction
from app.services.audit import write_audit
from app.services.iam import accessible_org_ids
from app.services.teaching_goals import _progress, record_goal_progress
from app.services.study_membership import group_roster
from app.services.teaching_goal_catalog import GOALS
from app.services.wechat_learning import _now_for_database

MAX_FILE_SIZE = 4 * 1024 * 1024
YEAR_LABELS = ("第一年教学目标", "第二年教学目标", "第三年教学目标")
ANSWERS = {"1": 1, "是": 1, "已达成": 1, "0": 0, "否": 0, "未达成": 0}


def _text(value):
    return str(value).strip() if value is not None else ""


def _sheet_records(content, year):
    if not content or len(content) > MAX_FILE_SIZE:
        raise ValueError("请选择 4 MB 以内的 xlsx 文件")
    with ZipFile(BytesIO(content)) as archive:
        if sum(info.file_size for info in archive.infolist()) > 16 * 1024 * 1024:
            raise ValueError("工作簿过大，请仅保留本班数据")
    book = load_workbook(BytesIO(content), read_only=True, data_only=False, keep_links=False)
    try:
        label = YEAR_LABELS[year - 1]
        matches = []
        for sheet in book:
            headers = list(sheet.iter_rows(min_row=2, max_row=4, max_col=100, values_only=True))
            for index, row in enumerate(headers):
                if label in row and "姓名" in row and index + 1 < len(headers):
                    matches.append((sheet, row, headers[index + 1], index + 4))
        if len(matches) != 1:
            raise ValueError(f"请保留一张包含「{label}」和「姓名」表头的工作表")
        sheet, headings, titles, first_data_row = matches[0]
        expected = {title: (code, stage) for code, stage, title in GOALS if (stage-1)//12+1 == year}
        columns = [(i, *expected[t]) for i, t in enumerate(titles) if t in expected]
        if len(columns) != len(expected) or len({code for _, code, _ in columns}) != len(expected):
            raise ValueError("教学目标表头有缺失或重复，请使用对应学年的原表")
        name_column = headings.index("姓名")
        group_column = headings.index("小组") if "小组" in headings else None
        records = []
        for number, row in enumerate(sheet.iter_rows(min_row=first_data_row, max_col=100, values_only=True), first_data_row):
            if number > 2000:
                raise ValueError("一个班级的工作表最多支持 2000 行")
            if _text(row[0]) in {"合计人数", "合计", "统计"}:
                break
            if any(_text(v).startswith("践行落地") and "月份" in _text(v) for v in row[:4]):
                continue
            answers = [(code, stage, _text(row[i])) for i, code, stage in columns if _text(row[i])]
            if answers:
                records.append((number, _text(row[name_column]), _text(row[group_column]) if group_column is not None else "", answers))
        return records
    finally:
        book.close()


def import_goals(user_id, class_id, year, content, preview_id=None):
    allowed = accessible_org_ids(user_id, "plans:period_write")
    if allowed is not None and class_id not in allowed:
        raise PermissionError("无权导入该班级")
    if not 1 <= year <= 3:
        raise ValueError("请选择对应学年")
    try:
        records = _sheet_records(content, year)
    except (BadZipFile, KeyError, InvalidFileException, OSError, SyntaxError) as exc:
        raise ValueError("无法读取工作簿，请选择原格式的 xlsx 文件") from exc
    with transaction() as connection:
        now = _now_for_database(connection)
        binding, current = _progress(connection, class_id, now, for_update=bool(preview_id))
        if not current:
            raise ValueError("该班尚未进入学习周期")
        roster = defaultdict(list)
        for person in group_roster(connection, class_id=class_id, include_ungrouped=True):
            roster[_text(person["name"])].append(person)
        existing = {
            (r["member_id"], r["goal_code"]): r["achieved"] for r in execute(
                connection, "SELECT member_id, goal_code, achieved FROM teaching_goal_responses "
                "WHERE binding_id=?", (binding["id"],),
            ).fetchall()
        }
        errors, writes, seen = [], [], set()
        unchanged = 0
        for number, name, group, answers in records:
            people = [p for p in roster[name] if not group or _text(p["group_name"]) == group]
            if len(people) != 1:
                errors.append(f"第 {number} 行无法唯一匹配本班在册学长，请核对姓名和小组")
                continue
            member_id = people[0]["member_id"]
            if member_id in seen:
                errors.append(f"第 {number} 行重复填写同一学长")
                continue
            seen.add(member_id)
            for code, stage, value in answers:
                if stage > current or value not in ANSWERS:
                    errors.append(f"第 {number} 行第 {stage} 阶段未开放或填写值无效")
                    continue
                answer = ANSWERS[value]
                previous = existing.get((member_id, code))
                if previous is None:
                    writes.append((member_id, code, answer))
                elif previous == answer:
                    unchanged += 1
                else:
                    errors.append(f"第 {number} 行第 {stage} 阶段与已保存答案冲突")
        digest = hashlib.sha256(json.dumps([
            class_id, binding["id"], year, current, hashlib.sha256(content).hexdigest(), writes,
            unchanged, errors,
        ], ensure_ascii=False).encode()).hexdigest()
        if preview_id is not None:
            if errors or preview_id != digest:
                raise ValueError("记录已变化或仍有冲突，请重新预览")
            for member_id, code, answer in writes:
                key = (binding["id"], member_id, code)
                if (member_id, code) in existing:
                    execute(connection, "UPDATE teaching_goal_responses SET achieved=?, deferred_month=NULL, updated_at=? "
                            "WHERE binding_id=? AND member_id=? AND goal_code=? AND achieved IS NULL", (answer, now, *key))
                else:
                    execute(connection, "INSERT INTO teaching_goal_responses(binding_id,member_id,goal_code,achieved,updated_at) "
                            "VALUES(?,?,?,?,?)", (*key, answer, now))
            if writes:
                record_goal_progress(connection, class_id, now, user_id)
                write_audit(connection, actor_user_id=user_id, action="TEACHING_GOALS_IMPORT",
                            resource_type="class_learning_binding", resource_id=str(binding["id"]),
                            org_unit_id=class_id, after={"year": year, "responses": len(writes), "preview_id": digest})
        return {"preview_id": digest, "members": len(seen), "writes": len(writes),
                "unchanged": unchanged, "errors": errors[:30], "error_count": len(errors)}
