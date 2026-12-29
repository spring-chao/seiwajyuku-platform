"""Read-only private replies. No model, free SQL, or fallback to a wider scope."""
import calendar
from collections import Counter
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
import re

from app.core.business_time import BUSINESS_TIMEZONE
from app.core.security import create_token, decode_token
from app.db import transaction
from app.services import enrollment, followups, members, monthly_core_export, plans
from app.services.audit import write_audit
from app.services.assistant_new_members import count_new_members
from app.services.assistant_reading_exceptions import reading_exceptions

HELP = ("试试「昆山分中心在册多少人」，再问「其中本月新增多少人」「帮我列出学习异常人员」。"
        "也可以问「昆山分中心运营简报」「今日待办」「今天谁过生日」「入塾申请统计」「跟进任务统计」。"
        "仅查授权范围，查询条件保留 10 分钟，发「清空查询」可重置。")
RESET = "请先说明查询范围，例如「昆山分中心在册多少人」，再继续追问。"
PAGE_SIZE = 12
SESSION = "xiaoshu-wecom-query"
UNKNOWN = "未能在授权范围内唯一匹配组织，请核对分中心或班级全名。"
UNITS = {"shuku_org_unit_id": {"ROOT"}, "management_org_unit_id": members.MEMBER_MANAGEMENT_UNIT_TYPES,
         "class_org_unit_id": members.MEMBER_CLASS_UNIT_TYPES, "group_org_unit_id": {"GROUP"}}
ORG = r"(?P<org>[\u3400-\u9fffA-Za-z0-9·-]{1,40}?(?:分中心|指导团|塾|班|组))?的?"
WHEN = r"今天|今日|明天|明日|后天|这周|本周|下周|本月|这个月|上月|上个月"
BIRTHDAY = re.compile(
    rf"(?P<before>{WHEN})?" + ORG + rf"(?P<after>{WHEN})?"
    r"(?:是|有)?(?:谁|哪些|哪几位|多少|几)?(?:位|个|名)?(?:人|学长|学员|同学)?(?:的|过)?"
    r"(?:生日|寿星)(?:名单|有谁|是谁|有哪些|都有谁|都有哪几位|有?多少人|有?几人|有?几位|的学长有哪些)?"
    r"(?:学长|学员|同学)?"
)
ROSTER = re.compile(
    ORG + r"(?:目前|现在|当前)?(?:一共|总共|共有|共)?(?:有)?"
    r"(?P<active>在册|在籍)?(?:学长|学员|学员总数)?(?:人数|总人数|人数统计|"
    r"(?:一共|总共|共有|共)?(?:有|是)?(?:多少|几)(?:位|名|个)?(?:在册|在籍)?(?:人|学长|学员)?)"
)


def _unit(actor, label, org_id, categories, *, reading=False):
    catalog = members.list_member_org_catalog(actor)
    # A center-only grant may omit the parent shuku from the hierarchical picker.
    matches = {(key, str(item["id"]), item["name"]) for item in catalog["units"]
               if (re.sub(r"\s+", "", item["name"]) == label if label else str(item["id"]) == org_id)
               for key in categories if item["unit_type"] in UNITS[key]}
    if reading and ((label and label.endswith(("分中心", "指导团"))) or (not label and not matches)):
        # The report also permits querying a center from a class-only grant.
        for center in monthly_core_export.export_options(actor)["centers"]:
            if (re.sub(r"\s+", "", center["name"]) == label if label else str(center["id"]) == org_id):
                matches.add(("management_org_unit_id", str(center["id"]), center["name"]))
    return next(iter(matches)) if len(matches) == 1 else None


def _period(today, when):
    if when in ("本周", "这周", "下周"):
        start = today - timedelta(days=today.weekday()) + timedelta(weeks=int(when == "下周"))
        return start, start + timedelta(days=6)
    if when in ("上月", "上个月"):
        last = today.replace(day=1) - timedelta(days=1)
        return last.replace(day=1), last
    if when in ("本月", "这个月"):
        return today.replace(day=1), today.replace(day=calendar.monthrange(today.year, today.month)[1])
    day = today + timedelta(days={"明天": 1, "明日": 1, "后天": 2}.get(when, 0))
    return day, day


