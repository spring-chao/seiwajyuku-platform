"""Short-lived member selection and optional confirmation. No chat history."""
from dataclasses import dataclass, field
from datetime import datetime
import re
from time import monotonic
from uuid import uuid4
from typing import TYPE_CHECKING

from .platform import CST

if TYPE_CHECKING:
    from .actions import Pending


HELP = (
    "我能查询授权范围内的学长信息。试试「今日待办」「今天谁过生日」「查一下张三学长」。"
    "查到后可追问「他最近参加了哪些学习」「续费情况」「上次跟进」「准备话术」。"
    "回复「知识库」查看服务指南，回复「清空」结束本次查询。"
)
READ_ONLY = "当前只开放查询和话术草拟，没有写入记录、设置提醒或发送通知。"
SOURCE = {"renewal": "续费", "followup": "跟进", "birthday": "生日"}
STATUS = {
    "PENDING_FIRST_CONTACT": "待首次联系", "CONTACTED_WAITING_REPLY": "待回复",
    "IN_COMMUNICATION": "沟通中", "RENEWED": "已续费", "NOT_RENEWING": "不续费",
    "DEFERRED": "延期", "EXITED": "已退出",
}
NAME = r"[\u3400-\u9fff·]{1,12}"
SENSITIVE = re.compile(r"\d(?:\D{0,3}\d){6}|@|https?://|密码|令牌|密钥|手机号|联系方式|备注|金额", re.I)
WRITE = re.compile(r"帮我记|记一下|记录一下|添加|新增|创建|安排|分配|指派|通知|提醒|保存|删除|修改|群发|发给|转发|导出|更新|提交|确认|写入|发送")


@dataclass
class Session:
    sid: str = field(default_factory=lambda: uuid4().hex)
    expires: float = field(default_factory=lambda: monotonic() + 600)
    member: int | None = None
    choices: tuple[int, ...] = ()
    intent: str = "summary"
    pending: "Pending | None" = field(default=None, repr=False)


def clean(value):
    text = str(value or "")
    if SENSITIVE.search(text) and not re.fullmatch(r"\d{4}-\d\d-\d\d", text):
        return "（已隐藏）"
    return re.sub(r"[^\w·（）() /年月日\-]", "", text)[:38]


def date_text(value):
    if not value:
        return "日期未登记"
    dt = datetime.fromisoformat(str(value))
    return (dt.astimezone(CST) if dt.tzinfo else dt).date().isoformat()


def label(row):
    return " · ".join(dict.fromkeys(
        clean(row.get(key)) for key in ("name", "org_name", "class_name", "group_name")
        if row.get(key)
    ))


def care(data, birthday=False):
    today, coverage = data["as_of"], data["source_coverage"]
    lines = []
    if birthday:
        if not coverage["birthday"]["available"]:
            return "生日关怀数据不可用或无权限，无法确认今天的名单。"
        members = {
            p["member_id"]: (p["member_name"], "待关怀")
            for p in data["people"]
            if any(a["source"] == "BIRTHDAY" and a["due_date"] == today for a in p["actions"])
        }
        for item in data["completed_today"]:
            if item["source"] == "BIRTHDAY" and item["due_date"] == today:
                members[item["member_id"]] = (item["member_name"], "已关怀")
        lines = [f"{clean(name)} · {status}" for name, status in members.values()]
        heading = f"{today} 生日关怀清单 · {len(lines)} 位"
    else:
        for p in data["people"]:
            tags = dict.fromkeys(SOURCE[a["source"].lower()] for a in p["actions"])
            lines.append(f"{clean(p['member_name'])} · " + ("逾期 · " if p["has_overdue"] else "")
                         + "、".join(tags))
        heading = f"{today} 可见关爱清单（含近期事项）· {len(lines)} 位"
        missing = [v for k, v in SOURCE.items() if not coverage[k]["available"]]
        if missing:
            heading += "\n未覆盖" + "、".join(missing) + "，请以平台可见范围为准。"
    if len(lines) > 8:
        lines = lines[:8] + ["仅列前 8 位，更多请查看运营平台。"]
    return "\n".join([heading, *lines])


