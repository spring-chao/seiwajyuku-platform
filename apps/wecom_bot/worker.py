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
from .knowledge import conversational, lookup
from .consult import ApplicationCode, consult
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
                 *, action_secret="", book=None, push=False, clock=None, managed_knowledge=False, file_hosts=(),
                 knowledge_only=False, relay=None):
        self.knowledge_only = knowledge_only
        self.relay = relay
        self.topics = {}
        self.dialogs = {}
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

    def public_answer(self, text, uid):
        previous, until = self.topics.pop(uid, ("", 0))
        if until > monotonic():
            follow = re.sub(r"^(那|如果|要是)|[呢？?呀啊。]", "", text)
            if previous == "签到" and re.fullmatch(r"(失败|没成功|没签上|漏签)(怎么办|咋办)?", follow):
                text = "签到失败怎么办"
            elif previous == "学分" and re.fullmatch(r"(没到账|没加上|没记上)(怎么办|咋办)?", follow):
                text = "学分没到账怎么办"
            elif previous == "入塾" and re.fullmatch(r"(需要|要)?(准备|带)(什么|啥|哪些)(资料|材料)?", follow):
                text = "入塾需要准备哪些资料"
        if re.search(r"查号|号码|查电话|手机号|的电话|联系方式|确认查号", text):
            return "完整号码仅供已核验身份的在岗专职人员私聊查询。"
        if re.search(r"下载|班会流程|PPT", text, re.I):
            return "请在小程序「问小塾」中输入班级、学年和第几个月，绑定学长身份后可跨班下载审核通过的资料。"
        if text in ("帮助", "菜单", "你好", "清空", "介绍一下自己", "你好，介绍一下自己", "你是谁"):
            self.dialogs.pop(uid, None)
            intro = "我是小塾。发「知识库」浏览分类，或问「学分怎么算」「入塾流程」。专职人员请发「绑定」。"
            if getattr(self.relay, "operations", False):
                intro += "已绑定的专职人员可发「业务查询」查生日、人数和待办，或发「办理帮助」查看调班、回访和初审用法。"
                if getattr(self.relay, "digest", None):
                    intro += "发送「订阅每日提醒」查看本人工作提醒用法。"
            return intro
        response = self.http.get("/api/v1/knowledge/public", follow_redirects=False)
        if response.status_code != 200:
            return "暂时无法读取最新知识库，请稍后再试。"
        catalog = response.json()["data"]
        if catalog.get("version") != 1 or not isinstance(catalog.get("entries"), list):
            return UNAVAILABLE
        reply = consult(self, uid, text, catalog) or lookup(text, False, catalog) or conversational(text, catalog)
        if reply and not re.search(r"(?:\d[ ()-]*){7}", reply):
            topic = re.search(r"签到|学分|入塾", text)
            if topic:
                if len(self.topics) >= 2048:
                    self.topics.pop(next(iter(self.topics)))
                self.topics[uid] = (topic[0], monotonic() + 600)
            return reply
        return "暂未找到相关公开指南。可发送「知识库」查看分类。"

    def query(self, uid, text):
        try:
            if text.strip() in ("清空对话", "清空查询", "清空"):
                self.dialogs.pop(uid, None)
                self.topics.pop(uid, None)
            if self.knowledge_only and self.relay:
                answer_text = self.relay.answer(uid, text.strip())
                if answer_text is not None:
                    return answer_text
            users = load_bindings(self.path, self.bot_id, self.corp_id) if self.path else {}
            binding = users.get(uid)
            if self.knowledge_only and not binding:
                return self.public_answer(text.strip(), uid)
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
                if self.knowledge_only:
                    return self.public_answer(text.strip(), uid)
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

    async def dispatch_digest(self, send, ready):
        digest = self.relay.digest
        now = self.clock()
        if now.hour != 9 or now.minute >= 5 or not ready.is_set():
            return
        for uid in list(digest.subscriptions):
            async with self.locks[hash(uid) % len(self.locks)]:
                try:
                    if not ready.is_set():
                        return
                    text = await asyncio.to_thread(digest.claim, uid)
                    at = self.clock()
                    if text and ready.is_set() and at.date() == now.date() and at.hour == 9 and at.minute < 5:
                        await send(uid, {"msgtype": "markdown", "markdown": {"content": text}})
                except Exception as error:
                    LOG.warning("private digest unavailable (%s)", type(error).__name__)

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
        is_file = body.get("msgtype") == "file" and (self.file_hosts or self.knowledge_only)
        if not is_file and body.get("msgtype") != "text":
            return
        sender, message = body.get("from"), body.get("file" if is_file else "text")
        if not isinstance(sender, dict) or not isinstance(message, dict):
            return
        if body.get("aibotid") != self.bot_id or (self.corp_id and sender.get("corpid", self.corp_id) != self.corp_id):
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
                if is_file and not self.file_hosts:
                    reply = "企微文件归档尚未开通。请在运营后台的知识库管理中心上传资料。"
                elif is_file:
                    from .files import receive
                    reply = await receive(self, uid, message)
                else:
                    reply = await asyncio.to_thread(self.query, uid, text)
                if isinstance(reply, ApplicationCode):
                    await send(frame, stream, str(reply), True, msg_item=reply.items)
                else:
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


