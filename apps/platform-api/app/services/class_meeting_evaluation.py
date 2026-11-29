"""Scoped class meeting evaluation workbook from posted monthly credit."""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from io import BytesIO
from itertools import groupby

from openpyxl import Workbook
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from app.db import connect, execute
from app.services import monthly_core_export, reading_weekly_export
from app.services.audit import write_audit
from app.services.credit_monthly_targets import monthly_target
from app.services.credit_source_exports import _literal, _safe_text
from app.services.learning_requirement_policy import exemption_reason

CATEGORIES = ("DAILY_READING", "GROUP_MEETING_ATTENDANCE", "CLASS_MEETING_SCORE", "EXCELLENT_SHARE")
LABELS = ("读书打卡", "小组学习会", "班级学习会（含空巴）", "优秀检视")
WEIGHTS = (Decimal("0.45"), Decimal("0.45"), Decimal("0.10"))
PERCENT = "0.0%"
# Theme tints and RGB fills from the supplied class evaluation workbook.
GROUP_COLORS = ("B4C6E7", "F4B183", "E2EFDA", "FE9B1C", "B18791")
CREDIT_COLORS = ("FFBA84", "00A3F5", "F2C7FF", "00B050", "FF0000")
THIN = Side(style="thin", color="FF000000")
DOUBLE = Side(style="double", color="FF000000")
GRID = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)


def _fill(color):
    return PatternFill("solid", fgColor="FF" + color)


def _credits(connection, ids, members, start, cutoff):
    markers = ",".join("?" for _ in ids)
    rows = execute(connection,
        "SELECT member_id, occurred_at, credit_type, SUM(points) AS net_points "
        "FROM learning_credit_entries "
        f"WHERE class_org_unit_id IN ({markers}) "
        "AND occurred_at>=? AND occurred_at<? AND occurred_precision='EXACT_DATE' "
        "AND status IN ('POSTED','REVERSED') "
        "AND credit_type IN (?,?,?,?) "
        "GROUP BY member_id, occurred_at, credit_type",
        (*sorted(ids), start.isoformat(), (cutoff + timedelta(days=1)).isoformat(), *CATEGORIES)
    ).fetchall()
    days = {member["id"]: {day.isoformat() for day in member["included_days"]} for member in members}
    points = defaultdict(lambda: defaultdict(Decimal))
    for row in rows:
        if str(row["occurred_at"])[:10] in days.get(row["member_id"], ()):
            points[row["member_id"]][row["credit_type"]] += Decimal(str(row["net_points"]))
    return points


def _counselors(connection, group_ids, cutoff):
    if not group_ids:
        return {}
    rows = execute(connection,
        "SELECT DISTINCT COALESCE(vsu.service_target_org_unit_id, a.org_unit_id) AS group_id, m.name "
        "FROM volunteer_appointments a JOIN members m ON m.id=a.member_id "
        "LEFT JOIN volunteer_service_units vsu ON vsu.id=a.volunteer_service_unit_id "
        "WHERE a.appointment_key='volunteer_group_counselor' AND a.status='ACTIVE' AND m.status='ACTIVE' "
        "AND (a.starts_at IS NULL OR a.starts_at<=?) AND (a.ends_at IS NULL OR a.ends_at>=?) "
        "AND COALESCE(vsu.service_target_org_unit_id, a.org_unit_id) IN ("
        + ",".join("?" for _ in group_ids) + ") ORDER BY m.name",
        (cutoff.isoformat()+"T23:59:59", cutoff.isoformat(), *sorted(group_ids))
    ).fetchall()
    names = defaultdict(list)
    for row in rows:
        names[row["group_id"]].append(_safe_text(row["name"]))
    return {gid: "、".join(values) for gid, values in names.items()}


