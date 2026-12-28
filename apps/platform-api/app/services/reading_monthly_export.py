"""Monthly reading workbook, using the weekly report's scoped person-day evidence."""
from datetime import timedelta
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from app.db import transaction
from app.services import monthly_core_export, reading_weekly_export as weekly
from app.services.audit import write_audit
from app.services.credit_source_exports import _literal, _safe_text


def _period(month):
    start, end = monthly_core_export.period(month)
    if start < weekly.sources.START or end < start:
        raise ValueError("请选择自2026年10月起、已有完整统计日的月份")
    return start, end


def roster(actor, class_id, month):
    start, end = _period(month)
    with transaction() as c:
        _, ids = weekly._context(c, actor, class_id)
        members = weekly._roster(c, ids, start, end)
    return {"occurred_from": str(start), "occurred_to": str(end),
            "members": [{key: m[key] for key in ("id", "name", "member_code", "group_name")} for m in members]}


def export_monthly(actor, class_id, month, pauses=()):
    start, end = _period(month)
    with transaction() as c:
        data = weekly.report_data(c, actor, class_id, start, end, pauses)
        content = build_workbook(data)
        write_audit(c, actor_user_id=actor, action="learning.reading_monthly.export",
                    resource_type="reading_monthly_export", org_unit_id=class_id,
                    after={"occurred_from": str(start), "occurred_to": str(end),
                           "member_count": sum(len(g["members"]) for g in data["groups"]),
                           "source_count": len(data["sources"]), "temporary_pauses": list(pauses),
                           "contact_fields": False, "ledger_write": False})
    return content


def _weeks(data):
    start, end, days = data["start"], data["end"], data["days"]
    cursor = start
    for number in "一二三四五六":
        last = min(end, cursor + timedelta(days=6-cursor.weekday()))
        indexes = [i for i, day in enumerate(days) if cursor <= day <= last]
        left, right = (days[indexes[0]], days[indexes[-1]]) if indexes else (cursor, last)
        label = f"第{number}周（{left.day}–{right.day}）"
        yield label, indexes
        if last == end:
            break
        cursor = last + timedelta(days=1)


def _counts(members, indexes):
    values = [m["values"][i] for m in members for i in indexes]
    actual, missed = values.count("√"), values.count("×")
    pending = values.count("待同步") + values.count("待核对")
    required = actual + missed + pending
    rate = "待核对" if pending else actual / required if required else "—"
    return required, missed, actual, rate


GOLD = "FFC000"
CREAM = "FFF2CC"
PEACH = "FCE4D6"
GREEN = "DBEFDB"
RED = "C00000"
TAIL = ("应打卡天数", "未打卡天数", "实际打卡天数", "本月打卡率")
LINE = Side(style="thin", color="695C47")
GRID = Border(top=LINE, bottom=LINE, left=LINE, right=LINE)
CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)


def _cell(sheet, row, col, value, bg="FFFFFF", *, height=1, width=1, percent=False, bold=False, size=11):
    if height > 1 or width > 1:
        sheet.merge_cells(start_row=row, start_column=col, end_row=row+height-1, end_column=col+width-1)
    cell = _literal(sheet, row, col, value)
    cell.font = Font(name="微软雅黑", size=size, bold=bold, color="FFFFFF" if bg == RED else "242424")
    cell.fill = PatternFill("solid", fgColor=bg)
    cell.alignment, cell.border = CENTER, GRID
    if percent:
        cell.number_format = "0%"
    return cell


def _header(sheet, widths, title):
    sheet.sheet_view.showGridLines = False
    for col, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(col)].width = width
    sheet.row_dimensions[1].height = 36
    _cell(sheet, 1, 1, title, GOLD, width=len(widths), size=16, bold=True)
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0