async def main(*, connection_ready=None):
    if os.getenv("WECOM_PILOT_ENABLED") != "true":
        raise SystemExit("企微试点未启用")
    from aibot import WSClient, WSClientOptions

    bot_id = required("WECOM_BOT_ID")
    staff_mode = os.getenv("WECOM_SIGNED_STAFF_MODE") == "true"
    daily = os.getenv("WECOM_STAFF_DAILY_ENABLED") == "true"
    if daily and not staff_mode:
        raise SystemExit("本人提醒需要已登记签名的专职私聊模式")
    knowledge_only = os.getenv("WECOM_KNOWLEDGE_ONLY") == "true"
    if staff_mode:
        if knowledge_only or not os.getenv("WECOM_SIGNING_KEY") or os.getenv("WECOM_BINDINGS_FILE"):
            raise SystemExit("专职私聊模式需要独立的已登记签名通道")
        # Use the public knowledge fallback and never start the development Agent client.
        knowledge_only = True
    public_only = knowledge_only and not os.getenv("WECOM_BINDINGS_FILE")
    corp_id = "" if public_only else required("WECOM_CORP_ID")
    base = httpx.URL(required("WECOM_PLATFORM_URL"))
    if base.scheme != "https" or not base.host or base.userinfo or base.query or base.fragment:
        raise SystemExit("运营平台需使用可信 HTTPS 地址")
    path = None if public_only else Path(required("WECOM_BINDINGS_FILE"))
    try:
        if path:
            load_bindings(path, bot_id, corp_id)
    except Exception:
        raise SystemExit("绑定文件不可用，请核对企业、机器人及人员绑定。") from None
    if knowledge_only and (os.getenv("WECOM_ACTIONS_ENABLED") == "true" or
                           os.getenv("WECOM_PUSH_ENABLED") == "true" or os.getenv("WECOM_SCHEDULE_FILE")):
        raise SystemExit("知识问答模式不允许办理、推送或订阅")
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
        relay = None
        if knowledge_only and os.getenv("WECOM_SIGNING_KEY"):
            from .staff import StaffRelay
            relay = StaffRelay(os.environ.pop("WECOM_SIGNING_KEY"), bot_id, http, operations=staff_mode)
        worker = Worker(
            bot_id, corp_id, path, "" if knowledge_only else required("AGENT_CLIENT_ID"),
            "" if knowledge_only else required("AGENT_CLIENT_SECRET"),
            http, (lambda text: local_intent(model, text)) if model else None,
            action_secret=action_secret, book=book, push=push,
            knowledge_only=knowledge_only, relay=relay,
            managed_knowledge=knowledge_only or os.getenv("WECOM_KNOWLEDGE_ENABLED") == "true",
            file_hosts=() if public_only else tuple(h.strip().lower() for h in os.getenv("WECOM_KNOWLEDGE_FILE_HOSTS", "").split(",") if h.strip()),
        )
        ready = connection_ready if connection_ready is not None else asyncio.Event()
        if daily:
            from .staff import DailyDigest
            relay.digest = DailyDigest(relay, worker.clock)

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
            LOG.info("WeCom disconnected")

        try:
            await client.connect()
            while daily:
                await ready.wait()
                await worker.dispatch_digest(client.send_message, ready)
                await asyncio.sleep(20)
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
