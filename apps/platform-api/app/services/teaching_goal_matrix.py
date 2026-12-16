"""Class goal record sheets. Display order and target months follow the class template."""
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from app.services.teaching_goal_catalog import GOALS

FIRST_YEAR = (
    ("life-purpose", 1), ("right-judgment", 1), ("happiness-action", 1),
    ("all-staff-reading", 4), ("meeting-learning", 4), ("company-accounts", 5),
    ("accounts-analysis", 5), ("accounting-principles", 6), ("mission-vision-values", 8),
    ("culture-display", 8), ("management-reading", 8), ("philosophy-meeting", 8),
    ("mission-presentation", 10), ("annual-plan", 10), ("annual-reflection", 11),
)
EDGE = Side(style="thin", color="000000")
GRID = Border(left=EDGE, right=EDGE, top=EDGE, bottom=EDGE)
CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)


def add_goal_matrices(book, report):
    current = max(1, (report["cycle"] + 11) // 12)
    for year in range(1, current + 1):
        targets = FIRST_YEAR if year == 1 else [
            (code, stage - 12 * (year - 1))
            for code, stage, _ in GOALS if (stage - 1) // 12 + 1 == year
        ]
        if targets:
            sheet = book.create_sheet("教学目标达成记录表" if year == current else f"第{year}年达成记录表", 0)
            _matrix(sheet, year, targets, report)


def _matrix(sheet, year, targets, report):
    def cell(row, col, value, color="FFFFFF", size=11, *, bottom=None, right=None):
        if bottom or right:
            sheet.merge_cells(start_row=row, start_column=col, end_row=bottom or row, end_column=right or col)
        item = sheet.cell(row, col, value)
        item.fill = PatternFill("solid", fgColor=color)
        item.font = Font(name="微软雅黑", size=size, bold=color != "339966",
                         color="FFFFFF" if color == "FF0000" else "000000")
        item.alignment = CENTER
        item.border = GRID
        return item

    names = {code: question for code, _, question in GOALS}
    opened = {item["code"]: index for index, item in enumerate(report["items"])}
    last = len(targets) + 4
    yellow, red, gold = "FFFF00", "FF0000", "FFC000"
    sheet.freeze_panes = "D5"
    sheet.sheet_view.showGridLines = False
    sheet.print_title_rows = "1:4"
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    for row, height in enumerate((46, 32, 132, 46), 1):
        sheet.row_dimensions[row].height = height
    for col in range(1, last + 1):
        sheet.column_dimensions[get_column_letter(col)].width = {1: 10, 2: 19, 3: 21, last: 16}.get(col, 16)
    cell(1, 1, report["class_name"] + "教学目标达成记录表（已完成的项目方格底色改为绿色，并填“1”，未完成不填写）",
         size=18, right=last - 1)
    for col, title in enumerate(("序号", "小组", "姓名"), 1):
        cell(2, col, title, yellow, 13, bottom=3)
    label = "一二三"[year - 1] if year <= 3 else str(year)
    cell(2, 4, f"第{label}年教学目标", yellow, 15, right=last - 1)
    cell(3, last, f"{len(targets)}项教学目标", "FCE6D6")
    month = report["month"]
    cell(4, 1, month[:4] + "年" + month[5:] + "月", red)
    cell(4, 2, f"第{min(12, max(0, report['cycle'] - (year - 1) * 12))}个月", red)
    cell(4, 3, "践行落地月份", red, 13)
    cell(4, last, "完成项数", red)
    people = sorted(report["people"], key=lambda entry: (entry[0][1], entry[0][3], entry[0][2]))
    count = len(people)
    totals = [0] * len(targets)
    for col, (code, stage) in enumerate(targets, 4):
        cell(3, col, names[code], yellow)
        cell(4, col, stage, red, 16)
    for number, (person, answers) in enumerate(people, 1):
        row = number + 4
        sheet.row_dimensions[row].height = 24
        for col, value in enumerate((number, person[1], person[3]), 1):
            cell(row, col, value)
        completed = 0
        for index, (code, _) in enumerate(targets):
            done = code in opened and answers[opened[code]] is True
            cell(row, index + 4, 1 if done else None, "339966" if done else "FFFFFF")
            totals[index] += int(done)
            completed += int(done)
        cell(row, last, completed, "FCE6D6")
    for offset, title in enumerate((f"在册人数  {count}", "落地企业数", "未落地企业数量", "班级落地率"), 1):
        row = count + 4 + offset
        sheet.row_dimensions[row].height = 24
        cell(row, 1, count + offset)
        cell(row, 2, title, gold, right=3)
        for col, (code, _) in enumerate(targets, 4):
            total = totals[col - 4]
            values = ("—", total, count - total, total / count if count else None)
            result = cell(row, col, values[offset - 1] if code in opened else "—", gold)
            if offset == 4:
                result.number_format = "0.0%"