def _birthday_rows(actor, unit, start, end):
    people = {}
    for year in range(start.year, end.year + 1):
        for row in plans.scoped_birthdays(actor, year):
            if unit:
                field = "org_unit_id" if unit[0] == "management_org_unit_id" else "class_org_unit_id"
                if str(row[field]) != unit[1]:
                    continue
            if start.isoformat() <= row["due_date"] <= end.isoformat():
                people.setdefault(row["member_id"], row)
    return list(people.values())


@dataclass(frozen=True)
class Query:
    kind: str
    org_id: str | None = None
    when: str = "本月"
    active_only: bool = False
    count_only: bool = False
    page: int = 0


MONTH = r"本月|这个月|上月|上个月"
MONTHLY = re.compile(
    rf"(?P<before>{MONTH})?" + ORG + rf"(?P<after>{MONTH})?"
    r"(?:的)?(?:帮我)?(?:列出|列一下|看看|查一下)?"
    r"(?P<topic>新增(?:的)?(?:在册)?(?:学员|学长|人数)?|学习异常(?:的)?(?:人员|学员|学长|人数)?|"
    r"未打卡超过[5五]天(?:的)?(?:人员|学员|学长)?|运营简报|在册和新增|在册人数和新增人数)"
    r"(?:名单|有谁|有哪些|有?多少(?:人|位|名|个)?|有?几(?:人|位|个)|统计)?(?:学员|学长)?"
)
SCOPED = ("management_org_unit_id", "class_org_unit_id")


def _parse(text, previous):
    if text in ("下一页", "还有谁", "继续查看", "上一页", "查看名单", "列出名单", "名单"):
        if previous and previous.kind in ("birthday", "reading"):
            page = 0
            if text in ("下一页", "还有谁", "继续查看") and not previous.count_only:
                page = previous.page + 1
            elif text == "上一页":
                page = max(0, previous.page - 1)
            return replace(previous, count_only=False, page=page), None
        return RESET
    if previous:
        other = re.fullmatch(r"(?:那|换成|换到)?" + ORG, text)
        if other and other["org"]:
            return replace(previous, org_id=None, page=0), other["org"]
        when = text.removeprefix("那")
        if ((previous.kind == "birthday" and re.fullmatch(WHEN, when))
                or (previous.kind in ("new", "reading", "brief") and re.fullmatch(MONTH, when))):
            return replace(previous, when=when, page=0), None
    if re.fullmatch(rf"(?:那)?(?:{WHEN})", text):
        return RESET
    subset = text.startswith("其中")
    if subset:
        if not previous or previous.kind not in ("roster", "brief"):
            return RESET
        text = text.removeprefix("其中")
    count = bool(re.search(r"多少|人数|(?<!哪)几(?:人|名|位|个)", text))
    match = MONTHLY.fullmatch(text)
    if match and not (match["before"] and match["after"]):
        topic = match["topic"]
        kind = ("new" if topic.startswith("新增") else "reading" if topic.startswith(("学习异常", "未打卡"))
                else "brief")
        if subset and (kind != "new" or match["org"]):
            return "「其中」可追问在册人员中的新增人数。查整班学习情况可说「学习异常人员」。"
        org_id = previous.org_id if previous and not match["org"] else None
        when = match["before"] or match["after"]
        if not when and previous and not match["org"] and previous.kind in ("new", "reading", "brief"):
            when = previous.when
        return Query(kind, org_id, when or "本月", subset or "在册" in topic, count), match["org"]
    if subset:
        return RESET
    birthday = BIRTHDAY.fullmatch(text)
    if birthday and not (birthday["before"] and birthday["after"]):
        org_id = previous.org_id if previous and not birthday["org"] else None
        return Query("birthday", org_id, birthday["before"] or birthday["after"] or "今天",
                     count_only=count), birthday["org"]
    roster = ROSTER.fullmatch(text)
    if roster and (roster["org"] or "在册" in text or "在籍" in text):
        return Query("roster", previous.org_id if previous and not roster["org"] else None), roster["org"]
    return None


def _safe(value):
    if re.fullmatch(r"[\u3400-\u9fffA-Za-z0-9· -]{1,32}", value or "") and not re.search(r"(?:\d[ -]*){7}", value):
        return value
    return "请在后台查看"