def _summary(book, title, groups, cutoff, target_note):
    sheet = book.active
    sheet.title = "小组评比"
    sheet.sheet_view.showGridLines = False
    _literal(sheet, 1, 1, title)
    sheet.append(["序号", "评选指标", "权重"])
    for row, name, weight in zip((3, 4, 5),
            ("当月基础学分完成率", "教学目标达成率", "班会作业提交率（截至班会一周前）"), WEIGHTS):
        sheet.append([row - 2, name, weight])
        sheet.cell(row, 3).number_format = PERCENT
    sheet.append([None, "综合得分"])
    sheet.append([None, "参考排名"])
    notes = (
        f"统计截至 {cutoff:%Y-%m-%d}。{target_note}",
        "教学目标达成率与作业提交率填写 0%–100%。教学目标与作业提交按班级核实结果填写，作业以班会日前一周为截止。",
        "三项齐全后计算该组综合分。所有参评组数据齐全后显示参考前三名。同分按表内小组顺序排列，由班级确认正式结果。",
    )
    for row, note in enumerate(notes, 9):
        sheet.cell(row, 1, note)
        sheet.merge_cells(start_row=row, start_column=1, end_row=row, end_column=len(groups)+5)
        sheet.row_dimensions[row].height = 29
        sheet.cell(row, 1).alignment = Alignment(wrap_text=True, vertical="center")
    last = get_column_letter(len(groups) + 3)
    score_range = f"$D$6:${last}$6"
    rate_input = DataValidation(type="decimal", operator="between", formula1=0, formula2=1, allow_blank=True,
                               showErrorMessage=True, errorTitle="比例超出范围", error="请输入 0% 到 100%")
    sheet.add_data_validation(rate_input)
    for col, (group, rate) in enumerate(groups, 4):
        letter = get_column_letter(col)
        _literal(sheet, 2, col, _safe_text(group))
        sheet.cell(3, col, rate)
        rate_input.add(f"{letter}4:{letter}5")
        sheet.cell(6, col, f'=IF(AND(COUNT({letter}3:{letter}5)=3,MIN({letter}4:{letter}5)>=0,MAX({letter}4:{letter}5)<=1),ROUND(SUMPRODUCT({letter}3:{letter}5,$C$3:$C$5),6),"")')
        sheet.cell(7, col, f'=IF(COUNT({score_range})={len(groups)},RANK({letter}6,{score_range},0)+COUNTIF($D$6:{letter}6,{letter}6)-1,"")')
        for row in range(3, 7):
            sheet.cell(row, col).number_format = PERCENT
        sheet.column_dimensions[letter].width = 18
    if not groups:
        sheet.cell(3, 4, "暂无参评小组")
    sheet.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(groups)+5)
    rank_col = len(groups) + 4
    sheet.cell(2, rank_col, "排名")
    sheet.cell(2, rank_col + 1, "组名")
    for rank in range(1, min(len(groups), 3) + 1):
        row = rank + 2
        sheet.cell(row, rank_col, f'=IF(COUNT({score_range})={len(groups)},"第{rank}名","")')
        sheet.cell(row, rank_col + 1,
                   f'=IF(COUNT({score_range})={len(groups)},INDEX($D$2:${last}$2,1,MATCH({rank},$D$7:${last}$7,0)),"")')
    sheet.column_dimensions[get_column_letter(rank_col)].width = 12
    sheet.column_dimensions[get_column_letter(rank_col + 1)].width = 24
    header = Font(name="宋体", size=11, bold=True)
    for row in range(2, 8):
        sheet.row_dimensions[row].height = 35
        for col in range(1, rank_col + 2):
            cell = sheet.cell(row, col)
            cell.font = header
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.border = GRID
            if row == 4:
                cell.fill = _fill("DEEBF7")
            elif row == 6:
                cell.fill = _fill("016A7D")
    for col in (2, 3):
        sheet.cell(2, col).fill = _fill("72EBEC")
    for offset in range(len(groups)):
        sheet.cell(2, offset + 4).fill = _fill(GROUP_COLORS[offset % len(GROUP_COLORS)])
    for col in (rank_col, rank_col + 1):
        sheet.cell(2, col).fill = _fill("FFFF00")
        sheet.cell(3, col).fill = _fill("FF0000")
        sheet.cell(3, col).font = Font(name="宋体", bold=True, color="FFFFFFFF")
    if groups:
        sheet.conditional_formatting.add(f"D6:{last}6",
            FormulaRule(formula=["D7=1"], fill=_fill("FF0000"), font=Font(color="FFFFFFFF", bold=True)))
    sheet["A1"].fill = _fill("548235")
    sheet["A1"].font = Font(name="宋体", size=16, bold=True)
    sheet["A1"].alignment = Alignment(horizontal="center", vertical="center")
    sheet.column_dimensions["A"].width = 8
    sheet.column_dimensions["B"].width = 34
    sheet.column_dimensions["C"].width = 10
    sheet.row_dimensions[1].height = 35
    sheet.freeze_panes = "D3"


