"""Private WeCom relay. Only the registered worker can use this staff channel."""
from hashlib import sha256
import json
import re
import secrets
from time import time
from typing import Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import APIRouter, Depends, Header, HTTPException, Response
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, ConfigDict, Field

from app.api.auth import bearer
from app.api.wechat import _session_token
from app.core.privacy import decrypt_text
from app.core.settings import get_settings
from app.services.members import CURRENT_STUDY_CLASS_NAME_SQL
from app.db import execute, fetch_one, transaction
from app.services.audit import write_audit
from app.services.iam import resolve_employee_mobile_principal
from app.services.wechat_identity import WeChatIdentityError, resolve_wechat_session

router = APIRouter(prefix="/api/v1/wecom/staff")
TRUST = "0" * 64
CLEAR = ("user_id=NULL,binding_id=NULL,binding_version=NULL,account_version=NULL,"
         "challenge_hash=NULL,expires_at=NULL")


class BindingChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["bind", "unlink"]
    code: str = Field(default="", pattern=r"^[A-Z2-9]{12}$")


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject: str = Field(pattern=r"^[a-f0-9]{64}$")
    stamp: int = Field(gt=0)
    action: Literal["pair", "contact", "unlink"]
    name: str | None = Field(default=None, min_length=2, max_length=30)
    pick: int | None = Field(default=None, gt=0)
    selection: str | None = Field(default=None, max_length=64)


def result(data):
    return {"success": True, "data": data}


def audit(c, actor, action, outcome, member=None):
    write_audit(c, actor_user_id=actor, action="wecom." + action,
                resource_type="member" if member else "wecom_binding",
                resource_id=str(member) if member else None, result=outcome,
                purpose="企微单聊专职工作联系" if action == "contact" else None)


@router.post("/binding")
def change(body: BindingChange, response: Response,
           credentials: HTTPAuthorizationCredentials | None = Depends(bearer)):
    response.headers["Cache-Control"] = "no-store"
    try:
        session = resolve_wechat_session(_session_token(credentials))
    except WeChatIdentityError:
        raise HTTPException(401, "请重新验证微信身份") from None
    actor = session["verified_user_id"]
    staff = resolve_employee_mobile_principal(session["person_id"], verified_user_id=actor)
    if not staff:
        raise HTTPException(403, "需要在岗专职身份")
    with transaction() as c:
        if body.action == "unlink":
            execute(c, f"UPDATE wecom_bindings SET {CLEAR} WHERE user_id=?", (actor,))
        else:
            # A single conditional update consumes the challenge. Replacing a previous
            # binding requires explicit unlinking on the original staff account.
            if not body.code or execute(c, "SELECT 1 FROM wecom_bindings WHERE user_id=?", (actor,)).fetchone():
                raise HTTPException(409, "已有绑定，请先解除后再绑定")
            changed = execute(c, "UPDATE wecom_bindings SET user_id=?,account_version=?,binding_id=?,"
                              "binding_version=?,challenge_hash=NULL,expires_at=NULL WHERE challenge_hash=? "
                              "AND expires_at>? AND user_id IS NULL AND public_key IS NULL",
                              (actor, staff["token_version"], session["binding_id"], session["token_version"],
                               sha256(body.code.encode()).hexdigest(), int(time())))
            if changed.rowcount != 1:
                raise HTTPException(409, "配对码无效或已过期，请重新获取")
        audit(c, actor, body.action, "SUCCESS")
    return result({"bound": body.action == "bind"})


def current_staff(row):
    settings = get_settings()
    if (not row or not row["user_id"] or not settings.wechat_member_binding_enabled
            or not settings.wechat_staff_mobile_operations_enabled):
        return None
    live = fetch_one("SELECT person_id FROM wechat_member_bindings WHERE id=? AND status='VERIFIED' "
                     "AND token_version=? AND verified_user_id=?",
                     (row["binding_id"], row["binding_version"], row["user_id"]))
    staff = live and resolve_employee_mobile_principal(live["person_id"], verified_user_id=row["user_id"])
    return staff if staff and staff["token_version"] == row["account_version"] else None


