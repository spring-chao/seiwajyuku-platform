"""Parse a closed set of commands. Model output is never routed into this module."""
from dataclasses import dataclass, field
from datetime import timedelta
import re
import secrets
from time import monotonic

from .dialog import NAME, READ_ONLY, SENSITIVE, label
from .platform import Notice, Uncertain
from .schedules import describe, local_time, stamp


GUIDE = (
    "可先查学长，再发「刚刚和他通了电话，明天上午十点再联系」或「记录电话未接通」。\n"
    "创建任务可发「明天上午十点回访张三学长，交给李四」或「给张三学长创建回访任务，明天十点」。\n"
    "定时安排可发「明天九点提醒我回访张三学长」「每天早上八点给我发运营简报」「我的提醒」。"
)
DAY = r"(?:今天|明天|后天|(?:这|本|下)周[一二三四五六日天])"
HOUR = r"(?:[0-9]{1,2}|[零一二两三四五六七八九十]{1,3})"
CLOCK = rf"(?P<part>凌晨|早上|上午|中午|下午|晚上)?(?P<h>{HOUR})(?:点(?P<half>半)?|:(?P<m>\d{{2}}))"
TIME = rf"(?P<day>{DAY})(?:{CLOCK})?"
PERSON = rf"(?:(?P<name>{NAME})学长|他|她|这位学长)"
RECORD = (
    rf"(?:帮我)?(?:记录一下|记录|记一下)?(?:刚刚|刚才|刚)?(?:和|给|跟)?(?:{PERSON})?"
    r"(?:打了|通了)?(?:个)?电话(?P<result>已接通|接通了|未接通|没人接|没接|已改约)?"
    rf"(?:约好)?(?:{TIME}(?:再联系|再聊|回访|再回访|继续跟进)?)?"
    r"(?:帮我记一下|帮我记录一下)?"
)
COMMAND = re.compile(r"回访任务|创建|新建|指派|交给|分配|提醒|简报|电话|通话|改到|改成|记一下|记录一下|确认|取消")
OUTCOME = {"CONNECTED": "已接通", "NO_ANSWER": "未接通", "RESCHEDULED": "已改约"}


@dataclass
class Pending:
    command: dict
    code: str = field(repr=False)
    proof: str | None = field(default=None, repr=False)
    expires: float = field(default_factory=lambda: monotonic() + 300)
    uncertain: bool = False


def _hour(value):
    if value.isdecimal():
        return int(value)
    if not re.fullmatch("零|[一二两三四五六七八九]|[一二]?十[一二三四五六七八九]?", value):
        raise Notice("请使用 24 小时制时间，例如 15:30。")
    digits = "零一二三四五六七八九"
    value = value.replace("两", "二")
    if "十" not in value:
        return digits.index(value)
    a, b = value.split("十")
    return digits.index(a or "一") * 10 + digits.index(b or "零")


def _time(group, now, *, daily=False, original=None):
    day = group.get("day")
    if original and not day:
        date = local_time(original)
    else:
        offset = {"今天": 0, "明天": 1, "后天": 2, None: 0}.get(day)
        if offset is None:
            offset = "一二三四五六日".index(day[-1].replace("天", "日")) - now.weekday()
            if day.startswith("下"):
                offset += 7
        date = now + timedelta(days=offset)
    h = _hour(group.get("h") or "9")
    m = 30 if group.get("half") else int(group.get("m") or 0)
    part = group.get("part")
    if h > 23 or m > 59 or (part and h > 12):
        raise Notice("时间无效，请使用 24 小时制，例如明天 15:30。")
    if part in ("下午", "晚上", "中午") and h < 12:
        h += 12
    if part == "凌晨" and h == 12:
        h = 0
    when = date.replace(hour=h, minute=m, second=0, microsecond=0)
    if daily and when <= now:
        when += timedelta(days=1)
    if when <= now:
        raise Notice("时间已过，请重新指定日期和时间。")
    return stamp(when)