def _list(query, summary, rows, line):
    if not rows or query.count_only:
        return summary, query
    pages = (len(rows) + PAGE_SIZE - 1) // PAGE_SIZE
    if query.page >= pages:
        return "已到最后一页。" + summary, replace(query, page=pages - 1)
    start = query.page * PAGE_SIZE
    lines = [summary, *(line(row) for row in rows[start:start + PAGE_SIZE])]
    if pages > 1:
        lines.append(f"第 {query.page+1}/{pages} 页，可回复「上一页」或「下一页」。")
    return "\n".join(lines), query


def _render(actor, query, label, permit, today):
    kind = query.kind
    permission = {"birthday": "plans:read", "new": "plans:read", "reading": "exports:normal",
                  "roster": "members:read", "brief": "members:read"}[kind]
    permit(actor, permission)
    unit = None
    if query.org_id or label:
        unit = _unit(actor, label, query.org_id, SCOPED if kind in ("birthday", "reading") else UNITS,
                     reading=kind == "reading")
        if not unit:
            return UNKNOWN, None
        query = replace(query, org_id=unit[1])
    org = _safe(unit[2]) if unit else "授权范围内"
    start, end = _period(today, query.when)
    month = start.strftime("%Y-%m")
    if kind == "birthday":
        dates = start.strftime("%m月%d日") + ("至" + end.strftime("%m月%d日") if start != end else "")
        rows = _birthday_rows(actor, unit, start, end)
        return _list(query, f"{org}{dates}有 {len(rows)} 位在册学长过生日。", rows,
                     lambda r: f"{r['birthday']}  {_safe(r['name'])}")
    if kind == "reading":
        if not unit:
            return "请指定分中心或班级全名，例如「昆山分中心本月学习异常人员」。", None
        if start >= today:
            return f"{org}本月还没有已结束的统计日，请明天再查或回复「上月呢」。", query
        result = reading_exceptions(actor, query.org_id, month)
        rows = result["rows"]
        total = len({row["member_id"] for row in rows})
        summary = (f"{org}授权班级，{month} 截至 {result['cutoff']}，"
                   f"已确认 {total} 人在班工作日未打卡超过 5 天（含观摩组）。")
        if result["pending"]:
            summary += "部分日期来源不全，待核对，未计作缺卡。"
        return _list(query, summary, rows,
                     lambda r: f"{_safe(r['name'])} · {_safe(r['class_name'])} · 未打卡 {r['missed']} 天")
    if kind == "new":
        if query.active_only:
            permit(actor, "members:read")
            permit(actor, "plans:read")
        n = count_new_members(actor, query.org_id, month, active_only=query.active_only)
        scope = "当前在册学员中，" if query.active_only else ""
        return f"{org}，{scope}{month} 按入塾日期新增 {n} 人。", query
    filters = {unit[0]: unit[1]} if unit else {}
    total = members.list_members_page(actor, status="ACTIVE", page_size=1, **filters)["summary"]["active_count"]
    summary = f"{org}在册学员 {total} 人。"
    if kind == "roster":
        return summary, query
    permit(actor, "plans:read")
    n = count_new_members(actor, query.org_id, month, active_only=True)
    parts = [summary, f"{month} 新增且仍在册 {n} 人（按两项权限交集）。"]
    if unit and unit[0] in SCOPED:
        birthday_count = len(_birthday_rows(actor, unit, today, today))
        parts.append(f"今天过生日的在册学长有 {birthday_count} 位。")
        if start < today:
            try:
                permit(actor, "exports:normal")
                report = reading_exceptions(actor, query.org_id, month)
            except PermissionError:
                parts.append("学习异常统计未获授权。")
            except ValueError:
                parts.append("学习异常统计请按班级查询。")
            else:
                total = len({r["member_id"] for r in report["rows"]})
                notice = "，另有日期待核对" if report["pending"] else ""
                parts.append(f"截至 {report['cutoff']}，授权班级已确认学习异常 {total} 人{notice}。")
    return "\n".join(parts), query


