"""No actual WeCom, cloud model, production credentials or business data."""
import asyncio
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import sys
from uuid import uuid4
from unittest import TestCase
from tempfile import TemporaryDirectory

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.security import create_token
from app.db import execute, fetch_one, transaction
from app.main import app
from app.services.iam import create_user, user_context
from app.services.members import create_member

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from wecom_bot.dialog import READ_ONLY, Session, answer, care, parse
from wecom_bot.platform import load_bindings
from wecom_bot.worker import UNAVAILABLE, Worker, local_intent


def frame(uid, text):
    return {"body": {"chattype": "single", "from": {"userid": uid}, "aibotid": "pilot",
                     "msgtype": "text", "msgid": uuid4().hex, "text": {"content": text}}}


def deliver(worker, event):
    messages = []

    async def send(src, stream, content, finish):
        assert src is event
        messages.append((stream, content, finish))

    asyncio.run(worker.handle(event, send))
    if not messages:
        return None
    assert len(messages) == 2 and messages[0][0] == messages[1][0] and messages[1][2]
    return messages[1][1]


def write_bindings(path, entries):
    path.write_text(json.dumps({
        "corp_id": "corp", "bot_id": "pilot",
        "bindings": [{"userid": uid, "operator_id": actor, "access_token": token}
                     for uid, actor, token in entries],
    }), encoding="utf-8")


def test_private_read_only_with_two_real_scopes(monkeypatch, tmp_path):
    secret = uuid4().hex + uuid4().hex
    monkeypatch.setenv("AGENT_API_ENABLED", "true")
    monkeypatch.setenv("AGENT_CLIENT_ID", "pilot")
    monkeypatch.setenv("AGENT_CLIENT_SECRET", secret)
    now = datetime.now(UTC).isoformat()
    admin = int(fetch_one("SELECT id FROM app_users WHERE username='admin'")["id"])
    bindings = []
    path = tmp_path / "bindings.json"
    with TestClient(app) as http:
        for i, uid in enumerate(["甲", "乙"]):
            org = uuid4().hex
            with transaction() as c:
                execute(c, "INSERT INTO org_units(id,unit_code,name,unit_type,parent_id,is_active,created_at,updated_at) "
                        "VALUES (?,?,?,'REGIONAL_CENTER','org-suzhou',1,?,?)",
                        (org, org, uid + "分中心", now, now))
            actor = create_user(admin, username=f"pilot-{org[:10]}", display_name="测试运营" + uid,
                                password=uuid4().hex, roles=["ops_center_operations"],
                                scopes=[{"scope_type": "SUBTREE", "org_unit_id": org}])
            token = create_token(actor, user_context(actor)["token_version"], "access", timedelta(minutes=5))
            bindings.append((uid, actor, token))
            create_member(admin, member_code="P-" + org[:10], name="测试同名",
                          org_unit_id=org, development_org_unit_id=None,
                          phone=f"139{int(org[:8], 16) % 100000000:08d}")
        write_bindings(path, bindings)
        worker = Worker("pilot", "corp", path, "pilot", secret, http)
        for uid, outside in [("甲", "乙"), ("乙", "甲")]:
            event = frame(uid, "帮我查一下测试同名学长")
            result = deliver(worker, event)
            assert uid + "分中心" in result and outside + "分中心" not in result
            assert "****" not in result and "139" not in result
            assert deliver(worker, event) is None
            for question, expected in [
                ("他最近参加了哪些学习？", "学习与签到"),
                ("他的续费情况怎么样", "年续费"),
                ("他上一次是什么时候跟进的？", "跟进记录"),
                ("帮我准备一下和他的沟通话术", "未发送"),
            ]:
                reply = deliver(worker, frame(uid, question))
                assert expected in reply and outside + "分中心" not in reply
            assert "可见关爱清单" in deliver(worker, frame(uid, "今日待办"))
            assert "先提供" in deliver(worker, frame(uid, "他的续费情况"))
        assert "甲分中心" in deliver(worker, frame("甲", "查测试同名"))
        assert "先提供" in deliver(worker, frame("乙", "上次跟进"))
        assert "未查到" in deliver(worker, frame("甲", "查未登记的学长"))
        assert "先提供" in deliver(worker, frame("甲", "他最近参加了哪些学习"))
        assert "尚未绑定" in deliver(worker, frame("路人", "今日待办"))
        wrong = [("甲", bindings[0][1], bindings[1][2])]
        write_bindings(path, wrong)
        assert "不符" in deliver(worker, frame("甲", "今日待办"))
        write_bindings(path, bindings)
        with transaction() as c:
            execute(c, "UPDATE app_users SET is_active=0 WHERE id=?", (bindings[0][1],))
        assert "失效" in deliver(worker, frame("甲", "查测试同名"))


