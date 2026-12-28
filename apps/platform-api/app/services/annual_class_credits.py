"""Class credit boards by selected date range or learning year."""
import re
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from io import BytesIO
from itertools import groupby

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter

from app.db import execute, transaction
from app.services import credit_source_imports, credit_year_allocations, learning_credits, monthly_core_export, reading_weekly_export
from app.services.audit import write_audit
from app.services.class_meeting_evaluation import (
    CATEGORIES, CREDIT_COLORS, GRID, LABELS, PERCENT, _counselors, _fill,
)
from app.services.credit_monthly_targets import monthly_target
from app.services.credit_source_exports import _literal, _safe_text
from app.services.learning_activity_credits import SHANGHAI
from app.services.learning_cycle_schedule import parse_utc_datetime
from app.services.learning_requirement_policy import exemption_reason
from app.services.learning_org_catalog import class_catalog

BANDS = (*LABELS, "线上课程", "报告会", "游学")
COLORS = (*CREDIT_COLORS, "FFC000", "8064A2")
TYPE_BAND = {key: i for i, key in enumerate(CATEGORIES)}
TYPE_BAND.update({
    "LEGACY_READING_AND_SHARE": 0, "LEGACY_GROUP_MEETING": 1, "LEGACY_CLASS_MEETING": 2,
    "COURSE_COMPLETION": 4, "ONLINE_COURSE": 4, "LEGACY_ONLINE_COURSE": 4,
    "REPORT_EVENT": 5, "REPORT_MEETING": 5, "NATIONAL_REPORT": 5,
    "CENTER_QUARTERLY_REPORT": 5, "LEGACY_REPORT_EVENT": 5,
    "STUDY_TOUR": 6, "LEGACY_STUDY_TOUR": 6,
})
DAY = timedelta(days=1)


def _day(value):
    return parse_utc_datetime(value).astimezone(SHANGHAI).date()


