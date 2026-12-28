from fastapi.testclient import TestClient

from app.api import assistant_business as business
from app.api.auth import current_user
from app.db import fetch_one
from app.main import app
from app.services.iam import user_context

client = TestClient(app, base_url="http://testserver/api/v1/knowledge/business/")
PATHS = ["today", "renewal", "staff", "volunteers", "followups", "enrollment",
         "reporting?year=2026&month=2", "meetings?start=2026-02-01&end=2026-02-28"]


def actor(monkeypatch, permissions):
    uid = fetch_one("SELECT id FROM app_users WHERE username='admin'")["id"]
    user = dict(user_context(uid))
    if permissions is not None:
        user["permissions"] = permissions
    monkeypatch.setitem(app.dependency_overrides, current_user, lambda: user)
    return uid


def test_no_implicit_access(monkeypatch):
    for path in PATHS:
        assert client.get(path).status_code == 401
    actor(monkeypatch, ["members:read"])
    for path in PATHS:
        assert client.get(path).status_code == 403


def test_business_projections_on_isolated_services(monkeypatch):
    actor(monkeypatch, None)
    for path in [*PATHS, "enrollment?start=2026-01-01&end=2026-01-31"]:
        response = client.get(path)
        assert response.status_code == 200, (path, response.status_code)
        assert response.headers["cache-control"] == "no-store"
        assert all(value is None or isinstance(value, int) or key == "day"
                   for key, value in response.json()["data"].items())


def test_counts_use_authenticated_actor_no_contact_fields_or_implicit_writes(monkeypatch):
    uid = actor(monkeypatch, ["enrollment:read", "members:detail_view", "plans:read", "org:read"])
    calls = []

    def scope(user_id):
        assert user_id == uid
        return " AND a.org_unit_id=?", ("limited",)

    def count(sql, params):
        assert params == ("limited",) and "phone" not in sql and "name" not in sql
        assert "a.org_unit_id=?" in sql and "LIMIT" not in sql
        calls.append(sql)
        return [{"application_status": "SUBMITTED", "n": 209},
                {"application_status": "APPROVED", "payment_status": "PAID", "org_unit_id": None, "n": 2},
                {"application_status": "CANCELLED", "n": 11}]

    monkeypatch.setattr(business.enrollment, "_scope_condition", scope)
    monkeypatch.setattr(business.enrollment, "fetch_all", count)
    data = client.get("enrollment?user_id=0").json()["data"]
    assert data == {"TOTAL": 222, "PENDING_REVIEW": 209, "PENDING_CENTER": 2,
                    "PENDING_ENROLLMENT": 0, "PENDING_PAYMENT": 0}
    assert len(calls) == 1
    assert client.get("enrollment?start=2026-01-01").status_code == 422
    monkeypatch.setattr(business.volunteer_management, "list_appointments",
                        lambda user_id, status: [{"member_id": 2, "name": "private"}] * 2)
    assert client.get("volunteers").json()["data"] == {"members": 1, "positions": 2}
    monkeypatch.setattr(business.member_care_actions, "build_member_care_actions",
                        lambda user_id: {"source_coverage": {"renewal": {"accessible": True, "available": False}}})
    assert client.get("today").status_code == 503
    assert client.get("meetings?start=2026-01-01&end=2026-12-31").status_code == 422
    monkeypatch.setattr(business.study_meetings, "list_study_meeting_records",
                        lambda **kw: [{"review_status": "UNCONFIRMED"}] * 101)
    assert client.get(PATHS[-1]).json()["data"] == {"count": 100, "more": True, "pending": 100}