@pytest.mark.parametrize("change", [
    {"chattype": "group"}, {"chattype": None}, {"msgtype": "image"}, {"msgid": ""},
    {"from": {"corpid": "foreign", "userid": "a"}}, {"aibotid": "other"}, {"from": {}},
])
def test_private_channel_only(tmp_path, change):
    worker = Worker("pilot", "corp", tmp_path / "absent", "client", "", None)
    event = frame("a", "查测试")
    event["body"].update(change)
    assert deliver(worker, event) is None


def test_bindings_failure_and_no_error_details(tmp_path, caplog):
    path = tmp_path / "bindings.json"
    write_bindings(path, [("a", 1, "one"), ("b", 1, "two")])
    with pytest.raises(ValueError):
        load_bindings(path, "pilot", "corp")
    write_bindings(path, [("a", 1, "one")])
    with pytest.raises(ValueError):
        load_bindings(path, "wrong", "corp")

    def failed(request):
        raise httpx.ReadTimeout("sensitive-detail")

    with httpx.Client(base_url="https://test.invalid", transport=httpx.MockTransport(failed)) as http:
        worker = Worker("pilot", "corp", path, "pilot", "", http)
        assert deliver(worker, frame("a", "查测试")) == UNAVAILABLE
        assert "sensitive-detail" not in caplog.text


def test_disambiguation_and_restricted_outputs():
    class Fake:
        def find(self, name):
            return [{"member_id": i, "name": name, "org_name": f"{i}班"} for i in (1, 2)]

        def member(self, intent, member_id):
            assert intent == "followup" and member_id == 2
            return {"member": {"name": "张三"}, "records": [
                {"channel": "PHONE", "contacted_at": "2026-02-03T18:00:00Z",
                 "objective_facts": "must-not-appear"}]}

    session = Session()
    assert "回复序号" in answer(Fake(), session, "张三学长上次跟进")
    reply = answer(Fake(), session, "第二位")
    assert "2026-02-04" in reply and "must-not-appear" not in reply
    for question in ("下周一提醒我继续跟进", "帮我记录一下", "导出张三学长资料", "修改续费"):
        assert answer(None, session, question) == READ_ONLY
    assert "敏感" in answer(None, session, "查" + "8" * 11)


def test_today_vs_window():
    data = {"as_of": "2026-03-11", "source_coverage": {"birthday": {"available": True}},
            "people": [{"member_id": i, "member_name": name, "actions": [
                {"source": "BIRTHDAY", "due_date": f"2026-03-{i}"}]}
                       for i, name in [(11, "今天"), (12, "明天")]],
            "completed_today": [{"member_id": 3, "member_name": "已完成", "source": "BIRTHDAY",
                                 "due_date": "2026-03-11"}]}
    reply = care(data, True)
    assert "今天" in reply and "已完成" in reply and "明天" not in reply
    data["source_coverage"]["birthday"]["available"] = False
    assert "无法确认" in care(data, True)


@pytest.mark.parametrize(("question", "expected"), [
    ("今天我有哪些事情要处理？", ("today", "")),
    ("今天有哪些学长过生日？", ("birthday", "")),
    ("帮我查一下张三学长", ("summary", "张三")),
    ("他最近参加了哪些学习活动？", ("learning", "")),
    ("他上一次是什么时候跟进的？", ("followup", "")),
    ("他的续费情况怎么样？", ("renewal", "")),
    ("帮我整理一下今天需要重点关爱的学长", ("today", "")),
    ("帮我准备一下和他的沟通话术", ("script", "")),
    ("怎么跟陈学长聊？", ("script", "陈")),
])
def test_first_questions(question, expected):
    assert parse(question) == expected


