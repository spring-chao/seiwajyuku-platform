from datetime import date, timedelta
from io import BytesIO
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.api.auth import current_user
from app.db import fetch_one
from app.main import app
from app.services import class_meeting_evaluation as evaluation
from app.services import credit_source_imports as sources
from app.services import learning_credits as credits
from test_credit_source_excel import source_fixture
from test_learning_activity_credits import _calendar
from test_reading_weekly_export import reading_fixture, save


def test_evaluation_posts_no_credit_and_uses_monthly_group_denominator(reading_fixture):
    f = reading_fixture
    days = [date(2026, 10, 1) + timedelta(days=offset) for offset in range(31)]
    _calendar(f, year=2026, day_types={day.isoformat(): "NORMAL_WORKDAY" if day.weekday() < 5 else "WEEKEND"
                                     for day in days}, label="evaluation-" + f["suffix"])
    import_id = save(f, [("2026-10-05", "是")])
    settlement = sources.create_batches(import_id, f["actor"])
    sources.process(import_id, f["actor"], "confirm", settlement["settlement_fingerprint"])
    before = fetch_one("SELECT COUNT(*) AS n FROM learning_credit_entries")["n"]

    data, name = evaluation.export(f["actor"], f["class_id"], "2026-10")
    assert name.endswith("2026-10 班会评选.xlsx")
    book = load_workbook(BytesIO(data))
    assert book.sheetnames == ["小组评比", "班级学分表"]
    ws = book.active
    assert [ws[f"C{r}"].value for r in (3,4,5)] == [0.45, 0.45, 0.10]
    assert ws["D3"].value == pytest.approx(1 / (2 * (22 + 27)))
    assert ws["D4"].value is None and ws["D5"].value is None
    assert "SUMPRODUCT(D3:D5,$C$3:$C$5)" in ws["D6"].value
    assert "MATCH(1,$D$7:$D$7,0)" in ws["F3"].value
    detail = book["班级学分表"]
    assert sum(detail.cell(row, 5).value for row in range(6,8)) == 1
    assert detail["E4"].fill.fgColor.rgb == "FFFFBA84"
    assert detail["H4"].fill.fgColor.rgb == "FF00A3F5"
    assert detail["K5"].fill.fgColor.rgb == "FFF2C7FF"
    assert detail["N5"].fill.fgColor.rgb == "FF00B050"
    assert detail["Q5"].fill.fgColor.rgb == "FFFF0000"
    assert detail["E6"].border.left.style == "double"
    assert detail["F6"].border.left.style == "thin"
    assert "E3:S3" in detail.merged_cells
    assert fetch_one("SELECT COUNT(*) AS n FROM learning_credit_entries")["n"] == before
    assert fetch_one("SELECT 1 AS ok FROM audit_logs WHERE action='learning.credit.class_evaluation_export' AND org_unit_id=?",
                     (f["class_id"],))["ok"] == 1


def test_evaluation_summary_has_three_slots_and_protects_literal_group_text():
    from openpyxl import Workbook

    book = Workbook()
    evaluation._summary(book, "合成班", [("一组", 0.8), ("二组", 1), ("三组", 0.3), ("=1+1", 0.7)],
                        date(2026, 10, 31), "合成数据")
    ws = book.active
    assert ws["G2"].data_type == "s"
    assert ws["H2"].value == "排名" and ws["I2"].value == "组名"
    assert ws["A1"].fill.fgColor.rgb == "FF548235"
    assert ws["B2"].fill.fgColor.rgb == "FF72EBEC"
    assert ws["D2"].fill.fgColor.rgb == "FFB4C6E7"
    assert ws["D4"].fill.fgColor.rgb == "FFDEEBF7"
    assert ws["I2"].fill.fgColor.rgb == "FFFFFF00"
    assert ws["H3"].fill.fgColor.rgb == "FFFF0000"
    assert ws["I3"].border.right.style == "thin"
    assert ws["D6"].fill.fgColor.rgb == "FF016A7D"
    for rank in range(1, 4):
        row = rank + 2
        assert f"第{rank}名" in ws[f"H{row}"].value
        assert f"MATCH({rank},$D$7:$G$7,0)" in ws[f"I{row}"].value
    assert ws["H6"].value is None
    assert "COUNT($D$6:$G$6)=4" in ws["I3"].value


def test_evaluation_api_requires_scope_and_blank_for_no_credit(reading_fixture):
    f = reading_fixture
    client = TestClient(app)
    path = "/api/v1/learning-credits/excel/class-meeting-evaluation"
    params = {"class_id": f["class_id"], "month": "2026-10"}
    assert client.get(path, params=params).status_code == 401
    app.dependency_overrides[current_user] = lambda: {
        "id": f["actor"], "permissions": credits.user_context(f["actor"])["permissions"]}
    try:
        response = client.get(path, params=params)
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        book = load_workbook(BytesIO(response.content))
        assert book.active["D3"].value is None
        assert book["班级学分表"]["E6"].value is None
        with patch.object(sources, "effective_scope", return_value=set()):
            assert client.get(path, params=params).status_code == 403
        assert client.get(path, params={**params, "month": "2026-13"}).status_code == 400
    finally:
        app.dependency_overrides.pop(current_user, None)