def _member(api, session, name):
    if name and name not in ("这位", "该"):
        session.member, session.choices = None, ()
        matches = api.find(name)
        if len(matches) != 1:
            raise Notice("未找到唯一可见的学长。请先查询并选定学长，再用「他」办理。")
        session.member = int(matches[0]["member_id"])
    if not session.member:
        raise Notice("请先查到并选定一位学长。")
    return session.member


def parse_command(api, session, text, now):
    daily = re.fullmatch(rf"(?:以后)?每天{CLOCK}(?:给我)?(?:发|发送|推送)?(?:每日|运营|早间)?简报", text)
    if daily:
        return {"kind": "daily", "at": _time(daily.groupdict(), now, daily=True)}
    match = re.fullmatch(rf"{TIME}提醒我(?:查看)?(?:今日)?待办", text)
    if match:
        return {"kind": "todo", "at": _time(match.groupdict(), now)}
    match = re.fullmatch(rf"{TIME}提醒我(?:继续)?(?:跟进|回访|联系)(?:{PERSON})?", text)
    if match:
        return {"kind": "call", "at": _time(match.groupdict(), now),
                "member_id": _member(api, session, match["name"])}
    match = re.fullmatch(r"取消提醒#?([a-fA-F0-9]{8})", text)
    if match:
        return {"kind": "remove", "id": match[1].lower()}
    for form in (
        rf"(?:帮我)?(?:给|为)?{PERSON}(?:创建|新建|安排)(?:一个)?(?:电话)?回访任务{TIME}",
        rf"(?:帮我)?(?:创建|新建|安排)(?:一个)?(?:电话)?回访任务{PERSON}{TIME}",
        rf"{TIME}(?:电话)?回访{PERSON}",
    ):
        task = re.fullmatch(form + rf"(?:(?:交给|指派给|分配给)(?P<who>{NAME}))?", text)
        if task:
            who = task["who"]
            if who in ("我", "我自己", "自己"):
                who = None
            return {"kind": "invite" if who else "task", "assignee": who,
                    "member_id": _member(api, session, task["name"]),
                    "at": _time(task.groupdict(), now)}
    record = re.fullmatch(RECORD + r"(?:任务#(?P<task>\d{1,8}))?", text)
    if record:
        outcome = record["result"]
        if not outcome and "通了电话" not in text:
            raise Notice("请说明是否接通，例如「记录电话已接通，明天十点再联系」或「记录电话未接通」。")
        code = "NO_ANSWER" if outcome in ("没接", "未接通", "没人接") else "CONNECTED"
        if outcome == "已改约":
            if not record["day"]:
                raise Notice("请说明改约日期和时间。")
            code = "RESCHEDULED"
        return {"kind": "record", "member_id": _member(api, session, record["name"]),
                "task_id": int(record["task"]) if record["task"] else None,
                "outcome": code, "at": _time(record.groupdict(), now) if record["day"] else None}
    return None


def preview(api, command, book, owner, secret, push):
    kind = command["kind"]
    when = (command.get("at") or "").replace("T", " ")
    if kind in ("task", "invite", "record"):
        data = api.action(secret, "prepare", command)
        pending = Pending(command, data["code"], data["proof"])
        name = label(data)
        if kind == "record":
            action = f"记录电话回访 · 任务#{data['task_id']}\n{data['contact'][:16].replace('T', ' ')} · {OUTCOME[command['outcome']]}"
            previous = str(data["previous"] or "未设置").replace("T", " ")[:16]
            action += f"\n下次跟进 {previous}" + (f" → {when}" if when else "（保持不变）")
        elif kind == "invite":
            action = f"创建电话回访任务，邀请{command['assignee']}担当，待本人接受。\n邀请和任务截止 {when}"
        else:
            action = f"创建个人电话回访任务，截止 {when}"
        summary = name + "\n" + action
    else:
        if not book:
            raise Notice("定时安排尚未启用。")
        pending = Pending(command, f"{secrets.randbelow(1_000_000):06d}")
        if kind == "remove":
            target = next((r for r in book.active(owner) if r["id"] == command["id"]), None)
            if not target:
                raise Notice("未找到这项个人提醒。")
            summary = "取消 " + describe(target)
        elif kind == "daily":
            summary = f"每天 {when[11:]} 给本人发送运营简报，首次 {when}。已有每日简报将被替换。"
        elif kind == "call":
            summary = f"{when} 提醒本人回访 " + label(api.member("summary", command["member_id"]))
        else:
            summary = f"{when} 提醒本人查看今日待办"
        if not push and kind != "remove":
            summary += "\n离线演练，未开启企微推送。"
    return pending, f"待确认（北京时间）\n{summary}\n5 分钟内回复「确认 {pending.code}」或「取消」。"


