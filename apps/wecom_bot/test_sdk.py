"""Run from apps: python -m unittest wecom_bot.test_sdk. No external network."""
import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx
from aibot import WsConnectionManager

from .worker import main


class WeComSmokeTest(IsolatedAsyncioTestCase):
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