def _detail_sheet(book, title, rows, group_ids, cutoff, note):
    sheet = book.create_sheet("班级学分表")
    sheet.sheet_view.showGridLines = False
    sheet.merge_cells("A1:X1")
    _literal(sheet, 1, 1, title)
    sheet["A1"].font = Font(name="微软雅黑", size=22, bold=True)
    sheet["A1"].alignment = Alignment(horizontal="center", vertical="center")
    sheet.row_dimensions[1].height = 31
    sheet.merge_cells("B2:X2")
    sheet["B2"] = f"统计截至 {cutoff:%Y-%m-%d}。{note} 小组学分率按参评学员的学分合计除以满分合计。"
    sheet["B2"].font = Font(name="微软雅黑", size=9, color="FFFF0000", bold=True)
    sheet["B2"].alignment = Alignment(vertical="center", wrap_text=True)
    sheet.row_dimensions[2].height = 30

    side_labels = {
        1: "序号", 2: "小组", 3: "学员姓名", 4: "学习辅导员", 20: "个人学分排名", 21: "备注",
        22: "小组基础学分", 23: "小组基础学分率", 24: "小组学分率排名",
    }
    for col, label in side_labels.items():
        sheet.cell(3, col, label)
    sheet["E3"] = "学分维度"
    bands = (*LABELS, "当月基础学分完成率")
    widths = [7, 16, 15, 16, *([14, 14, 12] * 5), 14, 26, 14, 14, 14]
    for col, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(col)].width = width
    for band, (label, color) in enumerate(zip(bands, CREDIT_COLORS)):
        start = 5 + band * 3
        sheet.cell(4, start, label)
        captions = ("学分总值", "满分总值", "总学分率") if band == 4 else ("实得学分", "满分标准", "学分率")
        for col, caption in enumerate(captions, start):
            sheet.cell(5, col, caption)
            for row in (4, 5):
                cell = sheet.cell(row, col)
                cell.fill = _fill(color)
                cell.font = Font(name="微软雅黑", size=12, bold=True,
                                 color="FFFFFFFF" if band == 4 or col == start + 2 else "FFFF0000")

    band_starts = {5, 8, 11, 14, 17, 20}
    band_ends = {7, 10, 13, 16, 19, 24}
    for row in range(3, 6):
        sheet.row_dimensions[row].height = 26 if row == 5 else 20
        for col in range(1, 25):
            cell = sheet.cell(row, col)
            if cell.fill.patternType is None:
                cell.font = Font(name="微软雅黑", size=12, bold=True)
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.border = Border(left=DOUBLE if col in band_starts and row == 5 else THIN,
                                 right=DOUBLE if col in band_ends and row == 5 else THIN,
                                 top=DOUBLE if row == 5 and 5 <= col <= 19 else THIN, bottom=THIN)
    for col in side_labels:
        sheet.merge_cells(start_row=3, start_column=col, end_row=5, end_column=col)
    sheet.merge_cells("E3:S3")
    for start in range(5, 20, 3):
        sheet.merge_cells(start_row=4, start_column=start, end_row=4, end_column=start+2)

    percent_columns = {7, 10, 13, 16, 19, 23}
    for row_no, values in enumerate(rows, 6):
        sheet.row_dimensions[row_no].height = 19
        for col, value in enumerate(values, 1):
            cell = _literal(sheet, row_no, col, value)
            cell.font = Font(name="微软雅黑", size=11, bold=17 <= col <= 19 or col >= 22)
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=col == 21)
            cell.border = Border(left=DOUBLE if col in band_starts else THIN,
                                 right=DOUBLE if col in band_ends else THIN, top=THIN,
                                 bottom=DOUBLE if row_no == len(rows)+5 else THIN)
            if col in percent_columns:
                cell.number_format = PERCENT
    for group_id, block in groupby(enumerate(group_ids, 6), key=lambda item: item[1]):
        row_numbers = [row for row, _ in block]
        if not group_id or len(row_numbers) == 1:
            continue
        first_row, last_row = row_numbers[0], row_numbers[-1]
        for col in (22, 23, 24):
            sheet.cell(first_row, col).value = next(
                (sheet.cell(row, col).value for row in row_numbers if sheet.cell(row, col).value is not None), None)
            sheet.merge_cells(start_row=first_row, start_column=col, end_row=last_row, end_column=col)
    sheet.freeze_panes = "E6"