def handle(api, session, raw, *, now, secret, book, owner, push, check_binding):
    text = re.sub(r"[\s，,。！!]", "", raw).replace("：", ":")
    if not text or len(raw) > 150:
        return None
    if text in ("办理帮助", "操作帮助"):
        return GUIDE
    if text in ("我的提醒", "查看提醒", "提醒列表"):
        if not book:
            return "定时安排尚未启用。"
        rows = book.active(owner)
        return "\n".join(map(describe, rows)) or "没有待执行的个人提醒。"
    pending = session.pending
    if text.startswith("确认") or text == "取消":
        if not pending or pending.expires <= monotonic():
            session.pending = None
            return "没有有效的待确认事项，请先核对平台记录再发起。"
        cancel = text == "取消"
        if not cancel and text != "确认" + pending.code:
            return "请回复本次预览里的完整确认码。"
        if cancel and pending.uncertain:
            return "上次结果尚未核实，请先按原确认码查询回执。"
        check_binding()
        cmd = pending.command
        if not pending.proof:
            if not cancel and cmd["kind"] == "call":
                api.member("summary", cmd["member_id"])
            check_binding()
            result = "已取消，本次未保存。" if cancel else book.apply(owner, cmd, now, push)
            session.pending = None
            return result
        decision = {"command": cmd, "code": pending.code, "proof": pending.proof}
        try:
            receipt = api.action(secret, "cancel" if cancel else "commit", decision)
        except Uncertain:
            if cancel:
                session.pending = None
                return "取消结果暂未核实，当前预览已失效，请到平台核对。"
            pending.uncertain = True
            return "结果暂未核实，勿重新发起。可在有效期内再次回复原确认码重试，或在平台核对。"
        session.pending = None
        if cancel:
            return "已取消，本次未保存。"
        prefix = "原回执" if receipt["replayed"] else "办理成功"
        detail = f"任务#{receipt['task_id']}"
        if "record_id" in receipt:
            detail += f" · 跟进记录#{receipt['record_id']}"
        elif receipt["invitation_pending"]:
            detail += " · 已创建服务邀请，待本人接受"
        return f"{prefix} · {detail}"
    if SENSITIVE.search(text) and not re.fullmatch(r"取消提醒#?[a-fA-F0-9]{8}", text):
        return None
    if text.startswith(("改到", "改成")):
        if not pending or pending.expires <= monotonic() or pending.command["kind"] == "remove":
            return "请先发起一项带时间的操作。"
        change = re.fullmatch(TIME, text[2:]) or re.fullmatch(CLOCK, text[2:])
        if not change:
            return "请说明新时间，例如「改到明天下午三点」。"
        daily = pending.command["kind"] == "daily"
        cmd = {**pending.command, "at": _time(change.groupdict(), now, daily=daily,
                                              original=None if daily else pending.command.get("at"))}
    else:
        cmd = parse_command(api, session, text, now)
        if cmd is None:
            if COMMAND.search(text) and "今日简报" not in text and "上次电话" not in text:
                return "未识别为可办理的指令，请回复「办理帮助」查看示例。"
            return None
    if pending and pending.uncertain:
        return "上次结果未核实，请先核对原回执。"
    if pending and pending.proof and pending.expires > monotonic():
        check_binding()
        api.action(secret, "cancel", {"command": pending.command, "proof": pending.proof, "code": pending.code})
    session.pending = None
    if cmd["kind"] in ("task", "invite", "record") and not secret:
        return READ_ONLY
    session.pending, message = preview(api, cmd, book, owner, secret, push)
    session.expires = monotonic() + 600
    return message
