from __future__ import annotations

from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path as PathParam, Query
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from app.core.settings import get_settings
from app.services.wechat_identity import (
    WeChatIdentityError,
    WeChatProviderError,
    get_wechat_identity_context,
    resolve_wechat_session,
    resolve_member_session,
    revoke_member_binding,
    revoke_binding_by_wechat_code,
    resume_binding_by_wechat_code,
    verify_person_binding,
    verify_staff_binding,
    verify_member_binding,
)
from app.services.teaching_goals import get_member_goals, save_member_goal
from app.services import wechat_operations
from app.services.signin_engine import SigninEngineError
from app.services.volunteer_positions import (
    get_member_volunteer_history,
    get_member_volunteer_services,
)
from app.services.wechat_learning import (
    get_member_learning_summary, get_member_participation_history,
)
from app.services.wechat_credit_summary import (
    MemberCreditEntryNotFound, get_member_credit_summary,
    get_member_credit_entries, get_member_credit_entry,
)


router = APIRouter(prefix="/api/v1/wechat", tags=["wechat-identity"])
bearer = HTTPBearer(auto_error=False)

from app.api.wechat_operations_v2 import router as operations_v2_router
router.include_router(operations_v2_router)


class MemberBindingVerifyPayload(BaseModel):
    code: str = Field(min_length=1, max_length=512)
    name: str = Field(min_length=1, max_length=120)
    phone: str = Field(min_length=6, max_length=32)


class StaffBindingVerifyPayload(BaseModel):
    code: str = Field(min_length=1, max_length=512)
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=256)


class PersonBindingVerifyPayload(BaseModel):
    """Unified natural-person binding payload for the current mini-program."""

    model_config = ConfigDict(extra="forbid")

    wx_login_code: str = Field(min_length=1, max_length=512)
    name: str = Field(min_length=1, max_length=120)
    phone: str = Field(min_length=6, max_length=32)
    # Optional for member-only identities; mandatory and verified against the
    # staff profile when the resolved person has an effective staff identity.
    phone_verification: str | None = Field(default=None, max_length=512)


class BindingRevokePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    wx_login_code: str = Field(min_length=1, max_length=512)


class FollowupRecordPayload(BaseModel):
    channel: str = Field(min_length=2, max_length=32)
    contacted_at: str = Field(min_length=10, max_length=64)
    outcome_code: str = Field(min_length=2, max_length=32)
    subject_statement: str | None = Field(default=None, max_length=2000)
    objective_facts: str | None = Field(default=None, max_length=4000)
    staff_judgment: str | None = Field(default=None, max_length=2000)
    next_action: str | None = Field(default=None, max_length=2000)
    next_followup_at: str | None = Field(default=None, max_length=64)


class MobileCareRecordPayload(BaseModel):
    """Short mobile form mapped to an existing care or renewal fact."""

    model_config = ConfigDict(extra="forbid")

    channel: str = Field(min_length=2, max_length=32)
    situation: str = Field(min_length=1, max_length=2000)
    next_action: str | None = Field(default=None, max_length=2000)
    next_followup_at: str | None = Field(default=None, max_length=64)
    idempotency_key: str | None = Field(default=None, min_length=16, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")


class MobileRenewalCareRecordPayload(MobileCareRecordPayload):
    renewal_cycle_id: int = Field(ge=1)


class MobileBirthdayCarePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    due_date: str = Field(min_length=10, max_length=32)
    channel: str = Field(min_length=2, max_length=32)
    operation_item_id: int | None = Field(default=None, ge=1)


class MobileContactAccessPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    purpose: str = Field(default="移动端关爱联系", min_length=4, max_length=500)


def _ensure_enabled() -> None:
    if not get_settings().wechat_member_binding_enabled:
        raise HTTPException(404, "微信学员身份功能尚未开启")


def _session_token(
    credentials: HTTPAuthorizationCredentials | None,
) -> str:
    _ensure_enabled()
    if not credentials:
        raise HTTPException(401, "需要绑定微信身份")
    return credentials.credentials


@router.post("/member-bindings/verify")
def verify_binding(payload: MemberBindingVerifyPayload) -> dict:
    _ensure_enabled()
    try:
        data = verify_member_binding(
            code=payload.code,
            name=payload.name,
            phone=payload.phone,
        )
    except WeChatProviderError as exc:
        raise HTTPException(503, str(exc)) from exc
    except WeChatIdentityError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True, "data": data}


