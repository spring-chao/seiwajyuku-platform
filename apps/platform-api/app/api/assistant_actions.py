"""Authenticated staff actions, separate from public consultation and model tools."""
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from app.api import wecom_contact
from app.api.auth import current_user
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
    action: Literal["staff_operation"]


def _handle(actor, channel, body):
    try:
        return wecom_contact.result(actions.run(actor, channel, body.text.strip(), body.proof, body.code))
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
        return _handle(staff["id"], "wecom:" + body.subject, body)