def check_signature(body, signature):
    if (not signature or len(signature) != 128 or body.subject == TRUST or
            abs(int(time() * 1_000_000) - body.stamp) > 90_000_000):
        raise HTTPException(401, "请使用已登记的机器人")
    key = fetch_one("SELECT public_key FROM wecom_bindings WHERE subject_hash=?", (TRUST,))
    if not key or not key["public_key"]:
        raise HTTPException(403, "机器人尚未登记")
    payload = json.dumps(body.model_dump(exclude_none=True), sort_keys=True, separators=(",", ":"))
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(key["public_key"])).verify(
            bytes.fromhex(signature), ("wecom-staff-v1:" + payload).encode())
    except (InvalidSignature, ValueError):
        raise HTTPException(401, "无法验证机器人") from None


@router.post("/relay")
def relay(body: Request, response: Response, x_wecom_signature: str | None = Header(default=None)):
    response.headers["Cache-Control"] = "no-store"
    check_signature(body, x_wecom_signature)
    with transaction() as c:
        row = execute(c, "SELECT * FROM wecom_bindings WHERE subject_hash=?", (body.subject,)).fetchone()
        if row:
            changed = execute(c, "UPDATE wecom_bindings SET last_request=? WHERE subject_hash=? AND last_request<?",
                              (body.stamp, body.subject, body.stamp))
            if changed.rowcount != 1:
                raise HTTPException(409, "请重新发起")
            row = execute(c, "SELECT * FROM wecom_bindings WHERE subject_hash=?", (body.subject,)).fetchone()
        elif body.action == "pair":
            execute(c, "INSERT INTO wecom_bindings(subject_hash,last_request) VALUES (?,?)",
                    (body.subject, body.stamp))
        if body.action == "unlink":
            if row:
                execute(c, f"UPDATE wecom_bindings SET {CLEAR} WHERE subject_hash=?", (body.subject,))
                audit(c, row["user_id"], "unlink", "SUCCESS")
            return result({"state": "unlinked"})
        staff = current_staff(row)
        if body.action == "pair":
            if staff:
                return result({"state": "bound"})
            code = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(12))
            execute(c, "UPDATE wecom_bindings SET user_id=NULL,binding_id=NULL,binding_version=NULL,"
                    "account_version=NULL,challenge_hash=?,expires_at=? WHERE subject_hash=?",
                    (sha256(code.encode()).hexdigest(), int(time()) + 300, body.subject))
            return result({"state": "pair", "code": code})
        if not staff or not body.name:
            audit(c, row["user_id"] if row else None, "contact", "DENIED")
            return result({"state": "unbound"})
        return contact(c, body, staff["id"])


def contact(c, body, actor):
    rows = execute(c, f"SELECT m.id,m.name,o.name AS org_name,{CURRENT_STUDY_CLASS_NAME_SQL} AS class_name FROM members m "
                   "JOIN org_units o ON o.id=m.org_unit_id "
                   "WHERE m.status='ACTIVE' AND m.name=? ORDER BY m.id LIMIT 21", (body.name,)).fetchall()
    selection = sha256(f"{actor}:{body.subject}:{body.name}:{[r['id'] for r in rows]}".encode()).hexdigest()
    if not rows or len(rows) > 20 or (body.pick and
            (body.pick > len(rows) or body.selection != selection)):
        audit(c, actor, "contact", "NO_MATCH")
        return result({"state": "missing"})
    if len(rows) > 1 and not body.pick:
        audit(c, actor, "contact", "PREVIEW")
        return result({"state": "choose", "selection": selection,
                       "choices": [r["org_name"] + " · " + (r["class_name"] or "未分班") for r in rows]})
    member = rows[(body.pick or 1) - 1]
    item = execute(c, "SELECT phone_ciphertext FROM members WHERE id=? AND name=? AND status='ACTIVE'",
                   (member["id"], body.name)).fetchone()
    try:
        phone = decrypt_text(item["phone_ciphertext"]) if item and item["phone_ciphertext"] else ""
    except ValueError:
        phone = ""
    if not re.fullmatch(r"1[3-9][0-9]{9}", phone):
        audit(c, actor, "contact", "NO_PHONE", member["id"])
        return result({"state": "no_phone"})
    audit(c, actor, "contact", "SUCCESS", member["id"])
    return result({"state": "found", "phone": phone})
