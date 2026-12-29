import asyncio
import os
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from . import cloud
from .staff import StaffRelay


class CloudWorkerTests(IsolatedAsyncioTestCase):
    async def test_private_business_questions_precede_public_knowledge(self):
        key = Ed25519PrivateKey.generate()
        relay = StaffRelay(key.private_bytes_raw().hex(), "demo", None, operations=True)
        worker = cloud.worker.Worker("demo", "", None, "", "", None, knowledge_only=True, relay=relay)
        with patch.object(relay, "signed_post", return_value={"text": "查询结果"}) as post:
            for q in ("今天生日有哪些", "今天谁过生日", "帮我查一下昆山分中心在册多少人",
                      "入塾申请统计", "跟进任务统计"):
                self.assertEqual(worker.query("demo", q + "？"), "查询结果")
                post.assert_called_once_with("demo", "/api/v1/wecom/staff/operations",
                                             action="staff_operation", text="业务查询 " + q)
                post.reset_mock()
            for q in ("入塾申请需要哪些资料", "帮我写生日祝福", "知识库"):
                self.assertIsNone(relay.answer("demo", q))
            post.assert_not_called()
            relay.answer("demo", "自动初审入塾申请")
            self.assertEqual(post.call_args.kwargs["text"], "自动初审入塾申请")

    async def test_pairing_words_stay_in_private_relay(self):
        key = Ed25519PrivateKey.generate()
        relay = StaffRelay(key.private_bytes_raw().hex(), "demo", None, operations=True)
        with patch.object(relay, "request", return_value={"state": "pair", "code": "ABCDEFGH2345"}) as pair:
            for q in ("绑定", "配对码", "获取配对码", "12位配对码怎么获取？", "请发我一个配对码", "重新获取绑定码"):
                reply = relay.answer("demo", q)
                self.assertIn("ABCDEFGH2345", reply)
                self.assertIn("5 分钟", reply)
                pair.assert_called_once_with("demo", "pair")
                pair.reset_mock()
            for q in ("不要绑定", "配对码ABCDEFGH2345", "解绑", "别给我配对码", "配对码能转发吗"):
                self.assertIsNone(relay.answer("demo", q))
            pair.assert_not_called()
            pair.return_value = {"state": "bound"}
            self.assertIn("无需配对码", relay.answer("demo", "配对码"))

    async def test_health_is_not_a_bot_endpoint(self):
        ready = asyncio.Event()
        async with await asyncio.start_server(
            lambda r, w: cloud.health(r, w, ready), "127.0.0.1", 0
        ) as server:
            port = server.sockets[0].getsockname()[1]
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False) as client:
                self.assertEqual((await client.get("/health/live")).status_code, 200)
                self.assertEqual((await client.get("/health/ready")).status_code, 503)
                ready.set()
                res = await client.get("/health/ready")
                self.assertEqual((res.status_code, res.content), (200, b""))
                self.assertEqual((await client.post("/health/ready")).status_code, 404)
                self.assertEqual((await client.get("/env")).status_code, 404)

    async def test_pairing_status_checks_live_identity_without_rotating_code(self):
        key = Ed25519PrivateKey.generate()
        relay = StaffRelay(key.private_bytes_raw().hex(), "demo", None, operations=True)
        with patch.object(relay, "signed_post", return_value={"text": "办理帮助"}) as post:
            self.assertIn("已绑定企微助手", relay.answer("demo", "绑定成功了吗？"))
            post.assert_called_once_with("demo", "/api/v1/wecom/staff/operations",
                                         action="staff_operation", text="办理帮助")

    async def test_standby_never_starts_bot(self):
        called = asyncio.Event()
        async def probe():
            called.set()
        with (patch.dict(os.environ, {"WECOM_CLOUD_MODE": "standby"}, clear=True),
              patch.object(cloud, "probe", probe), patch.object(cloud.worker, "main") as bot,
              patch.object(asyncio, "start_server", AsyncMock(return_value=AsyncMock()))):
            task = asyncio.create_task(cloud.serve())
            try:
                await asyncio.wait_for(called.wait(), 3)
                bot.assert_not_called()
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task

    async def test_active_requires_signed_relay(self):
        with patch.dict(os.environ, {"WECOM_CLOUD_MODE": "active"}, clear=True):
            with self.assertRaises(ValueError):
                await cloud.serve()

    async def test_denied_pairing_hint_and_private_introduction(self):
        key = Ed25519PrivateKey.generate()
        transport = httpx.MockTransport(lambda req: httpx.Response(403))
        with httpx.Client(transport=transport, base_url="https://offline.invalid") as http:
            relay = StaffRelay(key.private_bytes_raw().hex(), "demo", http, operations=True)
            worker = cloud.worker.Worker("demo", "", None, "", "", http, knowledge_only=True, relay=relay)
            self.assertIn("绑定企微助手", worker.query("demo", "测试通知"))
            self.assertIn("未能核验", worker.query("demo", "绑定成功了吗"))
            self.assertIn("我是小塾", worker.query("demo", "你好，介绍一下自己"))
            self.assertIn("办理帮助", worker.query("demo", "介绍一下自己"))
