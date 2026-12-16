from datetime import date, timedelta
from io import BytesIO
from unittest.mock import patch

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.api.auth import current_user
from app.db import execute, fetch_one, transaction
from app.main import app
from app.services import annual_class_credits as annual
from app.services import credit_source_imports as sources
from app.services import learning_credits as credits
from test_credit_source_excel import source_fixture
from test_reading_weekly_export import reading_fixture


def test_annual_board_uses_posted_months_and_net_total(reading_fixture):
    f = reading_fixture
    with transaction() as c:
        for i, (kind, points, day) in enumerate([
            ("DAILY_READING", 4, "2026-01-12"), ("DAILY_READING", 23, "2026-02-16"),
            ("LEGACY_STUDY_TOUR", 3, "2026-02-18"), ("COURSE_COMPLETION", 2, "2026-03-01"),
            ("EXCELLENT_SHARE", 5, "2026-04-01"), ("DAILY_READING", -4, "2026-01-12"),
        ]):
            key = f["suffix"] + str(i)
            item = dict(member_id=f["member_id"], credit_category="STANDARD_LEARNING", credit_type=kind,
                        points=points, source_type="TEST", source_id=key, rule_key=kind,
                        rule_version="1", rule_snapshot={}, occurred_at=day, idempotency_key=key,
                        class_org_unit_id=f["class_id"])
            if i == 5:
                item["reversal_of_entry_id"] = original
            entry = credits._insert_entry(c, item, status="REVERSED" if i == 0 else "POSTED",
                                          actor_user_id=f["actor"])
            if i == 0:
                original = entry["id"]
    def board(month):
        data, _ = annual.export(f["actor"], f["class_id"], month)
        return load_workbook(BytesIO(data), data_only=True).active

    sheet = board("2026-03")
    assert sheet.title == "全年分值"
    assert sheet["E4"].value == "总分" and "E4:E5" in sheet.merged_cells
    assert sheet["F4"].value == "读书打卡" and "F4:H4" in sheet.merged_cells
    assert [sheet.cell(5, n).value for n in (6, 7, 8)] == ["1月", "2月", "3月"]
    row = next(r for r in sheet.iter_rows(min_row=6) if r[2].value == f["name"])
    assert [cell.value for cell in row[4:8]] == [28, 0, 23, 0]
    assert row[4].value == sum(c.value or 0 for c in row[5:26])
    assert row[26].value == 1
    cumulative = sheet.parent["逐月累计"]
    monthly = next(r for r in cumulative.iter_rows(min_row=5) if r[2].value == f["name"])
    assert [cell.value for cell in monthly[4:]] == [28, 0, 0, 26, 26, 2, 28]
    assert monthly[-1].value == row[4].value
    assert sheet["AC6"].value == 23 and "AC6:AC7" in sheet.merged_cells
    assert sum(r[4].value for r in board("2026-02").iter_rows(min_row=6)) == 26
    assert fetch_one("SELECT id FROM audit_logs WHERE action='learning.credit.annual_class_export' "
                     "AND org_unit_id=?", (f["class_id"],))


def test_twelfth_meeting_closes_year_and_thirteenth_restarts():
    cycles = [{"learning_cycle_index": i + 1, "actual_class_meeting_at": date(2026, 1, 1) + timedelta(days=30*i),
               "class_meeting_status": "HELD"} for i in range(13)]
    def query(c, sql, params):
        class Result:
            def fetchall(self):
                return cycles if "class_learning_cycles" in sql else [
                    {"id": 1, "started_at": "2026-01-01", "ended_at": None}]
        return Result()
    with patch.object(annual, "execute", query), patch.object(annual.credit_year_allocations, "available", return_value=False):
        boundary = cycles[11]["actual_class_meeting_at"]
        assert annual._period(None, "class", boundary, None) == (1, date(2026, 1, 1), boundary)
        assert annual._period(None, "class", date(2026, 12, 31), 1)[2] == boundary
        assert annual._period(None, "class", date(2026, 12, 31), None) == (
            2, boundary + timedelta(days=1), date(2026, 12, 31))


def test_annual_api_scope_and_blank_month(reading_fixture):
    f = reading_fixture
    path = "/api/v1/learning-credits/excel/annual-class-credits"
    params = {"class_id": f["class_id"], "month": "2026-10"}
    with TestClient(app) as client:
        assert client.get(path, params=params).status_code == 401
        app.dependency_overrides[current_user] = lambda: {
            "id": f["actor"], "permissions": credits.user_context(f["actor"])["permissions"]}
        try:
            response = client.get(path, params=params)
            assert response.status_code == 200
            assert response.headers["Cache-Control"] == "no-store"
            assert load_workbook(BytesIO(response.content)).active["E6"].value is None
            with patch.object(sources, "effective_scope", return_value=set()):
                assert client.get(path, params=params).status_code == 403
            assert client.get(path, params={**params, "year": 2}).status_code == 400
            assert client.get(path, params={**params, "month": "2026-13"}).status_code == 400
        finally:
            app.dependency_overrides.pop(current_user, None)


def test_mid_november_start_includes_december_and_stops_at_year_end():
    months = list(annual._months(date(2026, 11, 12), date(2027, 1, 15)))
    scores = [8, 2, 0, 4, 0, 0] + [0] * 12 + [0, 3, -1]
    row = [1, "小组", "学员", "辅导员", 16, *scores, 1, None, 12, None, None]
    data = annual._board("测试班", months, [(1, "group", row)], "跨年累计")
    book = load_workbook(BytesIO(data), data_only=True)
    sheet = book["逐月累计"]
    assert [sheet.cell(3, col).value for col in [6, 8, 10]] == ["2026年11月", "2026年12月", "2027年1月"]
    assert [cell.value for cell in sheet[5][4:]] == [16, 12, 12, 5, 17, -1, 16]
    assert book.active["E6"].value == sheet["K5"].value
