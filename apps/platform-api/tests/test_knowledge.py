from datetime import timedelta
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from app.api import auth, knowledge
from app.core.security import create_token
from app.db import fetch_one
from app.main import app
from app.migrations import run_migrations
from app.services.iam import create_user, user_context

BASE = "/api/v1/knowledge"


@pytest.fixture
def actors():
    client = TestClient(app, base_url="http://testserver" + BASE + "/")
    admin = fetch_one("SELECT id FROM app_users WHERE username='admin'")["id"]

    def headers(uid):
        token = create_token(uid, user_context(uid)["token_version"], "access", timedelta(minutes=5))
        return {"Authorization": "Bearer " + token}

    editor = create_user(admin, username="qa-" + uuid4().hex[:10], display_name="问答编辑",
                         password=uuid4().hex, roles=["operations_admin"],
                         scopes=[{"scope_type": "SUBTREE", "org_unit_id": "org-suzhou"}])
    return client, headers(editor), headers(admin)


def draft():
    suffix = uuid4().hex[:8].translate(str.maketrans("0123456789", "abcdefghij"))
    return dict(revision=0, category="学习与学分", question="怎样查找学习笔记" + suffix,
                answer="在学习手册中查看", source="学习手册")


def test_approval_and_visibility(actors):
    c, editor, reviewer = actors
    assert "0079_service_knowledge.sql" not in run_migrations()
    assert c.get("center").status_code == 401
    assert c.get("operator").status_code == 401
    assert not c.get("center", headers=editor).json()["data"]["can_review"]
    assert c.get("center", headers=reviewer).json()["data"]["can_review"]
    for category in ("学习与学分", "运营办理"):
        data = dict(draft(), category=category)
        item = c.put("draft/new", json=data, headers=editor).json()["data"]
        uid = item["id"]

        def move(action, rev, who=editor):
            return c.post("review/" + uid, json=dict(action=action, revision=rev, reason="请补充来源"), headers=who)

        assert c.put("draft/" + uid, json=data, headers=editor).status_code == 409
        assert c.put("draft/new", json=data, headers=editor).status_code == 409
        assert move("submit", 1).status_code == 200
        assert move("approve", 2).status_code == 403
        assert data["question"] not in c.get("operator", headers=editor).text
        assert move("reject", 2, reviewer).status_code == 200
        data["revision"] = 3
        assert c.put("draft/" + uid, json=data, headers=editor).status_code == 200
        assert move("submit", 4).status_code == 200
        assert move("approve", 5, reviewer).status_code == 200
        assert move("approve", 5, reviewer).status_code == 409
        assert (data["question"] in c.get("public").text) == (category != "运营办理")
        assert data["question"] in c.get("operator", headers=editor).text
        assert c.put("draft/" + uid, json=dict(data, revision=6, answer="未发布的新版"), headers=reviewer).status_code == 200
        assert move("submit", 7, reviewer).status_code == 200
        assert move("approve", 8, reviewer).status_code == 403
        assert move("approve", 8, editor).status_code == 403
        assert "未发布的新版" not in c.get("operator", headers=editor).text
        assert fetch_one("SELECT COUNT(*) AS n FROM audit_logs WHERE resource_type='knowledge' AND resource_id=?", (uid,))["n"] == 8


def test_private_data_and_feedback(actors, monkeypatch):
    monkeypatch.setenv("WECHAT_MEMBER_BINDING_ENABLED", "true")
    c, editor, _ = actors
    for text in ["发到邮箱a@example.com", "号码" + "8"*11, "https://invalid.example", "<script>"]:
        assert c.put("draft/new", headers=editor, json=dict(draft(), answer=text)).status_code == 422
        assert c.post("feedback/operator", headers=editor, json={"question": text}).status_code == 422
    assert c.put("draft/new", headers=editor, json=dict(draft(), question="请问学分怎么算")).status_code == 409
    assert c.post("feedback/member", json={"question": "如何查找课程"}).status_code == 401
    question = draft()["question"]
    monkeypatch.setattr(knowledge, "resolve_member_session", lambda _: {"member_id": 1})
    for _ in range(2):
        assert c.post("feedback/member", json={"question": question}, headers=editor).status_code == 200
    items = c.get("center", headers=editor).json()["data"]["feedback"]
    matches = [r for r in items if r["question"] == question]
    assert len(matches) == 1 and "member_id" not in matches[0]
    assert c.post("resolve/" + matches[0]["feedback_id"], headers=editor).status_code == 200
    assert question not in c.get("center", headers=editor).text
    app.dependency_overrides[auth.current_user] = lambda: {"id": 1, "permissions": ["members:read"]}
    try:
        assert c.get("center").status_code == 403
        assert c.put("draft/new", json=draft()).status_code == 403
        assert "运营办理" not in c.get("operator").text
    finally:
        del app.dependency_overrides[auth.current_user]


def test_guarded_rollback():
    import sqlite3
    from app.migrations import MIGRATION_ROOT
    up = (MIGRATION_ROOT / "sqlite/0079_service_knowledge.sql").read_text(encoding="utf8")
    down = (MIGRATION_ROOT / "rollback/sqlite/0079_service_knowledge.down.sql").read_text(encoding="utf8")
    with sqlite3.connect(":memory:") as db:
        db.executescript("CREATE TABLE schema_migrations(version TEXT);" + up + up)
        db.execute("INSERT INTO knowledge_feedback VALUES ('sample','demo','example','now',NULL)")
        with pytest.raises(sqlite3.IntegrityError):
            db.executescript(down)
        db.rollback()
        assert db.execute("SELECT COUNT(*) FROM knowledge_feedback").fetchone()[0] == 1
        db.execute("DELETE FROM knowledge_feedback")
        db.executescript(down + up)
        assert db.execute("SELECT COUNT(*) FROM knowledge_entries").fetchone()[0] == 1
