import pytest
from fastapi.testclient import TestClient

from app.api import wechat
from app.main import app
from app.db import execute, fetch_one, transaction
from app.services import teaching_goals
from test_v12_mvp import _seed_group_leader_fixture


def _set_stage(fixture, stage):
    with transaction() as connection:
        execute(
            connection,
            "UPDATE class_learning_cycles SET learning_cycle_index=? WHERE id=?",
            (stage, fixture["learning_cycle_id"]),
        )


def test_backfill_queue_and_monthly_deferral(monkeypatch):
    fixture = _seed_group_leader_fixture()
    member_id = fixture["member_id"]
    current = teaching_goals._reminder_month()
    first = teaching_goals.get_member_goals(member_id)
    assert [item["code"] for item in first if item["prompt"]] == ["life-purpose", "happiness-action"]
    binding_id = first[0]["binding_id"]
    with pytest.raises(PermissionError):
        teaching_goals.save_member_goal(member_id, binding_id, "company-accounts", "yes")
    with pytest.raises(PermissionError):
        teaching_goals.save_member_goal(fixture["foreign_member_id"], binding_id, "life-purpose", "yes")

    _set_stage(fixture, 4)
    teaching_goals.save_member_goal(member_id, binding_id, "life-purpose", "later")
    teaching_goals.save_member_goal(member_id, binding_id, "happiness-action", "no")
    teaching_goals.save_member_goal(member_id, binding_id, "happiness-action", "later")

    def pending():
        return [item["code"] for item in teaching_goals.get_member_goals(member_id) if item["prompt"]]

    assert pending() == ["right-judgment", "management-reading", "meeting-learning"]
    next_month = "2027-01" if current != "2027-01" else "2027-02"
    monkeypatch.setattr(teaching_goals, "_reminder_month", lambda: next_month)
    assert pending() == ["life-purpose", "happiness-action", "right-judgment", "management-reading", "meeting-learning"]
    _set_stage(fixture, 12)
    assert len(teaching_goals.get_member_goals(member_id)) == 15
    _set_stage(fixture, 13)
    assert "life-purpose" in pending()  # An explicitly deferred question survives the year boundary.
    teaching_goals.save_member_goal(member_id, binding_id, "life-purpose", "yes")
    assert pending() and all(code.startswith("y2-") for code in pending())
    _set_stage(fixture, 24)
    assert len(pending()) == 22
    _set_stage(fixture, 25)
    assert len(pending()) == 19 and all(code.startswith("y3-") for code in pending())
    _set_stage(fixture, 36)
    assert len(pending()) == 24
    assert len(teaching_goals.get_member_goals(member_id)) == 61


def test_wechat_response_uses_bound_member(monkeypatch):
    fixture = _seed_group_leader_fixture()
    first = teaching_goals.get_member_goals(fixture["member_id"])[0]
    monkeypatch.setattr(wechat, "_ensure_enabled", lambda: None)
    monkeypatch.setattr(wechat, "resolve_member_session", lambda token: {"member_id": fixture["member_id"]})
    payload = {"binding_id": first["binding_id"], "code": first["code"], "decision": "yes"}
    headers = {"Authorization": "Bearer synthetic-test-session"}
    with TestClient(app) as client:
        assert client.get("/api/v1/wechat/teaching-goals").status_code == 401
        response = client.put("/api/v1/wechat/teaching-goals/response", headers=headers, json=payload)
        assert response.status_code == 200, response.text
        assert client.put("/api/v1/wechat/teaching-goals/response", headers=headers,
                          json={**payload, "member_id": fixture["other_member_id"]}).status_code == 422
        result = client.get("/api/v1/wechat/teaching-goals", headers=headers).json()["data"]
    assert result[0]["achieved"] is True
    assert teaching_goals.get_member_goals(fixture["other_member_id"])[0]["achieved"] is None


def test_report_uses_current_class_roster_and_distinguishes_no_from_missing():
    fixture = _seed_group_leader_fixture()
    class_id = fixture["class_id"]
    member_id = fixture["member_id"]
    binding_id = teaching_goals.get_member_goals(member_id)[0]["binding_id"]

    teaching_goals.save_member_goal(member_id, binding_id, "life-purpose", "yes")
    teaching_goals.save_member_goal(member_id, binding_id, "life-purpose", "yes")
    teaching_goals.save_member_goal(fixture["other_member_id"], binding_id, "life-purpose", "no")
    teaching_goals.save_member_goal(member_id, binding_id, "happiness-action", "later")

    with pytest.raises(PermissionError):
        teaching_goals.get_class_goal_report(-1, class_id)
    admin_id = fetch_one("SELECT id FROM app_users WHERE username='admin'")["id"]
    report = teaching_goals.get_class_goal_report(admin_id, class_id)
    assert report["roster_count"] == 2
    first, second = report["items"]
    assert (first["yes"], first["no"], first["unanswered"]) == (1, 1, 0)
    assert (first["achievement_rate"], first["response_rate"]) == (0.5, 1)
    assert (second["yes"], second["no"], second["unanswered"]) == (0, 0, 2)

    with transaction() as connection:
        execute(connection, "UPDATE member_org_relations SET valid_until=? WHERE member_id=?",
                ("2020-01-01", fixture["other_member_id"]))
    report = teaching_goals.get_class_goal_report(admin_id, class_id)
    assert report["roster_count"] == 1
    assert report["items"][0]["no"] == 0
    assert report["items"][0]["achievement_rate"] == 1