def daily_counts(actor, permit, today):
    counts = {}
    try:
        permit(actor, "plans:read")
        rows = _birthday_rows(actor, None, today, today)
        counts["birthdays"] = len(rows)
    except PermissionError:
        pass
    try:
        permit(actor, "followups:manage")
        pending = sum(1 for row in followups.list_tasks(actor)
                      if row["assigned_user_id"] == actor and row["status"] in followups.OPEN_STATES)
        counts["pending"] = pending
    except PermissionError:
        pass
    if not counts:
        raise PermissionError()
    return {"date": today.isoformat(), **counts}


def daily_summary(actor, permit, today):
    counts = daily_counts(actor, permit, today)
    parts = []
    if "birthdays" in counts:
        parts.append(f"授权范围内今天过生日的在册学长有 {counts['birthdays']} 位。")
    if "pending" in counts:
        parts.append(f"本人待跟进任务 {counts['pending']} 项（待处理及进行中）。")
    return "\n".join([today.strftime("%m月%d日工作提醒"), *parts])


def _answer(actor, question, permit, today, previous):
    text = re.sub(r"[\s，,？?。!！]", "", question)
    text = re.sub(r"^(?:小塾|你好|请问|请|麻烦|帮我|能否|可以|查一下|查查|查询|查|看看|看一下|列出|列一下)+", "", text)
    text = text.removesuffix("吗").removesuffix("呢")
    if text in ("今日待办", "今天待办", "今天的待办"):
        return daily_summary(actor, permit, today), None
    parsed = _parse(text, previous)
    if isinstance(parsed, str):
        return parsed, None
    if parsed:
        query, label = parsed
        return _render(actor, query, label, permit, today)
    return _other(actor, text, permit), None


def _other(actor, text, permit):
    number_first = re.fullmatch(r"(?:现在|目前)?有?(?:多少|几)(?:个|件|条|份|项)?(.+)", text)
    if number_first:
        text = number_first[1] + "统计"
    if re.fullmatch(r"(?:入塾申请|待入塾申请|待初审|待收款|待(?:初审|收款)的?入塾申请)(?:统计|情况|有多少|有几|多少)?(?:件|条|人|份)?", text):
        permit(actor, "enrollment:read")
        counts = enrollment.application_counts(actor)
        return (f"授权范围内共 {counts['TOTAL']} 份入塾申请，待初审 {counts['PENDING_REVIEW']} 份，"
                f"待收款 {counts['PENDING_PAYMENT']} 份，待分配中心 {counts['PENDING_CENTER']} 份，"
                f"待正式入塾 {counts['PENDING_ENROLLMENT']} 份。")
    if re.fullmatch(r"(?:跟进任务|回访任务|待跟进任务|待回访任务)(?:统计|情况|有多少|有几|多少)(?:个|条|项)?", text):
        permit(actor, "followups:manage")
        counts = Counter(task["status"] for task in followups.list_tasks(actor))
        return (f"可见跟进任务中，待处理 {counts['OPEN']} 项，"
                f"进行中 {counts['IN_PROGRESS']} 项，已关闭 {counts['CLOSED']} 项。")
    return "请核对查询条件。" + HELP


def answer(actor, question, permit, *, today=None):
    return _answer(actor, question, permit, today or datetime.now(BUSINESS_TIMEZONE).date(), None)[0]


def dialog(actor, channel, question, permit, token):
    if not question:
        return {"text": HELP}
    previous = None
    if token:
        try:
            claims = decode_token(token, SESSION)
        except ValueError:
            return {"text": "上次查询已失效。" + RESET}
        if claims["sub"] != str(actor) or claims["channel"] != channel:
            raise PermissionError()
        previous = Query(**claims["filters"])
    text, filters = _answer(actor, question, permit, datetime.now(BUSINESS_TIMEZONE).date(), previous)
    reply = {"text": text}
    if filters:
        if filters.kind in ("birthday", "reading") and not filters.count_only:
            with transaction() as c:
                write_audit(c, actor_user_id=actor, action="wecom.query." + filters.kind,
                            resource_type="staff_query", org_unit_id=filters.org_id,
                            purpose="企微私聊查看授权名单", after={"page": filters.page + 1})
        reply["query_context"] = create_token(actor, 1, SESSION, timedelta(minutes=10),
                                              extra_claims={"channel": channel, "filters": asdict(filters)})
    return reply
