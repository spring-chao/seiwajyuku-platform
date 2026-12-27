from datetime import timedelta
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx

from app.api import assistant, assistant_tools as tools
from app.core.security import create_token
from app.db import fetch_one
from app.main import app
from app.services.iam import user_context

client = TestClient(app, base_url="http://testserver/api/v1/knowledge/")


def admin():
    uid = fetch_one("SELECT id FROM app_users WHERE username='admin'")["id"]
    token = create_token(uid, user_context(uid)["token_version"], "access", timedelta(minutes=5))
    return uid, {"Authorization": "Bearer " + token}


def test_authenticated_topics_only_and_shared_budget(monkeypatch):
    _, auth = admin()
    monkeypatch.setenv("CLOUDBASE_AI_ENV_ID", "offline")
    monkeypatch.setenv("CLOUDBASE_AI_API_KEY", "mock")
    monkeypatch.setenv("BIRTHDAY_AI_MODEL", assistant.MODEL)
    monkeypatch.setattr(assistant, "LIMIT", 2)
    monkeypatch.setattr(assistant, "RESERVATION", "knowledge.ai.test." + uuid4().hex)
    calls = []

    def model(url, **kwargs):
        calls.append(kwargs["json"])
        if len(calls) == 2:
            raise httpx.ReadTimeout("test")
        return httpx.Response(200, request=httpx.Request("POST", "https://test.invalid"),
                              json={"choices": [{"finish_reason": "stop", "message": {"content": "示例讲解"}}]})

    monkeypatch.setattr(tools.httpx, "post", model)
    assert client.post("explain", json={"topic": "PDCA"}).status_code == 401
    for payload in [{"topic": "内部记录"}, {"topic": "OKR", "history": "private"},
                    {"topic": "OKR", "task": "未知任务"}]:
        assert client.post("explain", headers=auth, json=payload).status_code == 422
    assert not calls
    valid = {"topic": "PDCA", "task": "plan", "style": "brief"}
    result = client.post("explain", headers=auth, json=valid)
    assert result.json()["data"]["answer"] == "示例讲解"
    assert result.headers["cache-control"] == "no-store"
    assert "PDCA" in str(calls) and "admin" not in str(calls) and "history" not in str(calls)
    assert client.post("explain", headers=auth, json=valid).status_code == 503
    assert client.post("explain", headers=auth, json=valid).status_code == 429
    assert len(calls) == 2 and assistant.reserve("mini", None) is False


def test_brief_reuses_dashboard_scope_and_only_projects_aggregates(monkeypatch):
    uid, auth = admin()
    target = "operations-brief?year=2026&month=1"
    assert client.get(target).status_code == 401
    assert client.get("operations-brief?year=2026&month=14", headers=auth).status_code == 422
    calls = []

    def snapshot(**kwargs):
        calls.append(kwargs)
        return {"summary": {"new_member_count": 9}, "birthday_members": [{"name": "private"}],
                "data_quality": {k: 2 for k in ("missing_join_date_count", "unscheduled_class_count",
                   "unlinked_class_meeting_count", "duplicate_class_node_count", "invalid_direct_root_class_count")}}
    monkeypatch.setattr(tools, "operations_snapshot", snapshot)
    result = client.get(target + "&user_id=0", headers=auth)
    assert calls == [{"user_id": uid, "year": 2026, "month": 1}]
    assert result.json()["data"]["new_members"] == 9
    assert "private" not in result.text and result.headers["cache-control"] == "no-store"
