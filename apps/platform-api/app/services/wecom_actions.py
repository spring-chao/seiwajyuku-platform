"""Private, confirmed WeCom actions. No write tool is registered in the Agent manifest."""
from __future__ import annotations

import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.business_time import BUSINESS_TIMEZONE
from app.core.security import create_token, decode_token, token_hash
from app.core.settings import get_settings
from app.db import atomic_transaction, execute, fetch_all, fetch_one, transaction
from app.services.agent import AgentContext
from app.services.audit import write_audit
from app.services.followup_invitations import invitation_capabilities, validate_invitee
from app.services.followups import OPEN_STATES, add_followup_record, create_task, list_tasks
from app.services.iam import set_request_permission, user_context
from app.services.members import get_member_access_context

RESULTS = {"CONNECTED": "已接通", "NO_ANSWER": "未接通", "RESCHEDULED": "已改约"}
RECEIPT = "wecom.action.receipt"
TOKEN_TYPE = "wecom-care-confirmation"


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["record", "task", "invite"]
    member_id: int = Field(gt=0)
    task_id: int | None = Field(default=None, gt=0)
    outcome: Literal["CONNECTED", "NO_ANSWER", "RESCHEDULED"] | None = None
    assignee: str | None = Field(default=None, pattern=r"^[\p{Han}·]{2,20}$")
    at: str | None = Field(default=None, pattern=r"^\d{4}-\d\d-\d\dT\d\d:\d\d$")

    @model_validator(mode="after")
    def validate_fields(self):
        record = self.kind == "record"
        if record != bool(self.outcome) or (not record and self.task_id is not None):
            raise ValueError("invalid record fields")
        if (self.kind == "invite") != bool(self.assignee):
            raise ValueError("invalid assignee")
        if not self.at and (not record or self.outcome == "RESCHEDULED"):
            raise ValueError("missing time")
        return self


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    command: Command
    proof: str = Field(max_length=2048, repr=False)
    code: str = Field(pattern=r"^[0-9]{6}$", repr=False)


class Conflict(ValueError):
    pass


def _digest(data):
    return token_hash(json.dumps(data, sort_keys=True, default=str, ensure_ascii=False))


def _authorize(context, cmd):
    actor = context.actor_user_id
    user = user_context(actor)
    if (not user or "followups:manage" not in user["permissions"]
            or cmd.kind not in get_settings().wecom_allowed_actions
            or "get_followup_context" not in context.allowed_tools):
        raise PermissionError()
    set_request_permission("followups:manage")
    return user, get_member_access_context(cmd.member_id, actor)


def _snapshot(cmd, user, member):
    """Recompute under the member lock, including the task revision and invitee."""
    actor = int(user["id"])
    state = {"member": member, "assignee_id": actor, "task": None}
    if cmd.at:
        planned = datetime.strptime(cmd.at, "%Y-%m-%dT%H:%M").replace(tzinfo=BUSINESS_TIMEZONE)
        if planned <= datetime.now(UTC):
            raise Conflict("time")
    if cmd.kind == "invite":
        if not invitation_capabilities()["enabled"]:
            raise PermissionError()
        # Fail closed on homonyms; never disclose the directory.
        ids = fetch_all("SELECT id FROM app_users WHERE is_active=1 AND display_name=? LIMIT 2",
                        (cmd.assignee,))
        if len(ids) != 1 or int(ids[0]["id"]) == actor:
            raise Conflict("assignee")
        invitee = validate_invitee(int(ids[0]["id"]), member["org_unit_id"], member_id=cmd.member_id)
        state["assignee_id"] = int(invitee["id"])
    if cmd.kind == "record":
        candidates = [
            task for task in list_tasks(actor)
            if int(task["member_id"]) == cmd.member_id and task["status"] in OPEN_STATES
            and task["can_record"] and (cmd.task_id is None or task["id"] == cmd.task_id)
        ]
        if len(candidates) != 1:
            raise Conflict("task")
        task = candidates[0]
        state["task"] = {k: task[k] for k in (
            "id", "org_unit_id", "assigned_user_id", "status", "updated_at", "next_followup_at"
        )}
        # MySQL DATETIME can truncate subsecond changes.
        state["last_record"] = fetch_one(
            "SELECT MAX(id) AS last_id FROM followup_records WHERE task_id=?", (task["id"],)
        )["last_id"]
    return state


def _subject(ctx, cmd):
    return _digest([ctx.agent_client_id, ctx.channel, ctx.session_id, cmd.model_dump()])


