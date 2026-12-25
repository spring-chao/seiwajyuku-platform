"""One long-lived WeCom bot per process. No incoming HTTP listener or database."""
import asyncio
from collections import OrderedDict
import json
import logging
import os
from pathlib import Path
import re
from time import monotonic
from uuid import uuid4

import httpx

from .dialog import NAME, Session, answer
from .platform import Notice, Platform, load_bindings

LOG = logging.getLogger("wecom.pilot")
UNAVAILABLE = "查询暂时不可用，请稍后再试。未执行任何业务变更。"


def local_intent(model, text):
    # Optional on-device inference only. Never send an API response, token or history.
    prompt = (
        "只分类只读查询。返回 JSON 对象，只有 intent 和 name 两个字符串字段。"
        "intent 只能为 today 今日关爱、birthday 今日生日、summary 学长档案、"
        "learning 学习签到、renewal 今年续费、followup 跟进、script 沟通话术、unknown 其他。"
        "name 必须是原文中的姓名，不含学长称谓。未提姓名则填空字符串。"
        "涉及办理、修改、提醒、汇总导出或无关请求，选 unknown。"
    )
    with httpx.Client(base_url="http://127.0.0.1:11434", trust_env=False, timeout=8) as llm:
        res = llm.post("/api/chat", json={
            "model": model, "stream": False, "format": "json",
            "messages": [{"role": "system", "content": prompt}, {"role": "user", "content": text}],
        })
        res.raise_for_status()
        data = json.loads(res.json()["message"]["content"])
    if not isinstance(data, dict) or set(data) != {"intent", "name"}:
        return None
    intent, name = data["intent"], data["name"]
    if intent not in ("summary", "today", "birthday", "learning", "renewal", "followup", "script"):
        return None
    if not isinstance(name, str) or (name and (name not in text or not re.fullmatch(NAME, name))):
        return None
    if not name and intent not in ("today", "birthday") and not re.search("他|她|这位", text):
        return None
    return intent, name


class Worker:
    def __init__(self, bot_id, corp_id, bindings_path, client_id, secret, http, classifier=None):
        self.bot_id, self.corp_id, self.path = bot_id, corp_id, bindings_path
        self.client_id, self.secret, self.http = client_id, secret, http
        self.classifier = classifier
        self.sessions = {}
        self.seen = OrderedDict()
        self.locks = [asyncio.Lock() for _ in range(32)]

    def query(self, uid, text):
        try:
            users = load_bindings(self.path, self.bot_id, self.corp_id)
            binding = users.get(uid)
            cached = self.sessions.get(uid)
            if not binding or text.strip() == "清空":
                self.sessions.pop(uid, None)
                return "已清空对话上下文。" if binding else "尚未绑定运营账号，请联系管理员。"
            if not cached or cached[0] != binding.operator or cached[1].expires <= monotonic():
                self.sessions[uid] = (binding.operator, Session())
            session = self.sessions[uid][1]
            api = Platform(self.http, binding, self.client_id, self.secret, session.sid)
            api.verify()
            reply = answer(api, session, text, self.classifier)
            if load_bindings(self.path, self.bot_id, self.corp_id).get(uid) != binding:
                raise Notice("绑定已改变，请重新查询。")
            return reply
        except Notice as error:
            self.sessions.pop(uid, None)
            return str(error)
        except Exception as error:
            self.sessions.pop(uid, None)
            LOG.warning("query failed (%s)", type(error).__name__)
            return UNAVAILABLE

    async def handle(self, frame, send):
        body = frame.get("body")
        if not isinstance(body, dict) or body.get("msgtype") != "text" or body.get("chattype") != "single":
            return
        sender, message = body.get("from"), body.get("text")
        if not isinstance(sender, dict) or not isinstance(message, dict):
            return
        if body.get("aibotid") != self.bot_id or sender.get("corpid", self.corp_id) != self.corp_id:
            return
        uid, mid, text = sender.get("userid"), body.get("msgid"), message.get("content")
        if not all(isinstance(v, str) and v.strip() for v in (uid, mid, text)):
            return
        now = monotonic()
        while self.seen and next(iter(self.seen.values())) <= now:
            self.seen.popitem(last=False)
        key = (uid, mid)
        if key in self.seen:
            return
        self.seen[key] = now + 600
        if len(self.seen) > 4096:
            self.seen.popitem(last=False)
        stream = uuid4().hex
        async with self.locks[hash(uid) % len(self.locks)]:
            try:
                await send(frame, stream, "正在核对…", False)
                reply = await asyncio.to_thread(self.query, uid, text)
                await send(frame, stream, reply, True)
            except Exception as error:
                LOG.warning("reply failed (%s)", type(error).__name__)


class SafeLogger:
    # SDK debug/warn messages can contain whole frames.
    def debug(self, *args, **kwargs):
        pass

    info = debug

    def warn(self, *args, **kwargs):
        LOG.warning("WeCom connection warning")

    warning = error = warn


def required(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"missing {name}")
    return value


async def main():
    if os.getenv("WECOM_PILOT_ENABLED") != "true":
        raise SystemExit("企微试点未启用")
    from aibot import WSClient, WSClientOptions

    bot_id, corp_id = required("WECOM_BOT_ID"), required("WECOM_CORP_ID")
    base = httpx.URL(required("WECOM_PLATFORM_URL"))
    if base.scheme != "https" or not base.host or base.userinfo or base.query or base.fragment:
        raise SystemExit("运营平台需使用可信 HTTPS 地址")
    path = Path(required("WECOM_BINDINGS_FILE"))
    try:
        load_bindings(path, bot_id, corp_id)
    except Exception:
        raise SystemExit("绑定文件不可用，请核对企业、机器人及人员绑定。") from None
    model = os.getenv("WECOM_LOCAL_MODEL")
    client = WSClient(WSClientOptions(
        bot_id=bot_id, secret=required("WECOM_BOT_SECRET"), logger=SafeLogger(),
        max_reconnect_attempts=-1,
    ))
    with httpx.Client(base_url=base, trust_env=False, timeout=10) as http:
        worker = Worker(
            bot_id, corp_id, path, required("AGENT_CLIENT_ID"), required("AGENT_CLIENT_SECRET"),
            http, (lambda text: local_intent(model, text)) if model else None,
        )

        @client.on("message.text")
        async def on_text(frame):
            await worker.handle(frame, client.reply_stream)

        @client.on("error")
        def on_error(*args):
            LOG.error("WeCom connection error")

        @client.on("authenticated")
        def on_ready(*args):
            LOG.info("WeCom connected")

        try:
            await client.connect()
            await asyncio.Event().wait()
        finally:
            client.disconnect()


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    LOG.setLevel(logging.INFO)
    asyncio.run(main())
