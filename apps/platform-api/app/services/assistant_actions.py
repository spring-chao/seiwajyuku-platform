"""Small set of staff operations. Never dispatch a model-generated tool or arbitrary field."""
import re
import secrets
from datetime import UTC, datetime, timedelta

from app.core.business_time import BUSINESS_TIMEZONE
from app.core.security import create_token, decode_token, token_hash
from app.db import atomic_transaction, execute, fetch_all, fetch_one
from app.services import enrollment, followups, iam, members, wecom_actions as care
from app.services import assistant_staff_queries as queries
from app.services.audit import write_audit
from app.services.organization_policy import is_valid_member_class_parent
from app.services.volunteer_positions import get_current_member_study_orgs

TOKEN = "xiaoshu-staff-change"
RECEIPT = "assistant.operation.receipt"
OUTCOMES = {"已接通": "CONNECTED", "未接通": "NO_ANSWER", "已改约": "RESCHEDULED"}
PERSON = r"(?P<who>#[0-9]{1,12}|[\u3400-\u9fff·]{2,16}?)(?:学长)?"
TIME = r"(?P<day>今天|明天|后天|20\d\d-\d\d-\d\d)\s*(?P<hour>\d{1,2})(?:[:：](?P<minute>\d{2})|点)"
HELP = ("可说“自动初审入塾申请”、“明天10点回访张三”、“记录张三未接通，下次明天15点”、"
        "“把张三的下次跟进时间改到明天10点”、“把张三调到示例一班二组”或“把张三调到二组”。同名请用 #学员ID。"
        "调班和回访先预览，5分钟内确认。")


class RequestError(ValueError):
    pass


def _permit(actor, permission):
    iam.set_request_permission(permission)
    user = iam.user_context(actor)
    if not user or permission not in user["permissions"]:
        raise PermissionError()
    return user


def _time(match):
    now = datetime.now(BUSINESS_TIMEZONE)
    when = match["day"]
    if when in ("今天", "明天", "后天"):
        when = str(now.date() + timedelta(days=("今天", "明天", "后天").index(when)))
    try:
        planned = datetime.fromisoformat(when).replace(hour=int(match["hour"]), minute=int(match["minute"] or 0))
    except ValueError:
        raise RequestError("请检查日期和时间，例如明天10点或2027-01-15 14:30。") from None
    if planned.replace(tzinfo=BUSINESS_TIMEZONE) <= now:
        raise RequestError("请选择将来的跟进时间。")
    return planned.isoformat(timespec="minutes")


def parse(text):
    text = re.sub(r"^(?:小塾[，, ]*|请|帮我|麻烦)+", "", text).strip().rstrip("。")
    move = re.fullmatch(r"(?:把|将)?" + PERSON + r"(?:调到|调整到|转到|调至|转入|调整为)"
                        r"(?P<dest>[\u3400-\u9fffA-Za-z0-9·-]{1,36}(?:班|组))", text)
    if move:
        return move["who"], {"kind": "move", "destination": move["dest"]}
    task = (re.fullmatch(TIME + r"\s*(?:回访|跟进)" + PERSON, text)
            or re.fullmatch(r"(?:给|为)" + PERSON + r"(?:创建|安排)(?:回访|跟进)任务[，, ]*" + TIME, text))
    if task:
        return task["who"], {"kind": "task", "at": _time(task)}
    schedule = re.fullmatch(r"(?:把|将)?" + PERSON + r"(?:的)?(?:任务#(?P<task>\d{1,12}))?"
                            r"(?:下次)?(?:跟进|回访)(?:时间)?(?:改到|调整到|改为)" + TIME, text)
    if schedule:
        return schedule["who"], {"kind": "schedule", "at": _time(schedule),
                                 "task_id": int(schedule["task"]) if schedule["task"] else None}
    record = re.fullmatch(r"记录" + PERSON + r"(?:电话)?(?P<result>已接通|未接通|已改约)"
                          r"(?:任务#(?P<task>\d{1,12}))?(?:[，, ]*(?:下次|下次跟进|下次回访|改到)" + TIME + r")?", text)
    if record:
        at = _time(record) if record["day"] else None
        if record["result"] == "已改约" and not at:
            raise RequestError("改约请指定下次时间。")
        return record["who"], {"kind": "record", "outcome": OUTCOMES[record["result"]],
                               "task_id": int(record["task"]) if record["task"] else None, "at": at}
    raise RequestError(HELP)