def prepare(ctx: AgentContext, cmd: Command):
    user, member = _authorize(ctx, cmd)
    state = _snapshot(cmd, user, member)
    now = datetime.now(UTC).replace(microsecond=0)
    code = f"{secrets.randbelow(1_000_000):06d}"
    proof = create_token(ctx.actor_user_id, user["token_version"], TOKEN_TYPE, timedelta(minutes=5),
                         extra_claims={"scope": _subject(ctx, cmd), "state": _digest(state),
                                       "task": state["task"]["id"] if state["task"] else None,
                                       "contact": now.isoformat(), "code": token_hash(code)})
    with transaction() as conn:
        write_audit(conn, actor_user_id=ctx.actor_user_id, action="wecom.action.prepare",
                    resource_type="member", resource_id=str(cmd.member_id),
                    org_unit_id=member["org_unit_id"], request_id=ctx.request_id,
                    after={"kind": cmd.kind, "client": ctx.agent_client_id})
    task = state["task"]
    return {"proof": proof, "code": code, "name": member["name"], "org_name": member["org_name"],
            "task_id": task["id"] if task else None, "previous": task["next_followup_at"] if task else None,
            "contact": now.astimezone(BUSINESS_TIMEZONE).isoformat()}


def _save(cmd, state, actor, contact):
    if cmd.kind == "record":
        task = state["task"]
        record = add_followup_record(
            int(task["id"]), actor, channel="PHONE", contacted_at=contact,
            outcome_code=cmd.outcome, subject_statement=None, staff_judgment=None,
            objective_facts="电话回访，" + RESULTS[cmd.outcome],
            next_action="再次联系" if cmd.at else None,
            next_followup_at=cmd.at or task["next_followup_at"],
        )
        return {"task_id": task["id"], "record_id": record}
    invite = cmd.kind == "invite"
    until = datetime.fromisoformat(cmd.at).replace(tzinfo=BUSINESS_TIMEZONE).astimezone(UTC)
    task_id = create_task(
        actor, member_id=cmd.member_id, task_type="CARE", service_purpose="学长电话回访",
        assigned_user_id=state["assignee_id"], due_at=cmd.at, invitation_mode=invite,
        invitation_valid_until=until.isoformat() if invite else None,
    )
    return {"task_id": task_id, "invitation_pending": invite}


def decide(ctx: AgentContext, decision: Decision, *, cancel: bool):
    claims = decode_token(decision.proof, TOKEN_TYPE)
    actor, cmd = ctx.actor_user_id, decision.command
    if (claims["sub"] != str(actor) or claims["scope"] != _subject(ctx, cmd)
            or claims["code"] != token_hash(decision.code)):
        raise PermissionError()
    key = claims["jti"]
    # Match the mobile receipt pattern. Acquire locks before the first snapshot read.
    with atomic_transaction() as conn:
        execute(conn, "UPDATE members SET id=id WHERE id=?", (cmd.member_id,))
        if cmd.kind == "record":
            execute(conn, "UPDATE followup_tasks SET id=id WHERE id=? AND member_id=?",
                    (claims["task"], cmd.member_id))
        user, member = _authorize(ctx, cmd)
        if claims["ver"] != user["token_version"]:
            raise PermissionError()
        existing = fetch_one(
            "SELECT after_json FROM audit_logs WHERE action=? AND actor_user_id=? "
            "AND resource_id=? AND request_id=? ORDER BY id DESC LIMIT 1",
            (RECEIPT, actor, str(cmd.member_id), key),
        )
        if existing:
            receipt = json.loads(existing["after_json"])
            if receipt["cancelled"] != cancel:
                raise Conflict("decided")
            return {**receipt["result"], "replayed": True}
        if cancel:
            result = {"cancelled": True}
        else:
            # A fresh chat message may generate a second preview for the same intention.
            prior = fetch_all(
                "SELECT after_json FROM audit_logs WHERE action=? AND actor_user_id=? "
                "AND resource_id=? AND created_at>=? AND result='SUCCESS'",
                (RECEIPT, actor, str(cmd.member_id), (datetime.now(UTC) - timedelta(minutes=5)).isoformat()),
            )
            for item in prior:
                last = json.loads(item["after_json"])
                if not last["cancelled"] and last.get("command") == _digest(cmd.model_dump()):
                    raise Conflict("duplicate")
            state = _snapshot(cmd, user, member)
            if claims["state"] != _digest(state):
                raise Conflict("changed")
            result = _save(cmd, state, actor, claims["contact"])
        write_audit(conn, actor_user_id=actor, action=RECEIPT, resource_type="member",
                    resource_id=str(cmd.member_id), org_unit_id=member["org_unit_id"], request_id=key,
                    after={"kind": cmd.kind, "cancelled": cancel, "result": result,
                           "command": _digest(cmd.model_dump()),
                           "client": ctx.agent_client_id, "request": ctx.request_id})
        return {**result, "replayed": False}