def _detail(sheet, data, title, weeks, groups):
    days = data["days"]
    widths = [22, 16]
    columns = []
    for label, indexes in weeks:
        widths.extend([12] * len(indexes))
        columns.append((len(widths) + 1, indexes))
        widths.extend([13, 13])
    tail = len(widths) + 1
    widths.extend([15, 15, 16, 15])
    _header(sheet, widths, title + " · 读书打卡明细")
    sheet.freeze_panes = "C4"
    sheet.print_title_rows = "1:3"
    sheet.row_dimensions[2].height = 26
    sheet.row_dimensions[3].height = 24
    for i, text in enumerate(("小组", "姓名"), 1):
        _cell(sheet, 2, i, text, CREAM, height=2, bold=True)
    day_cols = {}
    for (label, indexes), (personal, _) in zip(weeks, columns):
        for col, i in enumerate(indexes, personal-len(indexes)):
            day = days[i]
            day_cols[i] = col
            _cell(sheet, 2, col, f"{day.month}月{day.day}日", CREAM, bold=True)
            _cell(sheet, 3, col, "周" + "一二三四五六日"[day.weekday()], CREAM)
        _cell(sheet, 2, personal, label, GOLD, width=2, bold=True)
        _cell(sheet, 3, personal, "个人", GREEN)
        _cell(sheet, 3, personal+1, "小组", GREEN)
    for col, (name, color) in enumerate(zip(TAIL, ("FFFFFF", RED, "92D050", "00B0F0")), tail):
        _cell(sheet, 2, col, name, color, height=2, bold=True)
    row = 4
    for group in groups:
        members = group["members"]
        first = row
        _cell(sheet, first, 1, _safe_text(group["name"]), PEACH, height=len(members))
        for m in members:
            sheet.row_dimensions[row].height = 28
            _cell(sheet, row, 2, _safe_text(m["name"]))
            for i, col in day_cols.items():
                mark = m["values"][i]
                _cell(sheet, row, col, mark, "FFFF00" if mark == "×" else "FFFFFF" if mark == "√" else "F0F2F5")
            for col, indexes in columns:
                _cell(sheet, row, col, _counts([m], indexes)[3], percent=True)
            for col, value in enumerate(_counts([m], range(len(days))), tail):
                _cell(sheet, row, col, value, percent=col == tail+3)
            row += 1
        for j, (col, _) in enumerate(columns):
            _cell(sheet, first, col+1, group["rates"][j], GREEN, height=len(members), percent=True)
    sheet.row_dimensions[row].height = 28
    _cell(sheet, row, 1, "全班汇总", RED, width=2, bold=True)
    members = [m for group in groups for m in group["members"]]
    for i, col in day_cols.items():
        _cell(sheet, row, col, _counts(members, [i])[2], CREAM)
    for col, indexes in columns:
        _, _, actual, rate = _counts(members, indexes)
        _cell(sheet, row, col, actual, GREEN, bold=True)
        _cell(sheet, row, col+1, rate, GREEN, percent=True, bold=True)
    for col, value in enumerate(_counts(members, range(len(days))), tail):
        _cell(sheet, row, col, value, RED if col == tail+3 else GOLD, percent=col == tail+3, bold=True)
    sheet.row_dimensions[row+1].height = 36
    _cell(sheet, row+1, 1, "按工作日统计，含调休。周汇总依次为完成人天、打卡率。无来源的周标待同步，未核对的人天不计作缺卡。", CREAM, width=len(widths))


def _summary(sheet, data, title, weeks, groups):
    sheet.freeze_panes = "C3"
    widths = [24, 18] + [20] * len(weeks) + [17]
    _header(sheet, widths, title + " · 学习小组完成率")
    sheet.row_dimensions[2].height = 32
    labels = ["组别", "统计项目", *(week[0] for week in weeks), "小组月度"]
    for col, label in enumerate(labels, 1):
        _cell(sheet, 2, col, label, GOLD, bold=True)
    row = 3
    for group in groups:
        _cell(sheet, row, 1, _safe_text(group["name"]), PEACH, height=2, bold=True)
        sheet.row_dimensions[row].height = sheet.row_dimensions[row+1].height = 25
        _cell(sheet, row, 2, "读书打卡率", CREAM)
        _cell(sheet, row+1, 2, "学习分享率")
        for col, rate in enumerate(group["rates"], 3):
            _cell(sheet, row, col, rate, CREAM, percent=True, bold=col == len(labels))
            _cell(sheet, row+1, col, "待补充")
        row += 2
    notes = [
        f"统计区间 {data['start']} 至 {data['end']}。周、月打卡率均按实际打卡人天合计 ÷ 应打卡人天合计计算。",
        "停学、临时暂停、免学组和不在本班的日期不计入应打卡人天。无应打卡人天显示“—”。",
        "学习分享率待补充轮值分享及应分享记录，优秀分享不代替轮值分享。",
    ]
    if data["pending"]:
        notes.append("存在未同步的周，请同步或上传读书来源后重新导出。受影响的完成率显示“待核对”。")
    if data["ignored"]:
        notes.append(f"来源中有 {data['ignored']} 条未匹配记录，请核对来源名单。")
    for text in notes:
        sheet.row_dimensions[row].height = 33
        _cell(sheet, row, 1, text, "F6F7F9", width=len(labels), size=10)
        row += 1


def build_workbook(data):
    weeks = list(_weeks(data))
    groups = list(data["groups"])
    members = [m for group in groups for m in group["members"]]
    combined = {"name": data["class_name"] + "（全班）", "members": members}
    summaries = [{**g, "rates": [_counts(g["members"], indexes)[3] for _, indexes in weeks]
                  + [_counts(g["members"], range(len(data["days"])))[3]]} for g in [*groups, combined]]
    title = f"{_safe_text(data['class_name'])} {data['start']:%Y年%m月}（截至{data['end'].day}日）"
    book = Workbook()
    book.active.title = "每月读书打卡统计"
    _detail(book.active, data, title, weeks, summaries[:-1])
    _summary(book.create_sheet("学习小组完成率"), data, title, weeks, summaries)
    stream = BytesIO()
    book.save(stream)
    return stream.getvalue()
