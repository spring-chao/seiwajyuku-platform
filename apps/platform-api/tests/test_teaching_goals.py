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
    monkeypatch.setattr(teaching_goals, "_reminder_month", lambda: "2026-12")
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
    monkeypatch.setattr(teaching_goals, "_reminder_month", lambda: "2027-01")
    assert pending() == ["life-purpose", "right-judgment", "management-reading", "meeting-learning"]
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