def _period(c, class_id, cutoff, requested):
    bindings = execute(c, "SELECT id,started_at,ended_at FROM class_learning_bindings "
                       "WHERE class_org_unit_id=? AND status IN ('ACTIVE','COMPLETED','ENDED') "
                       "ORDER BY started_at DESC,id DESC", (class_id,)).fetchall()
    binding = next((b for b in bindings if _day(b["started_at"]) <= cutoff), None)
    if not binding:
        raise ValueError("所选月份尚无班级学习计划，无法确定学年")
    bid = binding["id"]
    start = _day(binding["started_at"])
    if binding["ended_at"]:
        cutoff = min(cutoff, _day(binding["ended_at"]))
    baseline = execute(c, "SELECT completed_days,cutoff_date FROM learning_credit_class_progress "
                       "WHERE binding_id=?", (bid,)).fetchone() if credit_year_allocations.available(c) else None
    cycles = execute(c, "SELECT learning_cycle_index,opened_at,class_meeting_status,actual_class_meeting_at "
                     "FROM class_learning_cycles WHERE binding_id=? AND cycle_status IN ('OPEN','CLOSED') "
                     "ORDER BY learning_cycle_index", (bid,)).fetchall()
    # Imported balances have no monthly breakdown. Start after the confirmed cutoff.
    first_year = 1
    if baseline:
        first_year += int(baseline["completed_days"]) // 12
        start = date.fromisoformat(str(baseline["cutoff_date"])[:10]) + DAY
    elif cycles and cycles[0]["learning_cycle_index"] > 1:
        # Migrated classes can have a partial schedule only. Follow their opened plan stages.
        starts = {}
        for row in cycles:
            opened = _day(row["opened_at"])
            if opened <= cutoff:
                starts.setdefault((row["learning_cycle_index"] - 1) // 12 + 1, opened)
        year = requested or max(starts, default=0)
        if year not in starts:
            raise ValueError("所选学年没有已开放的学习阶段")
        return year, starts[year], min(cutoff, starts[year + 1] - DAY) if year + 1 in starts else cutoff

    held = sorted(_day(row["actual_class_meeting_at"]) for row in cycles
                  if row["class_meeting_status"] == "HELD" and row["actual_class_meeting_at"]
                  and start <= _day(row["actual_class_meeting_at"]) <= cutoff)
    ends = held[11::12]
    # Include the twelfth meeting in the year it closes.
    year = requested or first_year + sum(end < cutoff for end in ends)
    if not requested and binding["ended_at"] and ends and ends[-1] <= cutoff and len(held) % 12 == 0:
        year = first_year + len(ends) - 1
    index = year - first_year
    if index < 0 or index > len(ends):
        raise ValueError("该学年尚未开始或只有历史年度余额，无法按月拆分")
    return year, ends[index - 1] + DAY if index else start, ends[index] if index < len(ends) else cutoff


def _months(start, end):
    cursor = start.replace(day=1)
    while cursor <= end:
        yield cursor
        cursor = (cursor.replace(day=28) + timedelta(days=4)).replace(day=1)


def _points(c, ids, members, start, end):
    marks = ",".join("?" for _ in ids)
    rows = execute(c, f"""
        SELECT e.member_id, e.credit_type, e.points,
               COALESCE(o.occurred_precision,e.occurred_precision) AS precision_key,
               COALESCE(o.occurred_at,e.occurred_at) AS occurred,
               COALESCE(o.occurred_year,e.occurred_year) AS yr,
               COALESCE(o.occurred_month,e.occurred_month) AS mon
        FROM learning_credit_entries e LEFT JOIN learning_credit_entries o
          ON o.id=e.reversal_of_entry_id AND o.member_id=e.member_id
          AND o.class_org_unit_id=e.class_org_unit_id
        WHERE e.class_org_unit_id IN ({marks}) AND e.status IN ('POSTED','REVERSED')
          AND ((COALESCE(o.occurred_at,e.occurred_at)>=? AND COALESCE(o.occurred_at,e.occurred_at)<?)
            OR (COALESCE(o.occurred_precision,e.occurred_precision)='MONTH'
                AND COALESCE(o.occurred_year,e.occurred_year) BETWEEN ? AND ?))
        """, (*sorted(ids), start.isoformat(), (end + DAY).isoformat(), start.year, end.year)).fetchall()
    included = {m["id"]: m["included_days"] for m in members}
    points = defaultdict(lambda: defaultdict(Decimal))
    for row in rows:
        mid = row["member_id"]
        band = TYPE_BAND.get(row["credit_type"])
        if band is None or mid not in included:
            continue
        if row["precision_key"] == "EXACT_DATE":
            day = date.fromisoformat(str(row["occurred"])[:10])
            if day not in included[mid]:
                continue
            month = day.replace(day=1)
        elif row["precision_key"] == "MONTH":
            month = date(int(row["yr"]), int(row["mon"]), 1)
            last = (month.replace(day=28) + timedelta(days=4)).replace(day=1) - DAY
            if not all(month + timedelta(days=i) in included[mid] for i in range(last.day)):
                continue
        else:
            continue
        points[mid][band, month] += Decimal(str(row["points"]))
    return points


def _ranks(values):
    ranks = {}
    for position, score in enumerate(sorted(values, reverse=True), 1):
        ranks.setdefault(score, position)
    return ranks


def _rows(c, ids, selected, start, end, months, *, targets=None, cutoff_only=False):
    members = reading_weekly_export._roster(c, ids, start, end)
    if not members:
        return [], "所选区间内没有在册学员。"
    counselors = _counselors(c, {m["group_id"] for m in members if m["group_id"]}, end)
    points = _points(c, ids, members, start, end)
    if targets is None:
        targets = {month: monthly_target(c, selected["id"], month)["points"] for month in months}
    display_months = months[-1:] if cutoff_only else months
    totals, groups, output = {}, {}, []
    for n, m in enumerate(members, 1):
        mid, gid = m["id"], m["group_id"]
        active = {day.replace(day=1) for day in m["included_days"]}
        values = points.get(mid, {})
        scores = [values.get((band, month), 0) if month in active and points else None
                  for band in range(len(BANDS)) for month in display_months]
        total = sum(values.values(), Decimal(0)) if points else None
        note = ("停学" if m["status"] == "SUSPENDED" else
                exemption_reason(m["group_name"], selected["name"], metric="reading"))
        if not note and points:
            totals[mid] = total
            if gid:
                group = groups.setdefault(gid, [Decimal(0), Decimal(0)])
                group[0] += sum(score for (band, _), score in values.items() if band < len(CATEGORIES))
                if group[1] is not None:
                    group[1] = (group[1] + sum(targets[t] for t in active)
                                if all(targets[t] for t in active) else None)
        output.append((mid, gid, [n, _safe_text(m["group_name"]), _safe_text(m["name"]),
                                  counselors.get(gid), total, *scores, None, note or None, None, None, None]))
    ranks = _ranks(totals.values())
    rates = {gid: net / full for gid, (net, full) in groups.items() if full}
    group_ranks = _ranks(rates.values())
    for mid, gid, values in output:
        values[-5] = ranks.get(totals.get(mid))
        if gid in groups:
            values[-3:] = [groups[gid][0], rates.get(gid), group_ranks.get(rates.get(gid))]
    note = "总分为七项按月入账净值之和。小组按前四项基础学分合计 ÷ 参评学员在册月份满分合计排名。"
    if not points:
        note += "暂无可按月归属的学分。"
    elif None in targets.values():
        note += "工作日日历不完整的组不计算学分率。"
    if cutoff_only:
        note += "七项明细仅列区间内截止月学分。"
    if totals:
        note += f"班级人均按参评总分 {sum(totals.values()):f} 分 ÷ {len(totals)} 人计算，含零分，不含停学及免学组。"
    elif points:
        note += "无参评学员，不计算人均。"
    return output, note


def _monthly_totals(book, title, months, rows, note):
    sheet = book.create_sheet("逐月累计")
    sheet.freeze_panes = "F5"
    sheet.sheet_view.showGridLines = False
    last = 5 + len(months) * 2
    center = Alignment(vertical="center", horizontal="center", wrap_text=True)
    for n, text in [(1, title + " · 逐月累计"), (2, note)]:
        sheet.merge_cells(start_row=n, start_column=1, end_row=n, end_column=last)
        cell = _literal(sheet, n, 1, text)
        cell.font = Font(name="微软雅黑", size=15 if n == 1 else 10, bold=n == 1)
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        sheet.row_dimensions[n].height = 32 if n == 1 else 46
    for col, label in enumerate(["序号", "小组", "学员姓名", "学习辅导员", "累计总分"], 1):
        sheet.cell(3, col, label)
        sheet.merge_cells(start_row=3, start_column=col, end_row=4, end_column=col)
    for i, month in enumerate(months):
        col = 6 + 2 * i
        sheet.cell(3, col, f"{month.year}年{month.month}月")
        sheet.merge_cells(start_row=3, start_column=col, end_row=3, end_column=col+1)
        sheet.cell(4, col, "当月新增")
        sheet.cell(4, col+1, "截至当月累计")
    for col in range(1, last + 1):
        sheet.column_dimensions[get_column_letter(col)].width = 8 if col == 1 else 18
        for n in (3, 4):
            cell = sheet.cell(n, col)
            cell.alignment, cell.border = center, GRID
            cell.fill = _fill("275747" if n == 3 else "DCEFE9")
            cell.font = Font(name="微软雅黑", size=11, bold=True, color="FFFFFFFF" if n == 3 else "FF183B37")
            sheet.row_dimensions[n].height = 26
    for n, (_, _, row) in enumerate(rows, 5):
        values = row[:5]
        running = None
        for i in range(len(months)):
            # The board stores month columns within each of its seven bands.
            scores = row[5+i:-5:len(months)]
            earned = None
            if any(score is not None for score in scores):
                earned = sum(score for score in scores if score is not None)
                running = (running or 0) + earned
            values.extend([earned, running])
        sheet.row_dimensions[n].height = 24
        for col, value in enumerate(values, 1):
            cell = _literal(sheet, n, col, value)
            cell.alignment, cell.border = center, GRID
            if col == 5 or col > 5 and col % 2 == 1:
                cell.fill = _fill("FFF1E3" if col == 5 else "F0F8F5")
                cell.font = Font(name="微软雅黑", size=11, bold=True)


def _write_board(s, title, months, rows, note, *, member_id=None):
    # A personal extract keeps the original class denominator and ranking.
    # Only ranked rows carry eligible totals, including zero.
    eligible = [row[4] for _, _, row in rows if row[-5] is not None]
    average = sum(eligible, Decimal(0)) / len(eligible) if eligible else None
    if member_id is not None:
        rows = [entry for entry in rows if entry[0] == member_id]
    s.sheet_view.showGridLines = False
    s.freeze_panes = "F6"
    width = len(months)
    last = 11 + len(BANDS) * width
    center = Alignment(vertical="center", horizontal="center", wrap_text=True)
    for n, height in enumerate([34, 46, 22, 36, 26], 1):
        s.row_dimensions[n].height = height
    for n, col, text in [(1, 1, title), (2, 2, note)]:
        s.merge_cells(start_row=n, start_column=col, end_row=n, end_column=last)
        cell = _literal(s, n, col, text)
        cell.font = Font(name="微软雅黑", bold=True, size=20 if n == 1 else 10,
                         color="FF222222" if n == 1 else "FFCC2222")
        cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
    widths = [7, 20, 16, 18, 14, *([14] * (last - 11)), 16, 16, 34, 16, 16, 16]
    header = Font(name="微软雅黑", bold=True, size=11)
    for col, size in enumerate(widths, 1):
        s.column_dimensions[get_column_letter(col)].width = size
        for n in (3, 4, 5):
            cell = s.cell(n, col)
            cell.font, cell.border, cell.alignment = header, GRID, center
    for col, text in [(1, "序号"), (2, "小组"), (3, "学员姓名"), (4, "学习辅导员"),
                      (last-5, "个人学分排名"), (last-4, "人均学分"), (last-3, "备注"), (last-2, "小组基础学分"),
                      (last-1, "小组基础学分率"), (last, "小组学分率排名")]:
        s.cell(3, col, text)
        s.merge_cells(start_row=3, start_column=col, end_row=5, end_column=col)
    s.cell(3, last-4).fill = _fill("FFFF00")
    s.merge_cells(start_row=3, start_column=5, end_row=3, end_column=last-6)
    s["E3"] = "学分维度"
    s.merge_cells("E4:E5")
    s["E4"] = "总分"
    s["E4"].fill = _fill(COLORS[0])
    s["E4"].font = Font(name="微软雅黑", size=12, bold=True, color="FFB00000")
    cross_year = months[0].year != months[-1].year
    for i, (label, color) in enumerate(zip(BANDS, COLORS)):
        left = 6 + width * i
        s.cell(4, left, label)
        for col, month in enumerate(months, left):
            s.cell(5, col, f"{month.year}年{month.month}月" if cross_year else f"{month.month}月")
            for n in (4, 5):
                cell = s.cell(n, col)
                cell.fill = _fill(color)
                cell.font = Font(name="微软雅黑", bold=True, size=11,
                                 color="FFFFFFFF" if i in (4, 6) else "FF231F20")
        if width > 1:
            s.merge_cells(start_row=4, start_column=left, end_row=4, end_column=left+width-1)
    average_rows = []
    for n, (_, _, values) in enumerate(rows, 6):
        s.row_dimensions[n].height = 54 if values[-4] else 28
        if values[-5] is not None:
            average_rows.append(n)
        for col, value in enumerate([*values[:-4], None, *values[-4:]], 1):
            cell = _literal(s, n, col, value)
            cell.border, cell.alignment = GRID, center
            cell.font = Font(name="微软雅黑", size=11, bold=col == 5 or col >= last-2)
            if col == 5:
                cell.fill = _fill("FFF1E3")
            if col == last-1:
                cell.number_format = PERCENT
    if average_rows:
        first, last_row = average_rows[0], average_rows[-1]
        if first != last_row:
            s.merge_cells(start_row=first, start_column=last-4, end_row=last_row, end_column=last-4)
        cell = s.cell(first, last-4, average)
        cell.number_format = "0.00"
        cell.fill = _fill("FFF9CE")
        cell.font = Font(name="微软雅黑", size=14, bold=True)
    for gid, block in groupby(enumerate(rows, 6), key=lambda entry: entry[1][1]):
        indices = [n for n, _ in block]
        if gid and len(indices) > 1:
            for col in range(last-2, last+1):
                s.merge_cells(start_row=indices[0], start_column=col, end_row=indices[-1], end_column=col)


def _board(title, months, rows, note):
    book = Workbook()
    book.active.title = "全年分值"
    _write_board(book.active, title, months, rows, note)
    _monthly_totals(book, title, months, rows, note)
    stream = BytesIO()
    book.save(stream)
    return stream.getvalue()


def _sheet_name(book, name):
    base = re.sub(r"[\\/*?:\[\]\x00-\x1f]", "_", _safe_text(name)).strip(" '") or "学分公示板"
    existing = {title.casefold() for title in book.sheetnames}
    suffix = ""
    index = 1
    while True:
        title = base[:31-len(suffix)].rstrip("'") + suffix
        if title.casefold() not in existing:
            return title
        index += 1
        suffix = f" ({index})"


def export_boards(actor, occurred_from, occurred_to=None, class_id=None, member_id=None):
    permissions = reading_weekly_export.PERMISSIONS
    user = learning_credits.user_context(actor) or {}
    if not set(permissions) <= set(user.get("permissions", [])):
        raise PermissionError("当前账号没有学分导出权限")
    if class_id and not credit_source_imports._has_scope(actor, class_id, permissions):
        raise PermissionError("导出班级不在授权范围")
    scope = credit_source_imports.effective_scope(actor, permissions)
    start = date.fromisoformat(occurred_from)
    end = date.fromisoformat(occurred_to) if occurred_to else datetime.now(SHANGHAI).date()
    if start > end or (end - start).days > 3660 or (end.year, end.month) == (9999, 12):
        raise ValueError("统计日期需按先后顺序，单次最多导出十年")
    months = list(_months(start, end))
    book = Workbook()
    book.remove(book.active)
    count = 0
    with transaction() as c:
        classes = [item for item in class_catalog(c, scope)
                   if not class_id or class_id in item["related_class_ids"]]
        if not classes:
            raise PermissionError("没有可导出的授权班级")
        # All classes share the published workday calendar.
        targets = {month: monthly_target(c, None, month)["points"] for month in months}
        for selected in classes:
            ids = set(selected["related_class_ids"])
            rows, note = _rows(c, ids, selected, start, end, months, targets=targets, cutoff_only=True)
            if not rows or (member_id is not None and not any(row[0] == member_id for row in rows)):
                continue
            count += len(rows) if member_id is None else 1
            if count > 5000:
                raise ValueError("导出超过5000人次，请选择班级缩小范围")
            name = _safe_text(selected["name"])
            title = f"{name} {end.month}月 · 学分公示板"
            if not class_id and selected.get("parent_name"):
                title += f"（{_safe_text(selected['parent_name'])}）"
            sheet = book.create_sheet(_sheet_name(book, name))
            _write_board(sheet, title, months[-1:], rows, f"统计区间 {start} 至 {end}。{note}",
                         member_id=member_id)
        if not count:
            if member_id is not None:
                raise PermissionError("该学员不在所选区间的授权班级名册中")
            raise ValueError("所选区间内没有在册学员")
        stream = BytesIO()
        book.save(stream)
        write_audit(c, actor_user_id=actor, action="learning.credit.export",
                    resource_type="credit_export", org_unit_id=class_id,
                    after={"layout": "class_boards", "selected_member_id": member_id,
                           "class_count": len(book.sheetnames), "member_count": count,
                           "occurred_from": start.isoformat(), "occurred_to": end.isoformat(),
                           "contact_fields": False})
    return stream.getvalue()


def export(actor, class_id, month, year=None):
    _, cutoff = monthly_core_export.period(month)
    with transaction() as c:
        selected, ids = reading_weekly_export._context(c, actor, class_id, report="班级年度学分")
        year, start, end = _period(c, class_id, cutoff, year)
        if end < start:
            raise ValueError("所选学年尚无可统计日期")
        months = list(_months(start, end))
        if 11 + len(BANDS) * len(months) > 16384:
            raise ValueError("学年月份超过 Excel 列数限制，请核对学习计划")
        rows, note = _rows(c, ids, selected, start, end, months)
        title = f"{_safe_text(selected['name'])} 第{year}学年 · 学分公示板"
        data = _board(title, months, rows, f"统计区间 {start} 至 {end}。{note}")
        write_audit(c, actor_user_id=actor, action="learning.credit.annual_class_export",
                    resource_type="credit_export", org_unit_id=selected["id"],
                    after={"year": year, "start": start, "cutoff": end, "member_count": len(rows)})
    return data, f"班级第{year}学年学分-{end}.xlsx"