def test_class_import_preview_conflict_and_atomic_apply():
    from io import BytesIO
    from openpyxl import Workbook
    from app.services.teaching_goal_import import import_goals

    fixture = _seed_group_leader_fixture()
    admin = fetch_one("SELECT id FROM app_users WHERE username='admin'")["id"]
    class_id = fixture["class_id"]
    member = fixture["member_id"]
    name = fetch_one("SELECT name FROM members WHERE id=?", (member,))["name"]
    book = Workbook()
    sheet = book.active
    sheet.append(["教学目标达成记录表"])
    sheet.append(["序号", "小组", "姓名", "第一年教学目标"])
    goals = [row for row in teaching_goals.GOALS if row[1] <= 12]
    sheet.append([None, None, None] + [row[2] for row in goals])
    sheet.append([None, None, "践行落地月份"] + [row[1] for row in goals])
    sheet.append([1, None, name, 1, 0])

    def content():
        stream = BytesIO()
        book.save(stream)
        return stream.getvalue()

    data = content()
    with pytest.raises(PermissionError):
        import_goals(-1, class_id, 1, data)
    preview = import_goals(admin, class_id, 1, data)
    assert (preview["members"], preview["writes"], preview["errors"]) == (1, 2, [])
    assert all(item["achieved"] is None for item in teaching_goals.get_member_goals(member))
    sheet.append([2, None, "其他班学长", 1])
    bad = content()
    invalid = import_goals(admin, class_id, 1, bad)
    assert invalid["error_count"] == 1
    with pytest.raises(ValueError):
        import_goals(admin, class_id, 1, bad, invalid["preview_id"])
    assert all(item["achieved"] is None for item in teaching_goals.get_member_goals(member))

    result = import_goals(admin, class_id, 1, data, preview["preview_id"])
    assert result["writes"] == 2
    assert [i["achieved"] for i in teaching_goals.get_member_goals(member)] == [True, False]
    assert import_goals(admin, class_id, 1, data)["unchanged"] == 2
    with pytest.raises(ValueError):
        import_goals(admin, class_id, 1, data, preview["preview_id"])
    binding = teaching_goals.get_member_goals(member)[0]["binding_id"]
    teaching_goals.save_member_goal(member, binding, "life-purpose", "no")
    assert import_goals(admin, class_id, 1, data)["error_count"] == 1


def test_reminder_month_follows_shanghai():
    assert teaching_goals._month("2028-02-14T16:00:00Z") == "2028-02"
    assert teaching_goals._month("2028-02-29T15:59:59Z") == "2028-02"
    assert teaching_goals._month("2028-02-29T16:00:00Z") == "2028-03"


def test_goal_excel_matches_class_and_group_statistics(monkeypatch):
    from io import BytesIO
    from openpyxl import load_workbook

    fixture = _seed_group_leader_fixture()
    class_id = fixture["class_id"]
    admin = fetch_one("SELECT id FROM app_users WHERE username='admin'")["id"]
    goal = teaching_goals.get_member_goals(fixture["member_id"])[0]
    teaching_goals.save_member_goal(fixture["member_id"], goal["binding_id"], goal["code"], "yes")
    report = teaching_goals.get_class_goal_report(admin, class_id)
    assert report["summary"]["achievement_rate"] == 0.25
    assert sum(row["unanswered"] for row in report["groups"]) == 3
    book = load_workbook(BytesIO(teaching_goals.export_class_goals(admin, class_id)))
    assert book.active["G2"].value == 0.25
    assert book["目标明细"]["G2"].value == 0.5
    assert book["目标明细"]["G2"].number_format == "0.0%"
    assert fetch_one("SELECT id FROM audit_logs WHERE action='learning.teaching_goals.export' AND org_unit_id=?",
                     (class_id,))
    for denied in ("plans:read", "exports:normal"):
        monkeypatch.setattr(teaching_goals, "accessible_org_ids",
                            lambda actor, permission: {"other"} if permission == denied else None)
        with pytest.raises(PermissionError):
            teaching_goals.export_class_goals(admin, class_id)


