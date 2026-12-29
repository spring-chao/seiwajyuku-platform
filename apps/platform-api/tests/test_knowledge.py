from datetime import timedelta
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from app.api import auth, knowledge
from app.core.security import create_token
from app.db import fetch_one
from app.main import app, register_knowledge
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


def test_production_separates_public_operator_and_bound_member_channels(actors, monkeypatch):
    monkeypatch.setenv("WECHAT_MEMBER_BINDING_ENABLED", "true")
    _, editor, reviewer = actors
    production = FastAPI()
    register_knowledge(production, "production")
    with TestClient(production, base_url="http://testserver" + BASE + "/") as client:
        for route in ("center", "files", "material-classes"):
            assert client.get(route).status_code == 401
            assert client.get(route, headers=editor).status_code == 200
        assert client.get("center", headers=reviewer).json()["data"]["admin_only"] is False
        assert client.post("files").status_code == 401
        assert client.put("draft/new", json=draft()).status_code == 401
        public = client.get("public").json()["data"]["entries"]
        assert public and all(row["audience"] == "public" for row in public)
        assert all("author_id" not in row and "file_id" not in row for row in public)
        assert client.get("operator", headers=editor).status_code == 200
        for route in ("operator", "materials", "materials/any"):
            assert client.get(route).status_code == 401
        assert client.get("materials", headers=reviewer).status_code == 401
        for route in ("feedback/operator", "feedback/member"):
            assert client.post(route, json={"question": "学习资料怎样查找"}).status_code == 401