@router.post("/person-bindings/verify")
def verify_person_identity(payload: PersonBindingVerifyPayload) -> dict:
    """Bind one WeChat user to all currently effective identities of a person."""

    _ensure_enabled()
    try:
        data = verify_person_binding(
            wx_login_code=payload.wx_login_code,
            name=payload.name,
            phone=payload.phone,
            phone_verification=payload.phone_verification,
        )
    except WeChatProviderError as exc:
        raise HTTPException(503, str(exc)) from exc
    except WeChatIdentityError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True, "data": data}


@router.post("/staff-bindings/verify")
def verify_staff_identity(payload: StaffBindingVerifyPayload) -> dict:
    _ensure_enabled()
    try:
        data = verify_staff_binding(
            code=payload.code,
            username=payload.username,
            password=payload.password,
        )
    except WeChatProviderError as exc:
        raise HTTPException(503, str(exc)) from exc
    except WeChatIdentityError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True, "data": data}


@router.get("/me")
def wechat_me(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> dict:
    token = _session_token(credentials)
    try:
        data = resolve_wechat_session(token)
    except WeChatIdentityError as exc:
        raise HTTPException(401, str(exc)) from exc
    # The provider credential and binding id remain server-side details.
    return {
        "success": True,
        "data": {
            "member": data["member"],
            "identities": get_wechat_identity_context(data),
        },
    }


@router.get("/learning-summary")
def learning_summary(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> dict:
    """Return learning facts for the member resolved by the WeChat session."""

    token = _session_token(credentials)
    try:
        session = resolve_member_session(token)
        data = get_member_learning_summary(session["member_id"])
    except WeChatIdentityError as exc:
        raise HTTPException(401, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(401, str(exc)) from exc
    return {"success": True, "data": data}


class TeachingGoalResponsePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    binding_id: int = Field(ge=1)
    code: str = Field(min_length=1, max_length=64)
    decision: Literal["yes", "no", "later"]


@router.get("/teaching-goals")
def teaching_goals(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> dict:
    token = _session_token(credentials)
    try:
        session = resolve_member_session(token)
    except WeChatIdentityError as exc:
        raise HTTPException(401, str(exc)) from exc
    return {"success": True, "data": get_member_goals(session["member_id"])}


@router.put("/teaching-goals/response")
def teaching_goal_response(
    payload: TeachingGoalResponsePayload,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> dict:
    token = _session_token(credentials)
    try:
        session = resolve_member_session(token)
        save_member_goal(session["member_id"], payload.binding_id, payload.code, payload.decision)
    except WeChatIdentityError as exc:
        raise HTTPException(401, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True}


@router.get("/participation-history")
def participation_history(
    year: str | None = Query(default=None, min_length=4, max_length=4, pattern=r"^[1-9][0-9]{3}$"),
    kind: Literal["learning", "activity"] = "learning",
    page: int = Query(default=1, ge=1, le=1_000_000),
    page_size: int = Query(default=20, ge=1, le=50),
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> dict:
    """Return participation belonging only to the bound session member."""
    selected_year = int(year) if year is not None else None
    if selected_year is not None and selected_year < 1900:
        raise HTTPException(422, "年份须为1900至9999之间的四位年份")
    token = _session_token(credentials)
    try:
        session = resolve_member_session(token)
        data = get_member_participation_history(
            session["member_id"], year=selected_year, kind=kind,
            page=page, page_size=page_size,
        )
    except (WeChatIdentityError, ValueError) as exc:
        raise HTTPException(401, str(exc)) from exc
    return {"success": True, "data": data}


@router.get("/credit-summary")
def credit_summary(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> dict:
    """Return posted ledger totals and recent entries for the bound member."""

    token = _session_token(credentials)
    try:
        session = resolve_member_session(token)
        data = get_member_credit_summary(session["member_id"])
    except WeChatIdentityError as exc:
        raise HTTPException(401, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(401, str(exc)) from exc
    return {"success": True, "data": data}


@router.get("/credit-entries")
def credit_entries(
    limit: int = Query(default=20, ge=1, le=50),
    offset: int = Query(default=0, ge=0, le=9223372036854775807),
    snapshot_id: int | None = Query(default=None, ge=0, le=9223372036854775807),
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> dict:
    token = _session_token(credentials)
    try:
        session = resolve_member_session(token)
        data = get_member_credit_entries(session["member_id"], limit=limit, offset=offset, snapshot_id=snapshot_id)
    except (WeChatIdentityError, ValueError) as exc:
        raise HTTPException(401, str(exc)) from exc
    return {"success": True, "data": data}


@router.get("/credit-entries/{entry_id}")
def credit_entry(
    entry_id: int = PathParam(gt=0, le=9223372036854775807),
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> dict:
    token = _session_token(credentials)
    try:
        session = resolve_member_session(token)
        data = get_member_credit_entry(session["member_id"], entry_id)
    except MemberCreditEntryNotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    except (WeChatIdentityError, ValueError) as exc:
        raise HTTPException(401, str(exc)) from exc
    return {"success": True, "data": data}


@router.get("/volunteer-services")
def volunteer_services(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> dict:
    """Return current volunteer identity independently of study-meeting context."""

    token = _session_token(credentials)
    try:
        session = resolve_member_session(token)
        data = get_member_volunteer_services(session["member_id"])
    except WeChatIdentityError as exc:
        raise HTTPException(401, str(exc)) from exc
    return {"success": True, "data": data}


@router.get("/volunteer-history")
def volunteer_history(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> dict:
    """Return the current member's privacy-safe formal volunteer history."""

    token = _session_token(credentials)
    try:
        session = resolve_member_session(token)
        data = get_member_volunteer_history(session["member_id"])
    except WeChatIdentityError as exc:
        raise HTTPException(401, str(exc)) from exc
    return {"success": True, "data": data}


def _volunteer_attendance_member(credentials):
    try:
        return resolve_member_session(_session_token(credentials))["member_id"]
    except WeChatIdentityError as exc:
        raise HTTPException(401, str(exc)) from exc


@router.get("/volunteer-class-meetings/context")
def volunteer_class_attendance_context(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)):
    from app.services import volunteer_class_attendance as service
    return {"success": True, "data": _operation_call(service.context, _volunteer_attendance_member(credentials))}


@router.get("/volunteer-class-meetings")
def volunteer_class_meetings(
    month: str = Query(pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
    day: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    class_org_unit_id: str | None = Query(default=None, max_length=128),
    page: int = Query(default=1, ge=1, le=100),
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
):
    from app.services import volunteer_class_attendance as service
    return {"success": True, "data": _operation_call(service.meetings, _volunteer_attendance_member(credentials),
        month=month, day=day, class_id=class_org_unit_id, page=page)}


@router.get("/volunteer-class-meetings/{event_id}")
def volunteer_class_attendance_detail(
    event_id: str = PathParam(min_length=1, max_length=128),
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
):
    from app.services import volunteer_class_attendance as service
    return {"success": True, "data": _operation_call(service.snapshot, _volunteer_attendance_member(credentials), event_id)}


@router.post("/member-bindings/resume")
def resume_binding(payload: BindingRevokePayload) -> dict:
    try:
        data = resume_binding_by_wechat_code(payload.wx_login_code)
    except WeChatProviderError as exc:
        raise HTTPException(503, str(exc)) from exc
    except WeChatIdentityError as exc:
        raise HTTPException(401, str(exc)) from exc
    return {"success": True, "data": data}


@router.post("/member-bindings/revoke")
def revoke_binding(
    payload: BindingRevokePayload | None = None,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> dict:
    try:
        data = (
            revoke_binding_by_wechat_code(payload.wx_login_code)
            if payload is not None
            else revoke_member_binding(_session_token(credentials))
        )
    except WeChatProviderError as exc:
        raise HTTPException(503, str(exc)) from exc
    except WeChatIdentityError as exc:
        raise HTTPException(401, str(exc)) from exc
    return {"success": True, "data": data}


def _operation_session(
    credentials: HTTPAuthorizationCredentials | None,
) -> dict:
    token = _session_token(credentials)
    try:
        return resolve_wechat_session(token)
    except WeChatIdentityError as exc:
        raise HTTPException(401, str(exc)) from exc


def _operation_call(function, session: dict, *args, **kwargs):
    try:
        return function(session, *args, **kwargs)
    except WeChatIdentityError as exc:
        raise HTTPException(404, str(exc)) from exc
    except SigninEngineError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/operations/workbench")
def operations_workbench(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> dict:
    return {"success": True, "data": _operation_call(wechat_operations.operation_workbench, _operation_session(credentials))}


@router.get("/operations/today-actions")
def operations_today_actions(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> dict:
    return {"success": True, "data": _operation_call(wechat_operations.today_actions, _operation_session(credentials))}


@router.get("/operations/member-search")
def operations_member_search(
    keyword: str | None = Query(default=None, min_length=1, max_length=100),
    # ``name`` remains accepted for the already released early mobile route.
    name: str | None = Query(default=None, min_length=1, max_length=100),
    limit: int = Query(default=20, ge=1, le=50),
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> dict:
    query = (keyword or name or "").strip()
    if not query:
        raise HTTPException(400, "请输入姓名或手机号后4位")
    return {
        "success": True,
        "data": _operation_call(
            wechat_operations.member_search,
            _operation_session(credentials),
            keyword=query,
            limit=limit,
        ),
    }


@router.get("/operations/members/{member_id}")
def operations_member_detail(
    member_id: int,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> dict:
    return {
        "success": True,
        "data": _operation_call(
            wechat_operations.member_detail,
            _operation_session(credentials),
            member_id=member_id,
        ),
    }


@router.post("/operations/members/{member_id}/care-records")
def operations_record_member_care(
    member_id: int,
    payload: MobileCareRecordPayload,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> dict:
    return {
        "success": True,
        "data": _operation_call(
            wechat_operations.record_care,
            _operation_session(credentials),
            member_id=member_id,
            **payload.model_dump(),
        ),
    }


@router.post("/operations/members/{member_id}/renewal-care-records")
def operations_record_renewal_care(
    member_id: int,
    payload: MobileRenewalCareRecordPayload,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> dict:
    return {
        "success": True,
        "data": _operation_call(
            wechat_operations.record_renewal_care,
            _operation_session(credentials),
            member_id=member_id,
            **payload.model_dump(),
        ),
    }


class MobileAnniversaryPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    due_date: date
    memory_ids: list[str] = Field(default_factory=list, max_length=3)


@router.get("/operations/members/{member_id}/anniversary-care")
def operations_anniversary_care(
    member_id: int, due_date: date,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> dict:
    return {"success": True, "data": _operation_call(
        wechat_operations.manage_mobile_anniversary, _operation_session(credentials),
        member_id=member_id, due_date=due_date,
    )}


@router.post("/operations/members/{member_id}/anniversary-care/{action}")
def operations_update_anniversary_care(
    member_id: int, action: Literal["preview", "review", "regenerate", "sent"], payload: MobileAnniversaryPayload,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> dict:
    return {"success": True, "data": _operation_call(
        wechat_operations.manage_mobile_anniversary, _operation_session(credentials),
        member_id=member_id, action=action, **payload.model_dump(),
    )}


@router.post("/operations/members/{member_id}/birthday-care")
def operations_complete_birthday_care(
    member_id: int,
    payload: MobileBirthdayCarePayload,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> dict:
    return {
        "success": True,
        "data": _operation_call(
            wechat_operations.complete_mobile_birthday_care,
            _operation_session(credentials),
            member_id=member_id,
            **payload.model_dump(),
        ),
    }


@router.post("/operations/members/{member_id}/contact-access")
def operations_member_contact_access(
    member_id: int,
    payload: MobileContactAccessPayload,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> dict:
    return {
        "success": True,
        "data": _operation_call(
            wechat_operations.reveal_member_contact,
            _operation_session(credentials),
            member_id=member_id,
            **payload.model_dump(),
        ),
    }


@router.get("/operations/renewal-watch")
def operations_renewal_watch(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> dict:
    return {
        "success": True,
        "data": _operation_call(
            wechat_operations.renewal_watch,
            _operation_session(credentials),
        ),
    }


@router.get("/operations/followup-tasks")
def operations_followup_tasks(
    status: str | None = None,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> dict:
    return {
        "success": True,
        "data": _operation_call(
            wechat_operations.followup_tasks,
            _operation_session(credentials),
            status=status,
        ),
    }


@router.post("/operations/followup-tasks/{task_id}/records")
def operations_record_followup(
    task_id: int,
    payload: FollowupRecordPayload,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> dict:
    return {
        "success": True,
        "data": _operation_call(
            wechat_operations.record_followup,
            _operation_session(credentials),
            task_id=task_id,
            **payload.model_dump(),
        ),
    }


@router.get("/operations/study-meetings")
def operations_study_meetings(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> dict:
    return {
        "success": True,
        "data": _operation_call(
            wechat_operations.study_meeting_records,
            _operation_session(credentials),
        ),
    }


@router.get("/learning-resources")
def learning_resources(
    year: int | None = Query(default=None, ge=1, le=3),
    month: int | None = Query(default=None, ge=1, le=12),
    committee: bool = False,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> dict:
    from app.services.learning_resources import resource_catalog, month_resources, committee_resources
    token = _session_token(credentials)
    try:
        session = resolve_member_session(token)
    except (WeChatIdentityError, ValueError) as exc:
        raise HTTPException(401, str(exc)) from exc
    if committee:
        services = get_member_volunteer_services(session["member_id"])
        return {"success": True, "data": committee_resources(services)}
    if (year is None) != (month is None):
        raise HTTPException(422, "请同时选择学习年度和月份")
    data = month_resources(year, month) if year is not None else resource_catalog()
    return {"success": True, "data": data}
