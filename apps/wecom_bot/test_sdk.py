"""Run from apps: python -m unittest wecom_bot.test_sdk. No external network."""
import asyncio
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx
from aibot import WSClient, WSClientOptions, WsConnectionManager

from .platform import CST
from .schedules import ScheduleBook
from .worker import SafeLogger, Worker, main


class WeComSmokeTest(IsolatedAsyncioTestCase):
    async def test_signed_staff_operations_only_in_origin_private_chat(self):
        from .staff import StaffRelay
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        key = Ed25519PrivateKey.generate()
        requests, replies = [], []
        def api(req):
            self.assertEqual(req.url.path, "/api/v1/wecom/staff/operations")
            body = json.loads(req.content)
            raw = "wecom-staff-v1:" + json.dumps(body, sort_keys=True, separators=(",", ":"))
            key.public_key().verify(bytes.fromhex(req.headers["X-Wecom-Signature"]), raw.encode())
            self.assertEqual(body["action"], "staff_operation")
            requests.append(body)
            if body["text"] == "自动初审入塾申请":
                return httpx.Response(403)
            if body["text"] == "测试通知":
                data = {"text": "小塾通知测试"}
            elif body["text"] in ("确认办理", "取消办理"):
                self.assertEqual(body["proof"], "demo")
                self.assertEqual(body["code"], "012345")
                data = {"text": body["text"] + "成功"}
            else:
                data = {"text": "尚未提交", "proof": "demo", "code": "012345"}
            return httpx.Response(200, json={"success": True, "data": data})
        async def send(frame, stream, content, finish, **kw):
            if finish:
                replies.append((frame["body"]["from"]["userid"], content))
        with httpx.Client(base_url="https://offline.invalid", transport=httpx.MockTransport(api)) as http:
            relay = StaffRelay(key.private_bytes_raw().hex(), "bot", http, operations=True)
            worker = Worker("bot", "", None, "", "", http, knowledge_only=True, managed_knowledge=True, relay=relay)
            cmd = "把张三调到二组"
            messages = ["测试通知", "测试通知", cmd, "确认 012345", "取消", cmd, "确认 000000",
                        cmd, "确认 012345", "自动初审入塾申请"]
            for i, q in enumerate(messages):
                await worker.handle({"body":{"chattype":"group" if i == 0 else "single", "msgtype":"text",
                                     "aibotid":"bot", "from":{"userid":"other" if i == 3 else "demo"},
                                     "msgid":str(i), "text":{"content":q}}}, send)
        self.assertEqual(replies[0], ("demo", "小塾通知测试"))
        self.assertIn("确认 012345", replies[1][1])
        self.assertIn("没有有效", replies[2][1])
        self.assertIn("不匹配", replies[5][1])
        self.assertIn("权限", replies[-1][1])
        self.assertEqual([r["text"] for r in requests],
                         ["测试通知", cmd, "取消办理", cmd, cmd, "确认办理", "自动初审入塾申请"])
        self.assertEqual(len({r["subject"] for r in requests}), 1)

    async def test_price_to_application_code_in_private_stream(self):
        import base64
        from .staff import StaffRelay
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        key = Ed25519PrivateKey.generate()
        model, received = [], []
        def api(req):
            if req.url.path.endswith("/public"):
                data = {"version":1,"entries":[],"terms":["入塾","费用","申请码"]}
            elif req.url.path.endswith("/consult"):
                body = json.loads(req.content)
                raw = "wecom-staff-v1:" + json.dumps(body, sort_keys=True, separators=(",", ":"))
                key.public_key().verify(bytes.fromhex(req.headers["X-Wecom-Signature"]),raw.encode())
                model.append(body)
                data = {"topic":None}
            elif req.url.path.endswith("/enrollment"):
                data = {"available":True,"options":[{"id":"demo","name":"示例塾","price":"3500元/人/年","renewal":True}]}
            elif req.url.path.endswith("/code"):
                data = {"image":base64.b64encode(bytes([255,216,255,0])).decode()}
            else:
                self.fail("wrong endpoint")
            return httpx.Response(200, json={"success":True,"data":data})
        async def send(frame, stream, content, finish, msg_item=None):
            if finish:
                received.append((content,msg_item))
        with httpx.Client(base_url="https://offline.invalid", transport=httpx.MockTransport(api)) as http:
            relay = StaffRelay(key.private_bytes_raw().hex(), "bot", http)
            worker = Worker("bot","",None,"","",http,knowledge_only=True,managed_knowledge=True,relay=relay)
            for i, q in enumerate(("示例塾入塾费用多少", "发我一下申请码")):
                await worker.handle({"body":{"chattype":"single","msgtype":"text","aibotid":"bot",
                                    "from":{"userid":"demo"},"msgid":str(i),"text":{"content":q}}}, send)
        self.assertIn("3500元/人/年", received[0][0])
        self.assertIn("示例塾", received[1][0])
        self.assertEqual(received[1][1][0]["msgtype"],"image")
        self.assertEqual(model[1]["previous"],"price")
        self.assertNotIn("示例塾",str(model))

    async def test_knowledge_only_free_questions_and_private_contact(self):
        from .staff import StaffRelay
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        key = Ed25519PrivateKey.generate()
        calls = []

        def platform(req):
            calls.append(req.url.path)
            if req.url.path.endswith("/public"):
                source = Path(__file__).with_name("service_knowledge.json")
                return httpx.Response(200, json={"data": json.loads(source.read_text(encoding="utf8"))})
            self.assertEqual(req.url.path, "/api/v1/wecom/staff/relay")
            body = json.loads(req.content)
            raw = "wecom-staff-v1:" + json.dumps(body, sort_keys=True, separators=(",", ":"))
            key.public_key().verify(bytes.fromhex(req.headers["X-Wecom-Signature"]), raw.encode())
            if body["action"] == "pair":
                data = {"state":"pair","code":"ABCDEFGH2345"}
            elif body.get("name") == "示例":
                data = {"state":"found", "phone":"13" + "0"*9}
            else:
                data = {"state":"unbound"}
            return httpx.Response(200, json={"success": True, "data":data})

        with httpx.Client(base_url="https://offline.invalid", transport=httpx.MockTransport(platform)) as http:
            relay = StaffRelay(key.private_bytes_raw().hex(), "bot", http)
            worker = Worker("bot", "", None, "", "", http, knowledge_only=True, managed_knowledge=True, relay=relay)
            self.assertIn("来源",worker.query("guest","你好，请问现场怎么签到呀？"))
            self.assertIn("刷新",worker.query("guest","那失败怎么办？"))
            self.assertEqual(set(calls),{"/api/v1/knowledge/public"})
            self.assertIn("绑定",worker.query("guest","某某学长的电话"))
            self.assertIn("ABCDEFGH2345",worker.query("staff","绑定"))
            for q in ("帮我查一下示例学长的电话", "怎么联系示例", "示例的手机号是多少？"):
                self.assertIn("13"+"0"*9, worker.query("staff",q))
            count = len(calls)
            await worker.handle({"body":{"chattype":"group","msgtype":"text","aibotid":"bot",
                                 "from":{"userid":"staff"},"msgid":"m","text":{"content":"示例的电话"}}}, None)
            self.assertEqual(count, len(calls))

    async def test_private_file_requires_editor_and_deduplicates_events(self):
        from .files import attachment
        from .platform import Notice
        with self.assertRaises(Notice):
            await attachment({"url": "https://other.invalid/f", "aeskey": "mock"}, ("cdn.invalid",))
        uploads, out, permissions = [], [], []

        async def send(frame, stream, text, done):
            if done:
                out.append(text)

        def platform(req):
            if req.url.path == "/api/v1/me":
                return httpx.Response(200, json={"success": True, "data": {"id": 2, "permissions": permissions}})
            assert req.url.path == "/api/v1/knowledge/files"
            uploads.append(req.content)
            return httpx.Response(200, json={"success": True, "data": dict(
                category="学习与学分", duplicate=False, count=1, file_id="sample", note="请核对")})

        with (TemporaryDirectory() as tmp,
              httpx.Client(base_url="https://offline.invalid", transport=httpx.MockTransport(platform)) as http,
              patch("wecom_bot.files.attachment", return_value=("demo.txt", b"example")) as get):
            path = Path(tmp) / "mock.json"
            path.write_text(json.dumps({"bot_id":"test", "corp_id":"test", "bindings":[
                {"userid":"me", "operator_id":2, "access_token":"mock"}]}))
            worker = Worker("test","test",path,"mock","mock",http,managed_knowledge=True,file_hosts=("cdn.invalid",))
            body = {"msgtype":"file","aibotid":"test","msgid":"1","chattype":"group","from":{"userid":"me"},"file":{}}
            await worker.handle({"body": body},send)
            body["chattype"] = "single"
            await worker.handle({"body": body},send)
            get.assert_not_called()
            permissions.append("knowledge:edit")
            body["msgid"] = "2"
            await worker.handle({"body": body},send)
            await worker.handle({"body": body},send)
            self.assertEqual(uploads, [b"example"])
            self.assertIn("已归档",out[-1])

    async def test_private_briefing_across_new_year(self):
        now = datetime(2026, 12, 31, 23, 59, tzinfo=CST)
        out = []

        async def send(ws, req, body, cmd):
            out.append((cmd, body))
            return {"errcode": 0}

        def platform(req):
            self.assertEqual(req.url.host, "offline.invalid")
            if req.url.path.endswith("/me"):
                return httpx.Response(200, json={"success": True, "data": {"id": 2}})
            self.assertTrue(req.url.path.endswith("/today-actions"))
            return httpx.Response(200, json={
                "success": True, "meta": {"read_only": True},
                "data": {"people": [], "as_of": req.url.params["as_of"],
                         "source_coverage": {k: {"available": True}
                                             for k in ("renewal", "birthday", "followup")}},
            })

        with (TemporaryDirectory() as tmp, patch.object(WsConnectionManager, "send_reply", send),
              httpx.Client(base_url="https://offline.invalid", transport=httpx.MockTransport(platform)) as http):
            bindings = Path(tmp) / "mock.json"
            bindings.write_text(json.dumps({
                "bot_id": "mock", "corp_id": "company",
                "bindings": [{"userid": "person", "operator_id": 2, "access_token": "mock"}],
            }))
            client = WSClient(WSClientOptions(bot_id="mock", secret="mock", logger=SafeLogger()))
            worker = Worker("mock", "company", bindings, "mock", "mock", http,
                            book=ScheduleBook(Path(tmp) / "jobs.json"), push=True, clock=lambda: now)

            async def say(text, mid):
                await worker.handle({
                    "headers": {"req_id": mid},
                    "body": {"aibotid": "mock", "from": {"userid": "person"}, "msgtype": "text",
                             "chattype": "single", "msgid": mid, "text": {"content": text}},
                }, client.reply_stream)
                return out[-1][1]["stream"]["content"]

            preview = await say("每天早上八点给我发运营简报", "a")
            self.assertIn("已登记", await say(re.search("确认 [0-9]+", preview)[0], "b"))
            for day in ("2027-01-01", "2027-01-02"):
                now = now.replace(hour=8, minute=0) + timedelta(days=1)
                await worker.dispatch(client.send_message)
                await worker.dispatch(client.send_message)
                cmd, body = out[-1]
                self.assertEqual((cmd, body["chatid"], body["msgtype"]), ("aibot_send_msg", "person", "markdown"))
                self.assertIn(day, body["markdown"]["content"])
            self.assertEqual(len(out), 6)

    async def test_event_to_stream(self):
        out = []
        done = asyncio.Event()

        async def connect(ws):
            ws.on_message({
                "cmd": "aibot_msg_callback", "headers": {"req_id": "mock-req"},
                "body": {"aibotid": "pilot", "msgid": "m", "msgtype": "text",
                         "chattype": "single", "from": {"userid": "u"},
                         "text": {"content": "今日待办"}},
            })

        async def send(ws, req, body, cmd):
            out.append((req, cmd, body["stream"]))
            if body["stream"]["finish"]:
                done.set()
            return {}

        def platform(client, req, **kwargs):
            assert req.url.host == "pilot.invalid"
            if req.url.path == "/platform/api/v1/me":
                return httpx.Response(200, request=req, json={"success": True, "data": {"id": 1}})
            assert req.url.path == "/platform/api/agent/v1/today-actions"
            assert req.headers["x-agent-channel"] == "wecom"
            return httpx.Response(200, request=req, json={
                "success": True, "meta": {"read_only": True},
                "data": {"people": [], "as_of": req.url.params["as_of"],
                         "source_coverage": {k: {"available": True}
                                             for k in ("birthday", "renewal", "followup")}},
            })

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "mock.json"
            path.write_text(json.dumps({
                "corp_id": "corp", "bot_id": "pilot",
                "bindings": [{"userid": "u", "operator_id": 1, "access_token": "mock"}],
            }))
            env = dict(WECOM_PILOT_ENABLED="true", WECOM_BOT_ID="pilot", WECOM_CORP_ID="corp",
                       WECOM_BOT_SECRET="mock", WECOM_BINDINGS_FILE=str(path),
                       WECOM_PLATFORM_URL="https://pilot.invalid/platform",
                       AGENT_CLIENT_ID="mock", AGENT_CLIENT_SECRET="mock")
            with (patch.dict(os.environ, env, clear=True),
                  patch.object(WsConnectionManager, "connect", connect),
                  patch.object(WsConnectionManager, "send_reply", send),
                  patch.object(httpx.Client, "send", platform)):
                task = asyncio.create_task(main())
                try:
                    await asyncio.wait_for(done.wait(), 5)
                finally:
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0][:2], ("mock-req", "aibot_respond_msg"))
        self.assertEqual(out[0][2]["id"], out[1][2]["id"])
        self.assertFalse(out[0][2]["finish"])
        self.assertIn("可见关爱清单", out[1][2]["content"])