def detail(api, member, intent):
    data = api.member("summary" if intent == "script" else intent, member)
    if intent == "summary":
        return f"{label(data)}\n入塾日期 {date_text(data.get('join_date'))}\n可继续问学习、续费或跟进情况。"
    if intent == "script":
        return (f"{label(data)} · 电话开场白草稿，未发送\n"
                "学长您好！最近学习和实践中，有没有特别想和大家交流的问题？"
                "我们接下来组织学习时，您希望重点聊哪些内容？")
    if intent == "learning":
        events = [e for e in data["events"] if e["event_type"] in ("ATTENDANCE", "LEARNING_ACTIVITY")]
        rows = [f"{date_text(e['occurred_at'])} · {clean(e['title'])} · {clean(e.get('status'))}"
                for e in events[:5]]
        return label(data["member"]) + "\n最近可见的学习与签到记录\n" + (
            "\n".join(rows) or "可见时间线中未找到相关记录。"
        )
    if intent == "renewal":
        rows = [f"{clean(c['due_month'])} 月 · {STATUS.get(c['status'], '状态待核实')}"
                for c in (item["cycle"] for item in data["cycles"][:5])]
        who = label(data["cycles"][0]["member"]) if rows else label(api.member("summary", member))
        return f"{who} · {data['year']} 年续费\n" + ("\n".join(rows) or "未查到可见的续费周期。")
    rows = data["records"]
    header = label(data["member"]) + "\n"
    if not rows:
        return header + "没有可见的跟进记录。"
    last = rows[0]
    channel = {"PHONE": "电话", "WECHAT": "微信", "VISIT": "走访",
               "MEETING": "会谈", "COURSE": "课程"}.get(last["channel"], "其他")
    return header + f"最近一次跟进 {date_text(last['contacted_at'])} · {channel}"


def parse(text):
    text = re.sub(r"[\s，。？！?!：:]", "", text)
    text = re.sub(r"^(?:小塾)?(?:麻烦|请)?(?:帮我|给我)?", "", text)
    if "生日" in text:
        return ("birthday", "") if "今天" in text or "今日" in text or text == "生日" else None
    if re.search(r"待办|今日行动|今天.*(事情|处理|要做|关爱|联系)|今日.*(关爱|任务)|今日简报", text):
        return "today", ""
    if re.search("怎么跟.+学长聊|怎么和.+学长聊", text):
        text = re.sub("^怎么[跟和]", "", text) + "话术"
    intent = next((k for k, v in (
        ("script", "话术|开场白|怎么聊"), ("renewal", "续费"),
        ("learning", "学习|签到|出勤|参加|活动"), ("followup", "跟进|回访|联系"),
    ) if re.search(v, text)), "summary")
    prefix = r"^(?:查一下|查查|查询|查|看看|看一下|了解一下|找一下|找)"
    rest = re.sub(prefix, "", text)
    if intent == "script":
        rest = re.sub(r"^(?:为|给|和|跟|准备一下和|准备和|写一段给)", "", rest)
    name = re.split(r"学长|的|最近|上次|上一次|今年|参加|续费|学习|跟进|回访|签到|出勤|资料|档案", rest, 1)[0]
    if name in ("他", "她", "这位", "这名", "这位学长", "该", "TA", "ta"):
        name = ""
    if intent == "script" and "学长" not in rest and re.match("准备|写|拟|生成|沟通|怎么", rest):
        name = ""
    if intent == "summary" and text == rest and not re.search("学长|资料|档案", text):
        return None
    if name and not re.fullmatch(NAME, name):
        return None
    return intent, name


def answer(api, session, text, classifier=None):
    text = text.strip()
    if not text or len(text) > 150 or SENSITIVE.search(text):
        return "请用简短问题或学长姓名查询，不要发送电话、密码或敏感备注。"
    if WRITE.search(text):
        return READ_ONLY
    if text in ("帮助", "你好", "菜单", "小塾"):
        return HELP
    choice = re.fullmatch(r"第?([1-5一二三四五])(?:个|位)?", text)
    if choice:
        index = "12345一二三四五".index(choice[1]) % 5
        if index >= len(session.choices):
            return "没有对应的候选人，请重新查询姓名。"
        member, intent = session.choices[index], session.intent
    else:
        parsed = parse(text)
        if parsed is None and classifier:
            parsed = classifier(text)
        if not parsed:
            return HELP
        intent, name = parsed
        if intent in ("today", "birthday"):
            session.member, session.choices = None, ()
            return care(api.today(), intent == "birthday")
        member = session.member
        if name:
            session.member, session.choices = None, ()
            matches = api.find(name)
            if not matches:
                return "当前可见范围未查到匹配学长，请核对姓名。"
            if len(matches) > 5:
                return "匹配人数较多，请提供更完整的姓名。"
            if len(matches) > 1:
                if len({label(row) for row in matches}) != len(matches):
                    return "同名学长的可见信息相同，请先在运营平台核对身份。"
                session.choices = tuple(int(r["member_id"]) for r in matches)
                session.intent = intent
                session.expires = monotonic() + 600
                return "请回复序号选择学长\n" + "\n".join(
                    f"{i}. {label(row)}" for i, row in enumerate(matches, 1)
                )
            member = int(matches[0]["member_id"])
        if member is None:
            return "请先提供学长姓名，或回复上条候选名单中的序号。"
    result = detail(api, member, intent)
    session.member, session.choices = member, ()
    session.expires = monotonic() + 600
    return result