def _member_id(who):
    field, value = ("id", int(who[1:])) if who.startswith("#") else ("name", who)
    rows = fetch_all(f"SELECT id FROM members WHERE status='ACTIVE' AND {field}=? LIMIT 2", (value,))
    if len(rows) != 1:
        raise RequestError("无法唯一确定在册学员，请核对姓名或使用 #学员ID。")
    return int(rows[0]["id"])


def _move(c, actor, member, command):
    mid = member["id"]
    current = get_current_member_study_orgs(c, mid)
    old_class, old_group = current["class"] or {}, current["group"] or {}
    if fetch_one("SELECT id FROM volunteer_appointments WHERE member_id=? AND status='ACTIVE' "
                 "AND volunteer_service_unit_id IS NULL LIMIT 1", (mid,)):
        raise RequestError("该学员有在任志工岗位，调动可能改变任职范围，请先在学员管理核对。")
    target = command["destination"]
    cname, split, group = target.rpartition("班")
    if not split:
        if not old_class:
            raise RequestError("学员未分班，请同时指定班级和小组。")
        classes = fetch_all("SELECT * FROM org_units WHERE id=? AND is_active=1", (old_class["org_unit_id"],))
    else:
        classes = fetch_all("SELECT * FROM org_units WHERE name=? AND is_active=1 "
                            "AND unit_type IN ('CLASS','SPECIAL_COHORT')", (cname + split,))
    scope = iam.accessible_org_ids(actor)
    owner = fetch_one("SELECT org_unit_id FROM members WHERE id=?", (mid,))["org_unit_id"]
    classes = [r for r in classes if (scope is None or r["id"] in scope) and is_valid_member_class_parent(
        class_name=r["name"], parent_id=r["parent_id"], member_center_id=owner)]
    if len(classes) != 1 or (scope is not None and owner not in scope):
        raise RequestError("目标班级不唯一或不在可调整范围内，请在学员管理核对。")
    klass = classes[0]
    updates = {"class_org_unit_id": klass["id"], "group_org_unit_id": None}
    label = "未分组"
    if group:
        groups = fetch_all("SELECT id,name FROM org_units WHERE parent_id=? AND is_active=1 AND unit_type='GROUP' "
                           "AND name IN (?,?)", (klass["id"], group, klass["name"] + group))
        if len(groups) != 1 or (scope is not None and groups[0]["id"] not in scope):
            raise RequestError("目标小组不唯一或不在可调整范围内，请核对完整组名。")
        updates["group_org_unit_id"], label = groups[0]["id"], groups[0]["name"]
    if klass["id"] == old_class.get("org_unit_id"):
        if updates["group_org_unit_id"] == old_group.get("org_unit_id") or not group:
            raise RequestError("学员已在该班或小组，无需变更。")
        del updates["class_org_unit_id"]
    before = old_class.get("org_name", "未分班") + " / " + old_group.get("org_name", "未分组")
    after = klass["name"] + " / " + label
    return {"member": member, "before": current, "updates": updates, "target": after}, f"{before} → {after}"


def _snapshot(c, actor, command, user):
    mid = command["member_id"]
    member = members.get_member_access_context(mid, actor)
    if not fetch_one("SELECT id FROM members WHERE id=? AND status='ACTIVE'", (mid,)):
        raise RequestError("学员状态已变化，请重新查询。")
    if command["kind"] == "move":
        state, change = _move(c, actor, member, command)
    else:
        schedule = command["kind"] == "schedule"
        # Resolve the same editable task as a contact record, without creating a contact.
        cmd = care.Command(**({**command, "kind": "record", "outcome": "RESCHEDULED"} if schedule else command))
        try:
            state = care._snapshot(cmd, user, member)
        except care.Conflict as exc:
            if str(exc) == "time":
                raise RequestError("跟进时间已过，请重新指定。") from None
            raise RequestError("请先创建回访任务。存在多个任务时请补充任务#编号。") from None
        if cmd.kind == "task":
            if fetch_one("SELECT id FROM followup_tasks WHERE member_id=? AND assigned_user_id=? "
                         "AND status IN ('OPEN','IN_PROGRESS') AND due_at=? LIMIT 1", (mid, actor, cmd.at)):
                raise RequestError("该时间已有本人负责的跟进任务，请先核对。")
            change = f"新增本人负责的电话回访任务，截止 {cmd.at.replace('T', ' ')}"
        else:
            task = state["task"]
            current = task["next_followup_at"] or "未安排"
            result = "" if schedule else f"追加电话结果“{care.RESULTS[cmd.outcome]}”，"
            change = f"任务 #{task['id']} {result}下次跟进 {current} → {cmd.at or current}".replace("T", " ")
    return state, f"{member['name']}（{member['org_name']}）{change}"