def test_wecom_staff_mini_pair_and_cross_scope_contacts(actors):
    from test_staff_mobile_operations_v1 import _seed_staff_mobile_v1, _wechat_context
    from unittest.mock import patch
    from time import time_ns
    import json
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from app.db import execute, transaction
    from app.api.wecom_contact import TRUST
    f = _seed_staff_mobile_v1()
    key = Ed25519PrivateKey.generate()
    subject = uuid4().hex * 2
    with transaction() as c:
        execute(c, "INSERT INTO wecom_bindings(subject_hash,public_key,last_request) VALUES (?,?,0)",
                (TRUST, key.public_key().public_bytes_raw().hex()))
        execute(c, "UPDATE employee_authorization_grants SET status='REVOKED' WHERE employment_id=?",
                (f["employment_id"],))
    prefix = "/api/v1/wecom/staff/"
    with _wechat_context(), patch("app.services.wechat_identity.exchange_wechat_code",
            return_value={"appid": "staff-mobile-v1-test-app", "openid": uuid4().hex}), patch(
            "app.services.wechat_identity.verify_wechat_phone_ownership", return_value=True), TestClient(app) as client:
        def send(action, *, other=False, stamp=None, **extra):
            data = dict(subject=subject, action=action, stamp=stamp or time_ns() // 1000, **extra)
            raw = "wecom-staff-v1:" + json.dumps(data, sort_keys=True, separators=(",", ":"))
            sig = (Ed25519PrivateKey.generate() if other else key).sign(raw.encode()).hex()
            endpoint = "operations" if action in ("staff_operation", "staff_digest") else "relay"
            return client.post(prefix+endpoint, json=data, headers={"X-Wecom-Signature": sig})
        def change(action, **extra):
            return client.post(prefix+"binding", headers=staff, json=dict(action=action, **extra))
        assert send("pair", other=True).status_code == 401
        stamp = time_ns() // 1000
        code = send("pair", stamp=stamp).json()["data"]["code"]
        assert send("pair", stamp=stamp).status_code == 409
        name = fetch_one("SELECT name FROM members WHERE id=?", (f["focal_member_id"],))["name"]
        assert send("contact", name=name).json()["data"]["state"] == "unbound"
        roster = "业务查询 移动运营授权分中心在册多少人"
        assert send("staff_operation", text=roster).status_code == 403
        assert client.post(prefix+"binding", json={"action":"bind","code":code}).status_code == 401
        bind = client.post("/api/v1/wechat/person-bindings/verify", json={
            "wx_login_code":"mock", "name":f["staff_name"], "phone":f["staff_phone"], "phone_verification":"mock"})
        staff = {"Authorization": "Bearer " + bind.json()["data"]["access_token"]}
        assert change("bind", code=code).status_code == 200
        assert change("bind", code=code).status_code == 409
        stamp = time_ns() // 1000
        assert send("staff_operation", text="测试通知", stamp=stamp).json()["data"]["text"] == "小塾通知测试"
        assert send("staff_operation", text="测试通知", stamp=stamp).status_code == 403
        assert send("staff_operation", text="自动初审入塾申请").status_code == 403
        assert send("staff_operation", text="测试通知", other=True).status_code == 401
        def grant(status):
            with transaction() as c:
                execute(c, "UPDATE employee_authorization_grants SET status=? WHERE employment_id=?",
                        (status, f["employment_id"]))
        assert send("staff_operation", text=roster).status_code == 403
        assert send("staff_digest", text="本人工作提醒").status_code == 403
        grant("ACTIVE")
        digest = send("staff_digest", text="本人工作提醒").json()["data"]
        assert set(digest) == {"date", "owner", "pending"}
        assert send("staff_digest", text="本人工作提醒", digest_owner="c"*64).status_code == 403
        assert send("staff_digest", text="自动初审入塾申请").status_code == 422
        result = send("staff_operation", text=roster)
        assert result.headers["Cache-Control"] == "no-store"
        count = fetch_one("SELECT COUNT(*) AS n FROM members WHERE org_unit_id=? AND status='ACTIVE'",
                          (f["center_id"],))["n"]
        assert count > 0
        assert result.json()["data"]["text"] == f"移动运营授权分中心在册学员 {count} 人。"
        ctx = result.json()["data"]["query_context"]
        assert send("staff_operation", text="业务查询 其中本月新增多少人", query_context=ctx).status_code == 403
        assert "不能用于办理" in send("staff_operation", text="自动初审入塾申请",
                                  query_context=ctx).json()["data"]["text"]
        outside = send("staff_operation", text="业务查询 移动运营范围外分中心在册多少人")
        assert "未能" in outside.json()["data"]["text"]
        assert send("staff_operation", text="业务查询 今天生日有哪些").status_code == 403
        assert send("staff_operation", text="业务查询 入塾申请统计").status_code == 403
        assert "待处理" in send("staff_operation", text="业务查询 跟进任务统计").json()["data"]["text"]
        with transaction() as c:
            execute(c, "INSERT INTO role_permissions(role_key, permission_key) "
                    "SELECT role_key, 'plans:read' FROM employee_authorization_grants WHERE employment_id=?",
                    (f["employment_id"],))
            execute(c, "UPDATE members SET birthday='1990-12-31' WHERE id IN (?, ?)",
                    (f["focal_member_id"], f["outside_member_id"]))
        from datetime import date
        refreshed = send("staff_digest", text="本人工作提醒", digest_owner=digest["owner"]).json()["data"]
        assert set(refreshed) == {"date", "owner", "pending", "birthdays"}
        with patch("app.services.assistant_new_members.business_today", return_value=date(2026, 12, 31)), \
                patch("app.services.assistant_staff_queries.datetime") as clock:
            clock.now.return_value.date.return_value = date(2026, 12, 31)
            data = send("staff_operation", text="业务查询 其中本月新增多少人", query_context=ctx).json()["data"]
            assert "移动运营授权分中心" in data["text"] and "当前在册" in data["text"]
            data = send("staff_operation", text="业务查询 上个月呢", query_context=data["query_context"]).json()["data"]
            assert "移动运营授权分中心" in data["text"] and "2026-11" in data["text"]
            assert send("staff_operation", text="业务查询 帮我列出学习异常人员",
                        query_context=data["query_context"]).status_code == 403
            assert "本人待跟进任务" in send("staff_operation", text="业务查询 今日待办").json()["data"]["text"]
            brief = send("staff_operation", text="业务查询 移动运营授权分中心运营简报").json()["data"]
            assert "在册学员" in brief["text"] and "新增" in brief["text"]
            grant("REVOKED")
            assert send("staff_digest", text="本人工作提醒", digest_owner=digest["owner"]).status_code == 403
            assert send("staff_operation", text="业务查询 其中本月新增多少人", query_context=ctx).status_code == 403
            grant("ACTIVE")
        with patch("app.services.assistant_staff_queries.datetime") as clock:
            clock.now.return_value.date.return_value = date(2026, 12, 31)
            reply = send("staff_operation", text="业务查询 今天有几位学长过生日").json()["data"]["text"]
            assert "1 位" in reply and "1990" not in reply and name not in reply
        command = f"明天10点回访#{f['focal_member_id']}"
        preview = send("staff_operation", text=command).json()["data"]
        decision = dict(text="确认办理", proof=preview["proof"], code=preview["code"])
        grant("REVOKED")
        assert send("staff_operation", **decision).status_code == 403
        grant("ACTIVE")
        assert "已办理" in send("staff_operation", **decision).json()["data"]["text"]
        assert "已处理" in send("staff_operation", **decision).json()["data"]["text"]
        grant("REVOKED")
        res = send("contact", name=name)
        assert res.json()["data"]["phone"] == f["focal_phone"]
        assert "no-store" in res.headers["cache-control"]
        outside = fetch_one("SELECT name FROM members WHERE id=?", (f["outside_member_id"],))["name"]
        assert send("contact", name=outside).json()["data"]["state"] == "found"
        with transaction() as c:
            execute(c, "UPDATE members SET name=? WHERE id=?", (name, f["outside_member_id"]))
        choices = send("contact", name=name).json()["data"]
        assert len(choices["choices"]) == 2 and "phone" not in choices
        assert "phone" not in send("contact", name=name, pick=1).text
        assert send("contact", name=name, pick=1, selection=choices["selection"]).json()["data"]["state"] == "found"
        assert change("unlink").status_code == 200
        assert send("staff_operation", text="测试通知").status_code == 403
        assert change("bind", code=code).status_code == 409
        assert change("bind", code=send("pair").json()["data"]["code"]).status_code == 200
        with transaction() as c:
            execute(c, "UPDATE operations_employments SET employment_status='ENDED' WHERE id=?", (f["employment_id"],))
        assert send("contact", name=name).json()["data"]["state"] == "unbound"
        assert fetch_one("SELECT id FROM audit_logs WHERE action='wecom.contact' AND result='SUCCESS' AND actor_user_id=?",
                         (f["user_id"],))


def test_assistant_public_fee_image_and_revocation(actors, monkeypatch):
    from app.api import assistant as a
    c, _, _ = actors
    monkeypatch.setattr(a, "_target_shuku_options", lambda: [{"name":"测试塾","id":"test"}])
    monkeypatch.setattr(a, "_public_shuku_profile", lambda _: dict(status="READY", fee_amount="3800",
        fee_unit="元/人/年", fee_applies_to=["ENROLLMENT","RENEWAL"], contact_name="secret", bank_account="private"))
    monkeypatch.setattr(a, "_image_cache", {})
    monkeypatch.setattr(a, "general_link", lambda: {"id":1,"token_hash":"test"})
    assert c.get("enrollment").json()["data"] == {"available":True,"options":[
        {"name":"测试塾","id":"test","price":"3800元/人/年","renewal":True}]}
    monkeypatch.setattr(a, "wechat_code", lambda *args, **kwargs: (bytes([255,216,255,0]),"image/jpeg"))
    assert c.get("enrollment/code").json()["data"]["mime"] == "image/jpeg"
    monkeypatch.setattr(a, "general_link", lambda: None)
    assert c.get("enrollment/code").status_code == 404


def test_model_uses_only_approved_terms_and_counts_errors(actors, monkeypatch):
    import httpx
    from app.api import assistant as a
    c, _, _ = actors
    monkeypatch.setenv("WECHAT_MEMBER_BINDING_ENABLED", "true")
    monkeypatch.setenv("BIRTHDAY_AI_MODEL", a.MODEL)
    monkeypatch.setenv("CLOUDBASE_AI_ENV_ID", "offline")
    monkeypatch.setenv("CLOUDBASE_AI_API_KEY", "mock")
    monkeypatch.setattr(a, "LIMIT", 2)
    monkeypatch.setattr(a, "RESERVATION", "knowledge.ai.test." + uuid4().hex)
    body = {"words":["申请码"], "previous":"price"}
    assert c.post("consult",json=body).status_code == 401
    monkeypatch.setattr(a, "resolve_wechat_session", lambda _: {"verified_user_id": 1})
    calls = []
    def model(url, **kwargs):
        calls.append(kwargs["json"])
        if len(calls)==2:
            raise httpx.ReadTimeout("test")
        return httpx.Response(200, request=httpx.Request("POST","https://test.invalid"),
            json={"choices":[{"finish_reason":"stop","message":{"content":"applyCode"}}]})
    monkeypatch.setattr(a.httpx, "post", model)
    monkeypatch.setattr(a, "exchange_wechat_code", lambda code: {"openid":"not-a-model-input"})
    def ask(**extra):
        return c.post("consult",json={**body,**extra},headers={"Authorization":"Bearer test"})
    assert ask(words=["示例人物"]).status_code == 422
    assert ask(previous="示例人物").status_code == 422
    assert ask(text="禁止传送原文").status_code == 422
    assert ask().json()["data"]["topic"] == "applyCode"
    assert c.post("consult", json={**body, "wx_login_code":"test-login-only"}).json()["data"]["topic"] is None
    assert ask().json()["data"]["topic"] is None
    assert len(calls)==2 and calls[0]["model"] == a.MODEL
    assert "verified_user_id" not in str(calls)
    assert "test-login-only" not in str(calls) and "not-a-model-input" not in str(calls)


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


def test_archive_provenance_and_approval(actors):
    from urllib.parse import quote
    c, editor, reviewer = actors
    headers = {**editor, "X-Knowledge-Filename": quote("盛和塾学习须知20261225.md")}
    data = "问：怎样领取读书会资料？\n答：请在开课前向班级负责人领取手册。".encode()
    assert c.post("files", content=data).status_code == 401
    result = c.post("files", headers=headers, content=data).json()["data"]
    assert result["count"] == 1 and not result["duplicate"]
    headers["X-Knowledge-Filename"] = "renamed.txt"
    assert c.post("files", headers=headers, content=data).json()["data"]["duplicate"]
    fid = result["file_id"]
    assert c.get("files/" + fid, headers=reviewer).content == data
    item = next(r for r in c.get("files", headers=editor).json()["data"] if r["file_id"] == fid)
    uid, = item["entry_ids"]
    assert "怎样领取读书会资料" not in c.get("public").text
    app.dependency_overrides[auth.current_user] = lambda: {"id": 9999999, "permissions": ["knowledge:edit"]}
    try:
        assert c.get("files/" + fid).status_code == 404
        assert fid not in c.get("files").text
        assert uid not in c.get("center").text
    finally:
        del app.dependency_overrides[auth.current_user]
    decision = dict(action="approve", revision=1)
    assert c.post("review/" + uid, headers=editor, json=decision).status_code == 403
    assert c.post("review/" + uid, headers=reviewer, json=decision).status_code == 200
    row = next(r for r in c.get("public").json()["data"]["entries"] if r["id"] == uid)
    assert "领取手册" in row["answer"] and "第1行" in row["source"]
    assert "filename" not in row and "file_id" not in row
    assert c.post("files", headers=headers, content=data + b"\n").json()["data"]["count"] == 0
    assert c.post("files", headers=headers, content=b"x" * 4194305).status_code == 413
    headers["X-Knowledge-Filename"] = "test.exe"
    assert c.post("files", headers=headers, content=data).status_code == 422


def test_archive_formats(actors):
    import io
    from docx import Document
    from pypdf import PdfWriter
    c, editor, _ = actors

    def upload(name, data):
        return c.post("files", headers={**editor, "X-Knowledge-Filename": name}, content=data)

    doc = Document()
    doc.add_paragraph("问：课程讲义何时发放？")
    doc.add_paragraph("答：签到后在现场领取。")
    buf = io.BytesIO()
    doc.save(buf)
    assert upload("course.docx", buf.getvalue()).json()["data"]["count"] == 1
    assert upload("course.docx", b"not zip").status_code == 422
    pdf = PdfWriter()
    pdf.add_blank_page(width=100, height=100)
    buf = io.BytesIO()
    pdf.write(buf)
    assert upload("scan.pdf", buf.getvalue()).json()["data"]["count"] == 0
    sensitive = "内部通讯录\n问：如何报名？\n答：联系老师".encode()
    assert upload("private.txt", sensitive).json()["data"]["count"] == 0
    assert upload("blank.pdf", b"fake").status_code == 422


def test_every_bound_member_can_download_only_separately_published_materials(actors):
    import base64
    import io
    import zipfile
    from test_v12_mvp import _seed_group_leader_fixture
    from test_wechat_participation_history import _bound_client
    c, editor, reviewer = actors
    fixture = _seed_group_leader_fixture()
    other = "v12-class-other-" + fixture["suffix"]
    assert other in {r["id"] for r in c.get("material-classes", headers=editor).json()["data"]}
    headers = {**editor, "X-Knowledge-Filename": "example.pptx"}
    assert c.post("files", headers=headers, content=b"fake").status_code == 422
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("ppt/presentation.xml", "<presentation/>")
        z.writestr("ppt/slides/slide1.xml", (
            '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            '<a:p><a:t>问：班会如何交流？</a:t></a:p><a:p><a:t>答：轮流分享。</a:t></a:p></p:sld>').encode())
    data = buf.getvalue()
    result = c.post("files", headers=headers, content=data).json()["data"]
    fid = result["file_id"]
    assert result["count"] == 1
    meta = dict(class_org_unit_id=other, study_year=2, study_month=3, meeting="班会", material="PPT")

    def change(action, rev, who, **kwargs):
        return c.post("files/" + fid + "/share", headers=who, json=dict(action=action, revision=rev, **kwargs))

    with _bound_client(fixture) as (_, member):
        route = "materials/" + fid
        assert c.get("materials").status_code == 401
        assert c.get(route, headers=editor).status_code == 401
        assert c.get("files/" + fid, headers=member).status_code in (401, 403)
        assert change("submit", 0, editor, listing=dict(meta, study_month=13)).status_code == 422
        assert change("submit", 0, editor, listing=dict(meta, class_org_unit_id="absent")).status_code == 403
        assert change("submit", 0, editor, listing=meta).status_code == 200
        assert change("approve", 1, editor).status_code == 403
        assert fid not in c.get("materials", headers=member).text
        assert c.get(route, headers=member).status_code == 404
        assert change("reject", 1, reviewer).status_code == 200
        assert change("submit", 2, editor, listing=meta).status_code == 200
        assert change("approve", 1, reviewer).status_code == 409
        assert change("approve", 3, reviewer).status_code == 200
        rows = c.get("materials", headers=member).json()["data"]
        item = next(r for r in rows if r["file_id"] == fid)
        assert item["class_name"] == "V1.2其他班" and item["ext"] == "pptx"
        assert not {"filename", "entry_ids", "author_id", "original"} & item.keys()
        assert c.get(route).status_code == 401
        res = c.get(route, headers=member)
        assert res.headers["cache-control"] == "no-store"
        assert base64.b64decode(res.json()["data"]["base64"]) == data
        assert change("withdraw", 4, reviewer).status_code == 200
        assert c.get(route, headers=member).status_code == 404
        assert fid not in c.get("materials", headers=member).text
        assert "班会如何交流" not in c.get("public").text

    private = c.post("files", headers={**headers, "X-Knowledge-Filename": "notes.txt"},
                     content="内部交流".encode()).json()["data"]["file_id"]
    assert c.post("files/" + private + "/share", headers=editor,
                  json=dict(action="submit", revision=0, listing=meta)).status_code == 422
