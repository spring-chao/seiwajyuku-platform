"""Read-only private replies. No model, free SQL, or fallback to a wider scope."""
import calendar
from collections import Counter
from datetime import datetime, timedelta
import re

from app.core.business_time import BUSINESS_TIMEZONE
from app.services import enrollment, followups, members, plans

HELP = ("发送「今天谁过生日」「本周生日有几人」「昆山分中心在册多少人」"
        "「入塾申请统计」或「跟进任务统计」。仅查本人有权查看的范围。")
UNKNOWN = "未能在授权范围内唯一匹配组织，请核对分中心或班级全名。"
UNITS = {"shuku_org_unit_id": {"ROOT"}, "management_org_unit_id": members.MEMBER_MANAGEMENT_UNIT_TYPES,
         "class_org_unit_id": members.MEMBER_CLASS_UNIT_TYPES, "group_org_unit_id": {"GROUP"}}
ORG = r"(?P<org>[\u3400-\u9fffA-Za-z0-9·-]{1,40}?(?:分中心|指导团|塾|班|组))?的?"
WHEN = r"今天|今日|明天|明日|后天|这周|本周|本月|这个月"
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


def _unit(actor, label, categories):
    catalog = members.list_member_org_catalog(actor)
    # A center-only grant may omit the parent shuku from the hierarchical picker.
    matches = {(key, str(item["id"])) for item in catalog["units"]
               if re.sub(r"\s+", "", item["name"]) == label
               for key in categories if item["unit_type"] in UNITS[key]}
    return next(iter(matches)) if len(matches) == 1 else None


def _period(today, when):
    if when in ("本周", "这周"):
        start = today - timedelta(days=today.weekday())
        return start, start + timedelta(days=6)
    if when in ("本月", "这个月"):
        return today.replace(day=1), today.replace(day=calendar.monthrange(today.year, today.month)[1])
    day = today + timedelta(days={"明天": 1, "明日": 1, "后天": 2}.get(when, 0))
    return day, day


def _birthdays(actor, match, today):
    org = match["org"]
    unit = _unit(actor, org, ("management_org_unit_id", "class_org_unit_id")) if org else None
    if org and not unit:
        return UNKNOWN
    start, end = _period(today, match["before"] or match["after"])
    dates = start.strftime("%m月%d日") + ("至" + end.strftime("%m月%d日") if start != end else "")
    people = {}
    for year in range(start.year, end.year + 1):
        for row in plans.scoped_birthdays(actor, year):
            if unit:
                field = "org_unit_id" if unit[0] == "management_org_unit_id" else "class_org_unit_id"
                if str(row[field]) != unit[1]:
                    continue
            if start.isoformat() <= row["due_date"] <= end.isoformat():
                people.setdefault(row["member_id"], row)
    summary = f"{org or '授权范围内'}{dates}有 {len(people)} 位在册学长过生日。"
    if not people or re.search(r"多少|(?<!哪)几(?:人|名|位|个)", match[0]):
        return summary
    lines = []
    for row in list(people.values())[:12]:
        name = row["name"] or ""
        if not re.fullmatch(r"[\u3400-\u9fffA-Za-z· ]{1,24}", name):
            name = "请在运营后台查看姓名"
        lines.append(f"{row['birthday']}  {name}")
    if len(people) > 12:
        lines.append("仅列前 12 位，其余请在运营后台查看。")
    return "\n".join([summary, *lines])


def answer(actor, question, permit, *, today=None):
    text = re.sub(r"[\s，,？?。!！]", "", question)
    text = re.sub(r"^(?:小塾|你好|请问|请|麻烦|帮我|能否|可以|查一下|查查|查询|查|看看|看一下)+", "", text)
    text = text.removesuffix("吗").removesuffix("呢")
    birthday = BIRTHDAY.fullmatch(text)
    if birthday and not (birthday["before"] and birthday["after"]):
        permit(actor, "plans:read")
        return _birthdays(actor, birthday, today or datetime.now(BUSINESS_TIMEZONE).date())
    roster = ROSTER.fullmatch(text)
    if roster and (roster["org"] or "在册" in text or "在籍" in text):
        permit(actor, "members:read")
        org = roster["org"]
        unit = _unit(actor, org, UNITS) if org else None
        if org and not unit:
            return UNKNOWN
        filters = {unit[0]: unit[1]} if unit else {}
        result = members.list_members_page(actor, status="ACTIVE", page_size=1, **filters)
        return f"{org or '授权范围内'}在册学员 {result['summary']['active_count']} 人。"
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