def _permission(kind):
    return "members:manage" if kind == "move" else "followups:manage"


def preview(actor, channel, text):
    who, cmd = parse(text)
    user = _permit(actor, _permission(cmd["kind"]))
    cmd["member_id"] = _member_id(who)
    with atomic_transaction() as c:
        state, label = _snapshot(c, actor, cmd, user)
        code = f"{secrets.randbelow(1000000):06d}"
        proof = create_token(actor, user["token_version"], TOKEN, timedelta(minutes=5), extra_claims={
            "channel": channel, "operation": cmd, "state": care._digest(state), "code": token_hash(code),
            "contact": datetime.now(BUSINESS_TIMEZONE).isoformat(timespec="seconds"),
            "task": state["task"]["id"] if state.get("task") else None})
        write_audit(c, actor_user_id=actor, action="assistant.operation.preview", resource_type="member",
                    resource_id=str(cmd["member_id"]), org_unit_id=state["member"]["org_unit_id"],
                    after={"kind": cmd["kind"], "channel": channel.split(":")[0]})
    return {"text": label + ("。" if cmd["kind"] == "move" else "（北京时间）。") + "尚未提交。", "proof": proof, "code": code}


def decide(actor, channel, proof, code, cancel=False):
    try:
        claims = decode_token(proof, TOKEN)
    except ValueError:
        raise RequestError("确认已失效，请重新发起。") from None
    if claims["sub"] != str(actor) or claims["channel"] != channel or claims["code"] != token_hash(code):
        raise PermissionError()
    cmd = claims["operation"]
    mid, kind, key = cmd["member_id"], cmd["kind"], claims["jti"]
    _permit(actor, _permission(kind))
    with atomic_transaction() as c:
        execute(c, "UPDATE members SET id=id WHERE id=?", (mid,))
        if claims["task"]:
            execute(c, "UPDATE followup_tasks SET id=id WHERE id=? AND member_id=?", (claims["task"], mid))
        user = _permit(actor, _permission(kind))
        if claims["ver"] != user["token_version"]:
            raise PermissionError()
        if fetch_one("SELECT id FROM audit_logs WHERE actor_user_id=? AND action=? AND request_id=?",
                     (actor, RECEIPT, key)):
            raise RequestError("这次确认已处理，不会重复执行。请在业务页面核对。")
        state, label = _snapshot(c, actor, cmd, user)
        if not cancel and claims["state"] != care._digest(state):
            raise RequestError("预览后数据已变化，请重新发起。")
        if not cancel:
            if kind == "move":
                members.update_member(actor, mid, state["updates"])
            elif kind == "schedule":
                task = followups._task_for_actor(claims["task"], actor, participant_required=True)
                if task["member_id"] != mid or task["status"] not in followups.OPEN_STATES:
                    raise RequestError("任务已变化，请重新发起。")
                execute(c, "UPDATE followup_tasks SET next_followup_at=?, updated_at=? WHERE id=? AND member_id=?",
                        (cmd["at"], datetime.now(UTC).isoformat(), task["id"], mid))
                write_audit(c, actor_user_id=actor, action="assistant.followup.schedule", resource_type="followup_task",
                            resource_id=str(task["id"]), org_unit_id=task["org_unit_id"],
                            before={"next_followup_at": task["next_followup_at"]}, after={"next_followup_at": cmd["at"]})
            else:
                care._save(care.Command(**cmd), state, actor, claims["contact"])
        write_audit(c, actor_user_id=actor, action=RECEIPT, resource_type="member", request_id=key,
                    resource_id=str(mid), org_unit_id=state["member"]["org_unit_id"],
                    after={"kind": kind, "cancelled": cancel, "channel": channel.split(":")[0]})
        return {"text": "已取消，未修改数据。" if cancel else "已办理。" + label}


