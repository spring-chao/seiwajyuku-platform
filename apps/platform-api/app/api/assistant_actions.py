"""Authenticated staff actions, separate from public consultation and model tools."""
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from app.api import wecom_contact
from app.api.auth import current_user
from app.core.business_time import business_today
from app.core.security import token_hash
from app.db import execute, transaction
from app.services import assistant_actions as actions
from app.services.iam import mobile_iam_context

router = APIRouter(prefix="/api/v1")


class Operation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    text: str = Field(min_length=1, max_length=120)
    proof: str | None = Field(default=None, max_length=3072, repr=False)
    code: str | None = Field(default=None, pattern=r"^[0-9]{6}$", repr=False)


class SignedOperation(Operation):
    subject: str = Field(pattern=r"^[a-f0-9]{64}$")
    stamp: int = Field(gt=0)
    action: Literal["staff_operation", "staff_digest"]
    query_context: str | None = Field(default=None, min_length=1, max_length=2048, repr=False)
    digest_owner: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$", repr=False)


def _handle(actor, channel, body):
    try:
        return wecom_contact.result(actions.run(actor, channel, body.text.strip(), body.proof, body.code,
                                               query_context=getattr(body, "query_context", None)))
    except PermissionError:
        raise HTTPException(403, "没有当前操作权限或超出授权范围。") from None
    except actions.RequestError as exc:
        return wecom_contact.result({"text": str(exc)})
    except ValueError:
        return wecom_contact.result({"text": "业务条件未通过，请在对应页面核对后重新发起。"})


@router.post("/assistant/operations")
def office(body: Operation, response: Response, user=Depends(current_user)):
    response.headers["Cache-Control"] = "no-store"
    return _handle(user["id"], "admin", body)


@router.post("/wecom/staff/operations")
def private_chat(body: SignedOperation, response: Response, x_wecom_signature: str | None = Header(default=None)):
    response.headers["Cache-Control"] = "no-store"
    wecom_contact.check_signature(body, x_wecom_signature)
    with transaction() as c:
        changed = execute(c, "UPDATE wecom_bindings SET last_request=? WHERE subject_hash=? AND last_request<? "
                          "AND user_id IS NOT NULL AND public_key IS NULL", (body.stamp, body.subject, body.stamp))
        if changed.rowcount != 1:
            raise HTTPException(403, "请绑定本人在岗专职身份后重新发起。")
        row = execute(c, "SELECT * FROM wecom_bindings WHERE subject_hash=?", (body.subject,)).fetchone()
        staff = wecom_contact.current_staff(row)
        if not staff:
            raise HTTPException(403, "请确认本人企微绑定和在岗状态。")
    with mobile_iam_context(staff):
        if body.action == "staff_digest":
            if body.text != "本人工作提醒" or body.query_context or body.proof or body.code:
                raise HTTPException(422, "提醒仅支持本人固定摘要。")
            owner = token_hash("|".join(str(row[k]) for k in
                               ("subject_hash", "user_id", "account_version", "binding_id", "binding_version")))
            if body.digest_owner is not None and body.digest_owner != owner:
                raise HTTPException(403, "绑定已变更，请重新订阅。")
            try:
                summary = actions.queries.daily_counts(staff["id"], actions._permit, business_today())
            except PermissionError:
                raise HTTPException(403, "无可用提醒权限。") from None
            return wecom_contact.result({"owner": owner, **summary})
        if body.digest_owner is not None:
            raise HTTPException(422, "提醒不能用于办理。")
        return _handle(staff["id"], "wecom:" + body.subject, body)