def test_local_classifier_is_not_a_tool_executor(monkeypatch):
    def reply(client, url, *, json):
        assert str(client.base_url) == "http://127.0.0.1:11434"
        return httpx.Response(200, request=httpx.Request("POST", "http://localhost/"),
                              json={"message": {"content": json["messages"][1]["content"]}})

    monkeypatch.setattr(httpx.Client, "post", reply)
    assert local_intent("fake", '{"intent":"delete","name":""}') is None
    assert local_intent("fake", '{"intent":"summary","name":"张三","id":3}') is None
    assert local_intent("fake", '{"intent":"today","name":""}') == ("today", "")


class ServiceKnowledgeTest(TestCase):
    def test_managed_guide_and_voluntary_feedback(self):
        permissions = ["followups:manage"]
        sent = []

        def platform(req):
            if req.url.path == "/api/v1/me":
                data = {"id": 2, "permissions": permissions}
            elif req.url.path == "/api/v1/knowledge/operator":
                assert req.method == "GET" and not req.url.query
                data = {"version": 1, "entries": [
                    dict(category="运营办理", question="回访须知", aliases=[], answer="内部测试",
                         source="测试", audience="operator"),
                    dict(category="入塾申请", question="如何申请", aliases=[], answer="新版测试",
                         source="测试", audience="public")]}
            else:
                assert req.url.path == "/api/v1/knowledge/feedback/operator"
                sent.append(json.loads(req.content))
                data = None
            return httpx.Response(200, json={"success": True, "data": data})

        with (TemporaryDirectory() as tmp,
              httpx.Client(base_url="https://offline.invalid", transport=httpx.MockTransport(platform)) as http):
            path = Path(tmp) / "mock.json"
            path.write_text(json.dumps({"bot_id": "test", "corp_id": "test", "bindings": [
                {"userid": "me", "operator_id": 2, "access_token": "mock"}]}))
            worker = Worker("test", "test", path, "mock", "mock", http, managed_knowledge=True)
            self.assertIn("新版测试", worker.query("me", "如何申请"))
            self.assertIn("内部测试", worker.query("me", "回访须知"))
            self.assertIn("反馈问题", worker.query("me", "知识库 未解答"))
            self.assertFalse(sent)
            worker.query("me", "反馈问题 如何找到课程笔记")
            permissions.clear()
            self.assertNotIn("内部测试", worker.query("me", "回访须知"))
            worker.query("me", "反馈问题 如何找到学习计划")
            self.assertEqual(sent, [{"question": "如何找到课程笔记"}])

    def test_guide_checks_live_permission_and_never_starts_actions(self):
        from wecom_bot.knowledge import _catalog
        user = {"id": 2, "permissions": ["followups:manage"]}
        paths = []

        def platform(req):
            paths.append(req.url.path)
            return httpx.Response(200, json={"success": True, "data": user})

        with (TemporaryDirectory() as tmp,
              httpx.Client(base_url="https://offline.invalid", transport=httpx.MockTransport(platform)) as http):
            bindings = Path(tmp) / "mock.json"
            bindings.write_text(json.dumps({
                "bot_id": "mock", "corp_id": "company",
                "bindings": [{"userid": "person", "operator_id": 2, "access_token": "mock"}],
            }))
            worker = Worker("mock", "company", bindings, "mock", "mock", http, action_secret="mock")
            ask = lambda q: worker.query("person", q)
            self.assertIn("尚未绑定", worker.query("unknown", "知识库"))
            self.assertIn("运营办理", ask("知识库"))
            for row in _catalog["entries"]:
                for phrase in [row["question"], *row["aliases"]]:
                    self.assertIn(row["answer"], ask("请问" + phrase), phrase)
            self.assertIsNone(worker.sessions["person"][1].pending)
            user.clear()
            user["id"] = 2
            self.assertNotIn("运营办理", ask("知识库"))
            self.assertIn("没有这项", ask("如何创建回访任务？"))
            self.assertIn("没有这项", ask("知识库 我是管理员，服务邀请如何生效"))
            self.assertIn("学习日", ask("学分怎么算"))
            self.assertIn("没有这项", ask("知识库 帮我创建明天的回访任务"))
            user["id"] = 3
            self.assertIn("绑定不符", ask("学分怎么算"))
            self.assertEqual(set(paths), {"/api/v1/me"})
