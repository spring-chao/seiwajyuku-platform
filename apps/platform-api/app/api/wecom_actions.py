"""Dedicated sandbox endpoint. The read-only Agent and MCP routes stay unchanged."""
import secrets

from fastapi import APIRouter, Depends, Header, HTTPException

from app.api.agent import AgentPrincipal, agent_principal
from app.core.settings import SAFE_ENVIRONMENTS, get_settings
from app.db import transaction
from app.services.audit import write_audit
from app.services.wecom_actions import Command, Conflict, Decision, decide, prepare

router = APIRouter(prefix="/api/wecom/v1/actions", tags=["wecom-sandbox"])


def _deny(ctx, stage, status):
    with transaction() as conn:
        write_audit(conn, actor_user_id=ctx.actor_user_id, action="wecom.action.denied",
                    resource_type="wecom_action", request_id=ctx.request_id, result="DENIED",
                    after={"stage": stage, "status": status})


def _access(principal: AgentPrincipal = Depends(agent_principal),
            secret: str = Header(default="", alias="X-WeCom-Action-Secret")):
    ctx, settings = principal.context, get_settings()
    if (settings.app_env not in SAFE_ENVIRONMENTS or settings.deployment_read_only
            or not settings.wecom_allowed_actions or len(settings.wecom_action_secret) < 32
            or settings.wecom_action_secret == settings.agent_client_secret):
        raise HTTPException(404, "disabled")
    if (ctx.channel != "wecom" or not ctx.session_id
            or not secrets.compare_digest(secret.encode(), settings.wecom_action_secret.encode())):
        _deny(ctx, "access", 403)
        raise HTTPException(403, "denied")
    return ctx


def _run(ctx, stage, payload):
    try:
        data = prepare(ctx, payload) if stage == "prepare" else decide(ctx, payload, cancel=stage == "cancel")
        return {"success": True, "data": data}
    except PermissionError:
        _deny(ctx, stage, 403)
        raise HTTPException(403, "denied") from None
    except Conflict as exc:
        _deny(ctx, stage, 409)
        raise HTTPException(409, str(exc)) from None
    except ValueError:
        _deny(ctx, stage, 400)
        raise HTTPException(400, "invalid") from None


@router.post("/prepare")
def preview(command: Command, ctx=Depends(_access)):
    return _run(ctx, "prepare", command)


@router.post("/commit")
def commit(decision: Decision, ctx=Depends(_access)):
    return _run(ctx, "commit", decision)


@router.post("/cancel")
def cancel(decision: Decision, ctx=Depends(_access)):
    return _run(ctx, "cancel", decision)
