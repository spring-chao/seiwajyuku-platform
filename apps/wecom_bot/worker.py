"""One long-lived WeCom bot per process. No incoming HTTP listener or database."""
import asyncio
from collections import OrderedDict
from datetime import datetime, timedelta
import json
import logging
import os
from pathlib import Path
import re
from time import monotonic
from uuid import uuid4

import httpx

from . import actions
from .knowledge import lookup
from .dialog import NAME, Session, answer, care, label
from .platform import CST, Notice, Platform, Uncertain, load_bindings
from .schedules import ScheduleBook, local_time, owner_key

LOG = logging.getLogger("wecom.pilot")
UNAVAILABLE = "服务暂时不可用。如已提交确认，请先在平台核对结果，勿重复发起。"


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
    def __init__(self, bot_id, corp_id, bindings_path, client_id, secret, http, classifier=None,
                 *, action_secret="", book=None, push=False, clock=None, managed_knowledge=False, file_hosts=()):
        self.file_hosts = file_hosts if managed_knowledge else ()
        self.managed_knowledge = managed_knowledge
        self.bot_id, self.corp_id, self.path = bot_id, corp_id, bindings_path
        self.client_id, self.secret, self.http = client_id, secret, http
        self.classifier = classifier
        self.action_secret, self.book, self.push = action_secret, book, push
        self.clock = clock or (lambda: datetime.now(CST))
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
            api = Platform(self.http, binding, self.client_id, self.secret, session.sid, clock=self.clock)
            can_manage = api.verify()

            def check_binding():
                if load_bindings(self.path, self.bot_id, self.corp_id).get(uid) != binding:
                    raise Notice("绑定已改变，请在平台核对办理结果。")

            reply = None
            if text.strip().startswith("反馈问题"):
                question = text.strip()[4:].strip(" ：:")
                if not self.managed_knowledge or not can_manage:
                    reply = "当前未开通问题反馈。"
                elif not 4 <= len(question) <= 100 or re.search(r"(?:\d[\s-]*){7}|@|密码|验证码|密钥|令牌|备注", question):
                    reply = "请在「反馈问题」后另写通用问题，勿包含姓名、电话等个人资料。"
                else:
                    check_binding()
                    reply = api.feedback(question)
            if reply is None:
                catalog = None
                if self.managed_knowledge and not re.fullmatch(r"确认\s*\d{6}|取消", text.strip()):
                    try:
                        catalog = api.knowledge()
                    except httpx.HTTPError:
                        # Keep unrelated work available. Never fall back to internal content.
                        can_manage = False
                reply = lookup(text, can_manage, catalog)
                if self.managed_knowledge and can_manage and reply and "没有这项内容" in reply:
                    reply += "\n可发送「反馈问题」加通用问题，请勿包含个人信息。"
            if reply is None and (self.action_secret or self.book):
                reply = actions.handle(
                    api, session, text, now=self.clock(), secret=self.action_secret,
                    book=self.book, owner=owner_key(self.corp_id, self.bot_id, uid, binding.operator),
                    push=self.push, check_binding=check_binding,
                )
            if reply is None:
                previous_member = session.member
                reply = answer(api, session, text, self.classifier)
                if session.pending and session.member != previous_member:
                    session.pending = None
                    reply += "\n查询对象已切换，之前的确认码已失效。"
                if (self.action_secret or self.book) and text.strip() in ("帮助", "菜单"):
                    reply += "\n" + actions.GUIDE
            check_binding()
            return reply
        except Uncertain:
            self.sessions.pop(uid, None)
            return "原操作取消结果未核实，请先查看平台。"
        except Notice as error:
            self.sessions.pop(uid, None)
            return str(error)
        except Exception as error:
            self.sessions.pop(uid, None)
            LOG.warning("query failed (%s)", type(error).__name__)
            return UNAVAILABLE

    def _notification(self, binding, row):
        api = Platform(self.http, binding, self.client_id, self.secret, uuid4().hex, clock=self.clock)
        api.verify()
        if row["kind"] == "call":
            return "回访提醒\n" + label(api.member("summary", row["member_id"]))
        return ("每日运营简报\n" if row["kind"] == "daily" else "待办提醒\n") + care(api.today())

    async def dispatch(self, send):
        if not self.book or not self.push:
            return
        now = self.clock()
        bindings = load_bindings(self.path, self.bot_id, self.corp_id)
        owners = {owner_key(self.corp_id, self.bot_id, uid, b.operator): (uid, b)
                  for uid, b in bindings.items()}
        for row in self.book.due(now):
            if row["owner"] not in owners or now - local_time(row["at"]) >= timedelta(hours=1):
                self.book.claim(row, now, missed=True)
                continue
            uid, binding = owners[row["owner"]]
            async with self.locks[hash(uid) % len(self.locks)]:
                try:
                    message = await asyncio.to_thread(self._notification, binding, row)
                    if load_bindings(self.path, self.bot_id, self.corp_id).get(uid) != binding:
                        continue
                    if self.book.claim(row, self.clock()):
                        await send(uid, {"msgtype": "markdown", "markdown": {"content": message}})
                        self.book.delivered(row)
                except Exception as error:
                    LOG.warning("scheduled notification failed (%s)", type(error).__name__)

    async def handle(self, frame, send):
        body = frame.get("body")
        if not isinstance(body, dict) or body.get("chattype") != "single":
            return
        is_file = body.get("msgtype") == "file" and self.file_hosts
        if not is_file and body.get("msgtype") != "text":
            return
        sender, message = body.get("from"), body.get("file" if is_file else "text")
        if not isinstance(sender, dict) or not isinstance(message, dict):
            return
        if body.get("aibotid") != self.bot_id or sender.get("corpid", self.corp_id) != self.corp_id:
            return
        uid, mid = sender.get("userid"), body.get("msgid")
        text = "file" if is_file else message.get("content")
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
                if is_file:
                    from .files import receive
                    reply = await receive(self, uid, message)
                else:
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
    action_secret = required("WECOM_ACTION_SECRET") if os.getenv("WECOM_ACTIONS_ENABLED") == "true" else ""
    push = os.getenv("WECOM_PUSH_ENABLED") == "true"
    book = None
    if os.getenv("WECOM_SCHEDULE_FILE"):
        schedule_path = Path(required("WECOM_SCHEDULE_FILE"))
        if schedule_path.resolve() == path.resolve():
            raise SystemExit("提醒文件不能与绑定文件相同")
        book = ScheduleBook(schedule_path)
    if push and not book:
        raise SystemExit("主动推送需要配置提醒文件")
    client = WSClient(WSClientOptions(
        bot_id=bot_id, secret=required("WECOM_BOT_SECRET"), logger=SafeLogger(),
        max_reconnect_attempts=-1,
    ))
    with httpx.Client(base_url=base, trust_env=False, timeout=10) as http:
        worker = Worker(
            bot_id, corp_id, path, required("AGENT_CLIENT_ID"), required("AGENT_CLIENT_SECRET"),
            http, (lambda text: local_intent(model, text)) if model else None,
            action_secret=action_secret, book=book, push=push,
            managed_knowledge=os.getenv("WECOM_KNOWLEDGE_ENABLED") == "true",
            file_hosts=tuple(h.strip().lower() for h in os.getenv("WECOM_KNOWLEDGE_FILE_HOSTS", "").split(",") if h.strip()),
        )
        ready = asyncio.Event()

        @client.on("message.text")
        @client.on("message.file")
        async def on_text(frame):
            await worker.handle(frame, client.reply_stream)

        @client.on("error")
        def on_error(*args):
            LOG.error("WeCom connection error")

        @client.on("authenticated")
        def on_ready(*args):
            LOG.info("WeCom connected")
            ready.set()

        @client.on("disconnected")
        def on_disconnect(*args):
            ready.clear()

        try:
            await client.connect()
            if not push:
                await asyncio.Event().wait()
            while push:
                await ready.wait()
                try:
                    await worker.dispatch(client.send_message)
                except Exception as error:
                    LOG.warning("scheduler unavailable (%s)", type(error).__name__)
                await asyncio.sleep(30)
        finally:
            client.disconnect()


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    LOG.setLevel(logging.INFO)
    asyncio.run(main())