def test_annual_class_center_history_weighted_and_scoped(monkeypatch):
    from io import BytesIO
    from openpyxl import load_workbook
    from app.services.audit import write_audit

    fixture = _seed_group_leader_fixture()
    cid = fixture["class_id"]
    with transaction() as c:
        parent = execute(c, "SELECT parent_id FROM org_units WHERE id=?", (cid,)).fetchone()["parent_id"]
        other = execute(c, "SELECT id FROM org_units WHERE parent_id=? AND id<>?", (parent, cid)).fetchone()["id"]
    admin = fetch_one("SELECT id FROM app_users WHERE username='admin'")["id"]
    monkeypatch.setattr(teaching_goals, "accessible_org_ids", lambda user, perm: {cid, other})
    clock = ["2026-01-02T01:00:00+00:00"]
    monkeypatch.setattr(teaching_goals, "_now_for_database", lambda c: clock[0])
    member = fixture["member_id"]
    goal = teaching_goals.get_member_goals(member)[0]
    for decision in ("no", "yes"):
        teaching_goals.save_member_goal(member, goal["binding_id"], goal["code"], decision)
    with transaction() as c:
        write_audit(c, actor_user_id=admin, action=teaching_goals.PROGRESS_ACTION,
                    resource_type="teaching_goal_month", resource_id="2026-01",
                    org_unit_id=other, after={"yes": 6, "possible": 6})
    clock[0] = "2026-02-02T01:00:00+00:00"
    teaching_goals.save_member_goal(member, goal["binding_id"], goal["code"], "no")
    report = teaching_goals.annual_goal_report(admin, 2026)
    row = next(row for row in report["classes"] if row["class_id"] == cid)
    assert row["months"] == [0.25, 0] + [None] * 10
    assert row["annual_rate"] == 1 / 8
    assert len(report["centers"]) == 1
    assert report["centers"][0]["months"][0] == 0.7
    assert report["centers"][0]["annual_rate"] == 7 / 14
    monkeypatch.setattr(teaching_goals, "accessible_org_ids",
                        lambda user, perm: {cid} if perm == "exports:normal" else {cid, other})
    book = load_workbook(BytesIO(teaching_goals.annual_goal_excel(admin, 2026)))
    assert book["2026年班级达成率"].max_row == 2
    assert book.active["C2"].value == 0.25
    assert book.active["D2"].value == 0
    assert book.active["E2"].value is None
    assert book.active["O2"].value == 1 / 8
    monkeypatch.setattr(teaching_goals, "accessible_org_ids", lambda user, perm: set())
    with pytest.raises(PermissionError):
        teaching_goals.annual_goal_excel(admin, 2026)


def test_class_personal_export_scoped_details_and_per_member_summary(monkeypatch):
    from io import BytesIO
    from openpyxl import load_workbook
    from app.api.auth import current_user

    fixture = _seed_group_leader_fixture()
    cid = fixture["class_id"]
    admin = fetch_one("SELECT id FROM app_users WHERE username='admin'")["id"]
    first = teaching_goals.get_member_goals(fixture["member_id"])[0]
    for mid, decision in [(fixture["member_id"], "yes"), (fixture["other_member_id"], "no")]:
        teaching_goals.save_member_goal(mid, first["binding_id"], first["code"], decision)
    report = teaching_goals.get_class_goal_report(admin, cid)
    assert "people" not in report
    path = f"/api/v1/classes/{cid}/teaching-goals/export?include_members=true"
    with TestClient(app) as client:
        assert client.get(path).status_code == 401
        app.dependency_overrides[current_user] = lambda: {"id": admin, "permissions": ["exports:normal"]}
        try:
            response = client.get(path)
            assert response.status_code == 200
            book = load_workbook(BytesIO(response.content))
            assert book.sheetnames == ["教学目标达成记录表", "班级与小组", "目标明细", "个人汇总", "个人明细"]
            matrix = book.active
            assert matrix["D4"].value == 1 and matrix["R4"].value == 11
            assert matrix["S3"].value == "15项教学目标"
            assert matrix.cell(matrix.max_row, 2).value == "班级落地率"
            assert {matrix["D5"].value, matrix["D6"].value} == {1, None}
            filled = next(c for c in matrix["D"][4:6] if c.value == 1)
            assert filled.fill.fgColor.rgb.endswith("339966")
            assert [matrix[f"D{i}"].value for i in (8, 9, 10)] == [1, 1, 0.5]
            assert matrix["R10"].value == "—"
            summary = list(book["个人汇总"].values)[1:]
            details = list(book["个人明细"].values)[1:]
            assert len(summary) == 2 and len(details) == 4
            assert sorted(r[4:] for r in summary) == [(2, 0, 1, 1, 0, 0.5), (2, 1, 0, 1, 0.5, 0.5)]
            assert sorted(r[-1] for r in details) == sorted(["已完成", "未完成", "未填写", "未填写"])
            assert {r[3] for r in summary} == {"V1.2组长", "V1.2跨组学长"}
            assert all("手机" not in str(c.value) for sheet in book for c in sheet[1])
            for denied in ("members:read", "plans:read", "exports:normal"):
                monkeypatch.setattr(teaching_goals, "accessible_org_ids",
                                    lambda actor, perm: {"other"} if perm == denied else {cid})
                assert client.get(path).status_code == 403
        finally:
            app.dependency_overrides.pop(current_user, None)