def export(actor, class_id, month):
    first, cutoff = monthly_core_export.period(month)
    if cutoff < first:
        raise ValueError("本月尚无完整统计日，请选择上月或明日再导出")
    connection = connect()
    try:
        selected, ids = reading_weekly_export._context(connection, actor, class_id, report="班会评选")
        members = reading_weekly_export._roster(connection, ids, first, cutoff)
        points = _credits(connection, ids, members, first, cutoff)
        target = monthly_target(connection, class_id, first)
        full = target["points"]
        maximums = (full - 27 if full is not None else None, 4, 18, 5)
        class_name = selected["name"]

        counselors = _counselors(connection, {m["group_id"] for m in members if m["group_id"]}, cutoff)
        groups = {}
        details = []
        totals = {}
        for index, member in enumerate(members, 1):
            mid, gid, group = member["id"], member["group_id"], member["group_name"]
            note = ("停学" if member["status"] == "SUSPENDED" else
                    exemption_reason(group, class_name, metric="reading"))
            person = points.get(mid, {})
            scores = [person.get(category, Decimal(0)) if points else None for category in CATEGORIES]
            total = sum(scores) if points else None
            rate = total / full if total is not None and full and not note else None
            if total is not None and not note:
                totals[mid] = total
            breakdown = []
            for score, maximum in zip(scores, maximums):
                breakdown.extend([score, maximum if not note else None,
                                  score / maximum if score is not None and maximum and not note else None])
            details.append((mid, gid, [index, _safe_text(group), _safe_text(member["name"]), counselors.get(gid),
                        *breakdown, total, full if not note else None, rate, None, note or None, None, None, None]))
            if gid and not note:
                group_summary = groups.setdefault(gid, {"name": group, "points": Decimal(0), "size": 0})
                group_summary["points"] += total if total is not None else Decimal(0)
                group_summary["size"] += 1

        rates = {gid: group["points"]/(full*group["size"]) if points and full else None for gid, group in groups.items()}
        ordered_scores = sorted(totals.values(), reverse=True)
        ordered_rates = sorted((rate for rate in rates.values() if rate is not None), reverse=True)
        group_rows = [(group["name"], rates[gid]) for gid, group in groups.items()]
        seen = set()
        output_rows = []
        for mid, gid, row in details:
            row[19] = ordered_scores.index(totals[mid]) + 1 if mid in totals else None
            if gid in groups and gid not in seen and not row[20]:
                seen.add(gid)
                rate = rates[gid]
                row[21:] = [groups[gid]["points"] if points else None, rate,
                            ordered_rates.index(rate) + 1 if rate is not None else None]
            output_rows.append(row)

        book = Workbook()
        title = f"{class_name} {month} 班会评选"
        target_note = target["reason"] + "。学分按当月已入账净值计算。"
        if not points:
            target_note += "本期暂无可用的基础学分账本记录。"
        _summary(book, title, group_rows, cutoff, target_note)
        _detail_sheet(book, title + " · 学分公示板", output_rows, [gid for _, gid, _ in details], cutoff, target_note)
        stream = BytesIO()
        book.save(stream)
        write_audit(connection, actor_user_id=actor, action="learning.credit.class_evaluation_export",
                    resource_type="credit_export", org_unit_id=selected["id"],
                    after={"month": month, "cutoff": cutoff.isoformat(), "member_count": len(members),
                           "group_count": len(groups), "contact_fields": False})
        connection.commit()
        return stream.getvalue(), title + ".xlsx"
    finally:
        connection.close()