def _eligible(c, row):
    """Only a complete, unmodified, current application with no competing identity."""
    if (not row or row["application_status"] != "SUBMITTED" or row["payment_status"] != "UNCONFIRMED"
            or row.get("converted_member_id") or row.get("duplicate_member_risk")
            or row.get("reviewed_by") or row.get("payment_confirmed_by")
            or row.get("active_phone_guard") != row.get("phone_hash") or not row.get("rules_acknowledged")):
        return False
    required = ("name", "phone_hash", "phone_ciphertext", "privacy_consent_at", "rules_acknowledged_at",
                "target_shuku_org_unit_id", "birthday", "gender", "political_status", "referrer",
                "company_name", "company_address", "position", "invoice_type", "industry_category",
                "company_products", "employee_count", "goal_years", "revenue_growth_target", "profit_growth_target")
    if any(not str(row.get(k) or "").strip() for k in required):
        return False
    try:
        if datetime.fromisoformat(str(row["birthday"])[:10]).date() >= datetime.now(BUSINESS_TIMEZONE).date():
            return False
        if int(row["employee_count"]) <= 0:
            return False
        financial = enrollment._financial_values(row.get("enterprise_financial_ciphertext"))
        if not all(str(financial.get(k) or "").strip() for k in ("annual_sales", "profit_margin")):
            return False
        payload = {**enrollment._json_safe_row(row), **financial, "rules_acknowledged": True}
        for key in ("goal_years", "revenue_growth_target", "profit_growth_target"):
            payload[key] = str(payload[key])
        enrollment._prepare_public_values(payload)
        enrollment._validate_target_shuku(row["target_shuku_org_unit_id"], connection=c)
    except (TypeError, ValueError, AttributeError):
        return False
    link = fetch_one("SELECT target_shuku_org_unit_id, status FROM member_enrollment_links WHERE id=?", (row["link_id"],))
    if not link or link["status"] != "ACTIVE" or link["target_shuku_org_unit_id"] not in (
            None, row["target_shuku_org_unit_id"]):
        return False
    identity = (row["phone_hash"], row["name"])
    if fetch_one("SELECT id FROM members WHERE phone_hash=? OR name=? LIMIT 1", identity):
        return False
    return not fetch_one("SELECT id FROM member_enrollment_applications WHERE id<>? "
                         "AND application_status NOT IN ('CANCELLED','REJECTED') AND (phone_hash=? OR name=?) LIMIT 1",
                         (row["id"], *identity))


def auto_review(actor, channel):
    _permit(actor, "enrollment:review")
    where, args = enrollment._scope_condition(actor)
    pending = fetch_all("SELECT a.id FROM member_enrollment_applications a WHERE a.application_status='SUBMITTED'"
                        + where + " ORDER BY a.id", args)
    approved = manual = 0
    for candidate in pending:
        try:
            with atomic_transaction() as c:
                row = enrollment._application_row(candidate["id"], c, lock=True)
                if not row or row["application_status"] != "SUBMITTED":
                    continue
                _permit(actor, "enrollment:review")
                try:
                    enrollment._assert_application_scope(actor, row)
                except PermissionError:
                    # A shuku match alone does not override an assigned management unit.
                    continue
                if not _eligible(c, row):
                    manual += 1
                    continue
                enrollment.review_enrollment_application(actor, row["id"], decision="APPROVE", updates={},
                                                         review_note="小塾自动初审", return_detail=False)
                write_audit(c, actor_user_id=actor, action="assistant.enrollment.auto_review",
                            resource_type="member_enrollment_application", resource_id=str(row["id"]),
                            org_unit_id=row["org_unit_id"], after={"channel": channel.split(":")[0]})
            approved += 1
        except ValueError:
            manual += 1
    return {"text": f"本次通过初审 {approved} 份，留待人工核对 {manual} 份。未确认收款，未办理正式入塾。"}


def run(actor, channel, text, proof=None, code=None, *, query_context=None):
    if channel.startswith("wecom:") and text.startswith("业务查询"):
        question = text.removeprefix("业务查询").strip()
        return queries.dialog(actor, channel, question, _permit, query_context)
    if query_context is not None:
        raise RequestError("查询上下文不能用于办理。")
    if text == "办理帮助":
        return {"text": HELP + ("\n" + queries.HELP if channel.startswith("wecom:") else "")}
    if text == "测试通知":
        if not channel.startswith("wecom:"):
            return {"text": "请在已绑定的企微私聊发送“测试通知”，仅回复该会话。"}
        return {"text": "小塾通知测试"}
    if text in ("确认办理", "取消办理"):
        if not proof or not code:
            raise RequestError("没有有效预览，请重新发起。")
        return decide(actor, channel, proof, code, cancel=text == "取消办理")
    if text == "自动初审入塾申请":
        return auto_review(actor, channel)
    return preview(actor, channel, text)
