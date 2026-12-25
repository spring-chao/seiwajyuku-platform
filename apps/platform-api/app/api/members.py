from __future__ import annotations

from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import PlainTextResponse, Response
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.api.auth import require_permission
from app.services.anniversary_care import (
    generate_anniversary_draft,
    list_anniversary_care,
    list_anniversary_workflow,
    process_anniversary_care,
)
from app.services.birthday_calendar import LUNAR_BIRTHDAY_PATTERN, lunar_month_options
from app.services.members import (
    create_member,
    create_sensitive_export,
    can_access_member,
    download_sensitive_export,
    get_member_change_history,
    get_member_detail,
    get_member_edit_profile,
    member_visit_image,
    get_member_enterprise_detail,
    get_member_timeline,
    list_member_org_catalog,
    list_members_page,
    normal_export_csv,
    record_member_service_signal_feedback,
    reveal_contact,
)
from app.services.birthday_greetings import (
    generate_birthday_greeting_draft,
    get_birthday_greeting_context,
)
from app.services.iam import accessible_org_ids
from app.db import fetch_all, fetch_one
from app.services.volunteer_positions import (
    change_member_volunteer_appointment_status,
    create_member_volunteer_appointment,
    list_member_volunteer_appointments,
    list_volunteer_positions,
)
from app.services.legacy_volunteer_adoption import (
    LEGACY_POSITION_AUTO_ADOPT_CONFIRMATION,
    apply_legacy_volunteer_adoption,
    preview_legacy_volunteer_adoption,
)


router = APIRouter(prefix="/api/v1", tags=["members-privacy"])


class GroupAssignment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    member_id: StrictInt = Field(gt=0)
    group_org_unit_id: str = Field(min_length=1, max_length=64)


class GroupReassignmentPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    class_org_unit_id: str = Field(min_length=1, max_length=64)
    assignments: list[GroupAssignment] = Field(min_length=1, max_length=500)


class GroupReassignmentApplyPayload(GroupReassignmentPayload):
    preview_fingerprint: str = Field(pattern="^[a-f0-9]{64}$")
    reason: str = Field(min_length=1, max_length=1000)


@router.get("/members/group-reassignment/roster")
def group_reassignment_roster(class_org_unit_id: str = Query(min_length=1, max_length=64),
                              user: dict = Depends(require_permission("members:manage"))) -> dict:
    from app.services.member_group_reassignment import group_reassignment_roster as roster
    try:
        return {"success": True, "data": roster(actor_user_id=user["id"], class_org_unit_id=class_org_unit_id)}
    except (ValueError, PermissionError) as exc:
        raise HTTPException(403 if isinstance(exc, PermissionError) else 400, str(exc)) from exc


@router.post("/members/group-reassignment/preview")
def preview_group_reassignment(payload: GroupReassignmentPayload,
                               user: dict = Depends(require_permission("members:manage"))) -> dict:
    from app.services.member_group_reassignment import preview_group_reassignment as preview
    try:
        return {"success": True, "data": preview(actor_user_id=user["id"], **payload.model_dump())}
    except (ValueError, PermissionError) as exc:
        raise HTTPException(403 if isinstance(exc, PermissionError) else 400, str(exc)) from exc


@router.post("/members/group-reassignment/apply")
def apply_group_reassignment(payload: GroupReassignmentApplyPayload,
                             user: dict = Depends(require_permission("members:manage"))) -> dict:
    from app.services.member_group_reassignment import apply_group_reassignment as apply
    try:
        return {"success": True, "data": apply(actor_user_id=user["id"], **payload.model_dump())}
    except (ValueError, PermissionError) as exc:
        raise HTTPException(403 if isinstance(exc, PermissionError) else 400, str(exc)) from exc


class MemberCreatePayload(BaseModel):
    member_code: str | None = Field(default=None, min_length=2, max_length=128)
    name: str = Field(min_length=1, max_length=255)
    org_unit_id: str
    development_org_unit_id: str | None = None
    phone: str | None = None
    company_name: str | None = None
    gender: str | None = Field(default=None, max_length=32)
    district: str | None = Field(default=None, max_length=255)
    company_address: str | None = Field(default=None, max_length=1000)
    class_name: str | None = Field(default=None, max_length=255)
    class_committee_name: str | None = Field(default=None, max_length=255)
    group_name: str | None = Field(default=None, max_length=255)
    class_org_unit_id: str | None = None
    group_org_unit_id: str | None = None
    birthday: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    birthday_lunar: str | None = Field(default=None, pattern=LUNAR_BIRTHDAY_PATTERN)
    join_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    study_start_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    membership_years: float | None = Field(default=None, ge=0, le=100)
    renewal_month: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}$")
    renewal_month_overridden: bool | None = None
    status: str = Field(default="ACTIVE", pattern="^(ACTIVE|INACTIVE|SUSPENDED)$")
    position: str | None = Field(default=None, max_length=255)
    referrer: str | None = Field(default=None, max_length=255)
    referrer_center: str | None = Field(default=None, max_length=255)
    industry_category: str | None = Field(default=None, max_length=255)
    industry: str | None = Field(default=None, max_length=255)
    company_products: str | None = Field(default=None, max_length=4000)
    annual_sales: str | None = Field(default=None, max_length=255)
    employee_count: int | None = Field(default=None, ge=0, le=10000000)
    company_size: str | None = Field(default=None, max_length=255)
    profit_margin: str | None = Field(default=None, max_length=64)
    political_status: str | None = Field(default=None, max_length=32)
    social_role: str | None = Field(default=None, max_length=255)
    email: str | None = Field(default=None, max_length=255)
    invoice_type: str | None = Field(default=None, max_length=64)
    invoice_title: str | None = Field(default=None, max_length=500)
    invoice_tax_id: str | None = Field(default=None, max_length=255)
    goal_years: str | None = Field(default=None, max_length=64)
    revenue_growth_target: str | None = Field(default=None, max_length=255)
    profit_growth_target: str | None = Field(default=None, max_length=255)
    notes: str | None = Field(default=None, max_length=4000)


class ContactAccessPayload(BaseModel):
    task_id: int
    purpose: str = Field(min_length=4, max_length=500)
    client_reference: str | None = Field(default=None, max_length=255)


class MemberUpdatePayload(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    status: str | None = Field(default=None, pattern="^(ACTIVE|INACTIVE|SUSPENDED)$")
    phone: str | None = Field(default=None, pattern=r"^$|^1\d{10}$")
    company_name: str | None = Field(default=None, max_length=500)
    gender: str | None = Field(default=None, max_length=32)
    district: str | None = Field(default=None, max_length=255)
    company_address: str | None = Field(default=None, max_length=1000)
    birthday: str | None = Field(default=None, pattern=r"^$|^\d{4}-\d{2}-\d{2}$")
    birthday_lunar: str | None = Field(default=None, pattern=LUNAR_BIRTHDAY_PATTERN)
    join_date: str | None = Field(default=None, pattern=r"^$|^\d{4}-\d{2}-\d{2}$")
    study_start_date: str | None = Field(default=None, pattern=r"^$|^\d{4}-\d{2}-\d{2}$")
    membership_years: float | None = Field(default=None, ge=0, le=100)
    renewal_month: str | None = Field(default=None, pattern=r"^$|^\d{4}-\d{2}$")
    renewal_month_overridden: bool | None = None
    position: str | None = Field(default=None, max_length=255)
    referrer: str | None = Field(default=None, max_length=255)
    referrer_center: str | None = Field(default=None, max_length=255)
    industry_category: str | None = Field(default=None, max_length=255)
    industry: str | None = Field(default=None, max_length=255)
    company_products: str | None = Field(default=None, max_length=4000)
    annual_sales: str | None = Field(default=None, max_length=255)
    employee_count: int | None = Field(default=None, ge=0, le=10000000)
    company_size: str | None = Field(default=None, max_length=255)
    profit_margin: str | None = Field(default=None, max_length=64)
    political_status: str | None = Field(default=None, max_length=32)
    social_role: str | None = Field(default=None, max_length=255)
    email: str | None = Field(default=None, max_length=255)
    invoice_type: str | None = Field(default=None, max_length=64)
    invoice_title: str | None = Field(default=None, max_length=500)
    invoice_tax_id: str | None = Field(default=None, max_length=255)
    goal_years: str | None = Field(default=None, max_length=64)
    revenue_growth_target: str | None = Field(default=None, max_length=255)
    profit_growth_target: str | None = Field(default=None, max_length=255)
    notes: str | None = Field(default=None, max_length=4000)
    org_unit_id: str | None = None
    development_org_unit_id: str | None = None
    class_org_unit_id: str | None = None
    group_org_unit_id: str | None = None
    current_volunteer_position_key: str | None = Field(default=None, max_length=64)


class MemberMergePayload(BaseModel):
    survivor_member_id: int
    reason: str = Field(min_length=6, max_length=1000)


class SensitiveExportPayload(BaseModel):
    purpose: str = Field(min_length=6, max_length=1000)
    second_confirmed: bool


class MemberServiceSignalFeedbackPayload(BaseModel):
    rule_version: str = Field(min_length=1, max_length=64)
    status: str = Field(
        pattern="^(CONFIRMED_VALID|NOT_APPLICABLE|DATA_CORRECTED)$"
    )


class BirthdayGreetingDraftPayload(BaseModel):
    selected_memory_ids: list[str] = Field(default_factory=list, max_length=4)
    tone: Literal["standard", "warm", "concise"] = "warm"


class MemberVolunteerAppointmentPayload(BaseModel):
    position_key: str = Field(min_length=3, max_length=64)
    org_unit_id: str = Field(min_length=1, max_length=64)
    # The current post is controlled by the member's roster status and the
    # post state. The system records creation/end operations for history; it
    # does not accept a business term or automatic expiry here.
    confirmation_note: str | None = Field(default=None, max_length=1000)


class MemberVolunteerAppointmentStatusPayload(BaseModel):
    status: Literal["SUSPENDED", "ENDED", "REVOKED"]
    reason: str | None = Field(default=None, max_length=1000)


class LegacyVolunteerAdoptionApplyPayload(BaseModel):
    preview_fingerprint: str = Field(min_length=64, max_length=64)
    member_ids: list[int] = Field(default_factory=list, max_length=10000)
    confirmation: str = Field(
        min_length=len(LEGACY_POSITION_AUTO_ADOPT_CONFIRMATION), max_length=128
    )


@router.post("/members")
def add_member(
    payload: MemberCreatePayload,
    user: dict = Depends(require_permission("members:manage")),
) -> dict:
    try:
        member_id = create_member(user["id"], **payload.model_dump())
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True, "data": {"id": member_id}}


@router.patch("/members/{member_id}")
def edit_member(
    member_id: int,
    payload: MemberUpdatePayload,
    user: dict = Depends(require_permission("members:manage")),
) -> dict:
    from app.services.members import update_member

    try:
        update_member(
            user["id"], member_id, payload.model_dump(exclude_unset=True)
        )
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True, "data": {"id": member_id}}


@router.post("/members/{member_id}/merge")
def merge_member(
    member_id: int,
    payload: MemberMergePayload,
    user: dict = Depends(require_permission("members:manage")),
) -> dict:
    from app.services.members import merge_members

    try:
        merge_members(
            user["id"], payload.survivor_member_id, member_id, payload.reason
        )
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {
        "success": True,
        "data": {
            "survivor_member_id": payload.survivor_member_id,
            "merged_member_id": member_id,
        },
    }


@router.get("/members/org-catalog")
def member_org_catalog(
    user: dict = Depends(require_permission("members:read")),
) -> dict:
    try:
        data = list_member_org_catalog(user["id"])
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    return {"success": True, "data": data}


@router.get("/members/birthday-calendar/lunar-months")
def birthday_lunar_months(
    year: int = Query(ge=1900, le=2100),
    user: dict = Depends(require_permission("members:manage")),
) -> dict:
    return {"success": True, "data": lunar_month_options(year)}


@router.get("/members")
def members(
    org_unit_id: str | None = None,
    shuku_org_unit_id: str | None = None,
    management_org_unit_id: str | None = None,
    class_org_unit_id: str | None = None,
    group_org_unit_id: str | None = None,
    status: str = Query("ACTIVE"),
    keyword: str | None = Query(None, max_length=100),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_permission("members:read")),
) -> dict:
    # ``org_unit_id`` remains a compatibility alias for existing callers; the
    # new UI uses the explicit management-unit filter.
    management_org_unit_id = management_org_unit_id or org_unit_id
    try:
        data = list_members_page(
            user["id"],
            shuku_org_unit_id=shuku_org_unit_id,
            management_org_unit_id=management_org_unit_id,
            class_org_unit_id=class_org_unit_id,
            group_org_unit_id=group_org_unit_id,
            status=status,
            keyword=keyword,
            page=page,
            page_size=page_size,
        )
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True, "data": data}


@router.get("/volunteer-position-catalog")
def volunteer_position_catalog(
    user: dict = Depends(require_permission("members:detail_view")),
) -> dict:
    try:
        data = list_volunteer_positions(active_only=True)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    return {"success": True, "data": data}


@router.get("/volunteer-legacy-adoption/preview")
def volunteer_legacy_adoption_preview(
    user: dict = Depends(require_permission("members:manage")),
) -> dict:
    """Build a scoped, read-only legacy volunteer adoption preview."""
    try:
        data = preview_legacy_volunteer_adoption(user["id"])
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    return {"success": True, "data": data}


@router.post("/volunteer-legacy-adoption/apply")
def volunteer_legacy_adoption_apply(
    payload: LegacyVolunteerAdoptionApplyPayload,
    user: dict = Depends(require_permission("members:manage")),
) -> dict:
    """Apply only the explicitly previewed IDs after the write gate and confirmation."""
    try:
        data = apply_legacy_volunteer_adoption(
            user["id"],
            preview_fingerprint=payload.preview_fingerprint,
            member_ids=payload.member_ids,
            confirmation=payload.confirmation,
        )
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True, "data": data}


@router.get("/members/{member_id}/volunteer-appointments")
def member_volunteer_appointments(
    member_id: int,
    user: dict = Depends(require_permission("members:detail_view")),
) -> dict:
    try:
        data = list_member_volunteer_appointments(user["id"], member_id)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"success": True, "data": data}


@router.post("/members/{member_id}/volunteer-appointments")
def add_member_volunteer_appointment(
    member_id: int,
    payload: MemberVolunteerAppointmentPayload,
    user: dict = Depends(require_permission("members:manage")),
) -> dict:
    try:
        data = create_member_volunteer_appointment(
            user["id"], member_id, **payload.model_dump()
        )
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True, "data": data}


@router.post("/members/{member_id}/volunteer-appointments/{appointment_id}/status")
def update_member_volunteer_appointment_status(
    member_id: int,
    appointment_id: int,
    payload: MemberVolunteerAppointmentStatusPayload,
    user: dict = Depends(require_permission("members:manage")),
) -> dict:
    try:
        data = change_member_volunteer_appointment_status(
            user["id"], member_id, appointment_id, **payload.model_dump()
        )
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True, "data": data}


@router.post("/members/{member_id}/contact-access")
def contact_access(
    member_id: int,
    payload: ContactAccessPayload,
    user: dict = Depends(require_permission("contact:reveal")),
) -> dict:
    try:
        data = reveal_contact(
            member_id=member_id,
            task_id=payload.task_id,
            actor_user_id=user["id"],
            purpose=payload.purpose,
            client_reference=payload.client_reference,
        )
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True, "data": data}


class EnterpriseDetailPayload(BaseModel):
    purpose: str = Field(min_length=4, max_length=500)


@router.get("/members/{member_id}/detail")
def member_detail(
    member_id: int,
    user: dict = Depends(require_permission("members:detail_view")),
) -> dict:
    """返回学长基本资料（手机号脱敏，不含企业敏感财务数据）。"""
    try:
        data = get_member_detail(member_id, user["id"])
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True, "data": data}


@router.get("/members/{member_id}/edit-profile")
def member_edit_profile(
    member_id: int,
    user: dict = Depends(require_permission("members:manage")),
) -> dict:
    """Return the current editable profile for a scoped, audited operation."""
    try:
        data = get_member_edit_profile(member_id, user["id"])
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"success": True, "data": data}


class MemberVisitRequest(BaseModel):
    recipient: Literal["CLASS_TEACHER", "DIRECTOR"]
    confirmed: Literal[True]


@router.post("/members/{member_id}/visit-image-data")
def export_member_image(member_id: int, payload: MemberVisitRequest, response: Response,
                        user: dict = Depends(require_permission("members:manage"))) -> dict:
    response.headers["Cache-Control"] = "private, no-store"
    try:
        return {"success": True, "data": member_visit_image(member_id, user["id"], payload.recipient)}
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/members/{member_id}/change-history")
def member_change_history(
    member_id: int,
    user: dict = Depends(require_permission("members:detail_view")),
) -> dict:
    try:
        data = get_member_change_history(member_id, user["id"])
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True, "data": data}


@router.get("/members/{member_id}/timeline")
def member_timeline(
    member_id: int,
    limit: int = Query(default=100, ge=1, le=200),
    user: dict = Depends(require_permission("members:detail_view")),
) -> dict:
    try:
        data = get_member_timeline(member_id, user["id"], limit=limit)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True, "data": data}


class AnniversaryWorkflowPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    due_date: date
    memory_ids: list[str] = Field(default_factory=list, max_length=3)


@router.get("/members/anniversary-care")
def anniversary_workflow_list(user: dict = Depends(require_permission("members:detail_view"))) -> dict:
    return {"success": True, "data": list_anniversary_workflow(user["id"])}


def _anniversary_workflow_action(member_id, user, *, due_date, action="view", memory_ids=()):
    member = fetch_one("SELECT org_unit_id FROM members WHERE id=? AND status='ACTIVE'", (member_id,))
    if not member:
        raise HTTPException(400, "在册学长不存在")

    def authorized(permission):
        return permission in user["permissions"] and can_access_member(
            member_id, member["org_unit_id"], accessible_org_ids(user["id"], permission)
        )

    if not authorized("members:detail_view"):
        raise HTTPException(403, "学长不在当前周年关怀授权范围内")
    try:
        data = process_anniversary_care(
            member_id, user["id"], due_date=due_date,
            may_read_memories=authorized("members:read"), may_manage=authorized("followups:manage"),
            action=action, memory_ids=memory_ids,
        )
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True, "data": data}


@router.get("/members/{member_id}/anniversary-care")
def anniversary_workflow_detail(
    member_id: int, due_date: date, user: dict = Depends(require_permission("members:detail_view"))
) -> dict:
    return _anniversary_workflow_action(member_id, user, due_date=due_date)


@router.post("/members/{member_id}/anniversary-care/{action}")
def anniversary_workflow_update(
    member_id: int, action: Literal["preview", "review", "regenerate", "sent"], payload: AnniversaryWorkflowPayload,
    user: dict = Depends(require_permission("members:detail_view")),
) -> dict:
    return _anniversary_workflow_action(member_id, user, action=action, **payload.model_dump())


@router.get("/members/anniversary-care/today")
def anniversary_care_today(user: dict = Depends(require_permission("members:detail_view"))) -> dict:
    return {"success": True, "data": list_anniversary_care(user["id"])}


@router.post("/members/{member_id}/anniversary-greeting-draft")
def anniversary_greeting_draft(
    member_id: int, user: dict = Depends(require_permission("members:detail_view"))
) -> dict:
    try:
        data = generate_anniversary_draft(member_id, user)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True, "data": data}


@router.get("/members/{member_id}/birthday-greeting-context")
def birthday_greeting_context(
    member_id: int,
    user: dict = Depends(require_permission("members:detail_view")),
) -> dict:
    try:
        data = get_birthday_greeting_context(member_id, user["id"])
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"success": True, "data": data}


@router.post("/members/{member_id}/birthday-greeting-draft")
def birthday_greeting_draft(
    member_id: int,
    payload: BirthdayGreetingDraftPayload,
    user: dict = Depends(require_permission("members:detail_view")),
) -> dict:
    try:
        data = generate_birthday_greeting_draft(
            member_id,
            user["id"],
            selected_memory_ids=payload.selected_memory_ids,
            tone=payload.tone,
        )
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True, "data": data}


@router.post("/members/{member_id}/service-signals/{signal_code}/feedback")
def member_service_signal_feedback(
    member_id: int,
    signal_code: str,
    payload: MemberServiceSignalFeedbackPayload,
    user: dict = Depends(require_permission("members:manage")),
) -> dict:
    try:
        data = record_member_service_signal_feedback(
            member_id,
            user["id"],
            signal_code=signal_code,
            rule_version=payload.rule_version,
            feedback_status=payload.status,
        )
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True, "data": data}


@router.post("/members/{member_id}/enterprise-detail")
def enterprise_detail(
    member_id: int,
    payload: EnterpriseDetailPayload,
    user: dict = Depends(require_permission("members:enterprise_view")),
) -> dict:
    """返回企业敏感资料；完整手机号仍须通过有效联系任务临时查看。"""
    try:
        data = get_member_enterprise_detail(member_id, user["id"], payload.purpose)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True, "data": data}


@router.get("/exports/members")
def export_members(
    user: dict = Depends(require_permission("exports:normal")),
) -> PlainTextResponse:
    return PlainTextResponse(
        normal_export_csv(user["id"]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=members-masked.csv"},
    )


@router.get('/exports/members/fields')
def export_member_fields(user: dict = Depends(require_permission('exports:normal'))) -> dict:
    from app.services.member_exports import member_export_fields
    try:
        return {'success': True, 'data': member_export_fields(user['id'])}
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc


@router.get('/exports/members/workbook')
def export_member_workbook(fields: str = Query(min_length=1, max_length=2048),
                           layout: Literal['member', 'group'] = 'member',
                           purpose: str = Query(default='', max_length=500),
                           shuku_org_unit_id: str | None = None,
                           management_org_unit_id: str | None = None,
                           class_org_unit_id: str | None = None,
                           group_org_unit_id: str | None = None,
                           status: Literal['ACTIVE', 'SUSPENDED', 'INACTIVE', 'ALL'] = 'ACTIVE',
                           keyword: str | None = Query(default=None, max_length=100),
                           user: dict = Depends(require_permission('exports:normal'))) -> Response:
    from app.services.member_exports import export_members_xlsx
    try:
        content = export_members_xlsx(user['id'], fields=fields.split(','), layout=layout, purpose=purpose,
            shuku_org_unit_id=shuku_org_unit_id, management_org_unit_id=management_org_unit_id,
            class_org_unit_id=class_org_unit_id, group_org_unit_id=group_org_unit_id, status=status, keyword=keyword)
    except (ValueError, PermissionError) as exc:
        raise HTTPException(403 if isinstance(exc, PermissionError) else 400, str(exc)) from exc
    return Response(content, media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                    headers={'Content-Disposition': 'attachment; filename="members.xlsx"', 'Cache-Control': 'private, no-store'})


class StaffMemberWorkbook(BaseModel):
    model_config = ConfigDict(extra='forbid')
    fields: list[str] = Field(min_length=1, max_length=50)
    purpose: str = Field(min_length=6, max_length=500)
    second_confirmed: Literal[True]
    shuku_org_unit_id: str | None = None
    management_org_unit_id: str | None = None
    class_org_unit_id: str | None = None
    group_org_unit_id: str | None = None
    status: Literal['ACTIVE', 'SUSPENDED', 'INACTIVE', 'ALL'] = 'ACTIVE'
    keyword: str | None = Field(default=None, max_length=100)


@router.post('/exports/members/staff-workbook')
def export_staff_member_workbook(payload: StaffMemberWorkbook,
                                 user: dict = Depends(require_permission('exports:normal'))) -> Response:
    from app.services.member_exports import STAFF_FIELDS, export_members_xlsx
    if not STAFF_FIELDS.keys() & set(payload.fields):
        raise HTTPException(400, '请选择专职资料字段')
    try:
        content = export_members_xlsx(user['id'], **payload.model_dump())
    except (ValueError, PermissionError) as exc:
        raise HTTPException(403 if isinstance(exc, PermissionError) else 400, str(exc)) from exc
    return Response(content, media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                    headers={'Content-Disposition': 'attachment; filename="members-staff.xlsx"',
                             'Cache-Control': 'private, no-store'})


@router.post("/exports")
def create_export(
    payload: SensitiveExportPayload,
    user: dict = Depends(require_permission("exports:sensitive")),
) -> dict:
    try:
        job_id = create_sensitive_export(
            user["id"], payload.purpose, payload.second_confirmed
        )
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True, "data": {"id": job_id, "expires_in": 900}}


@router.get("/exports/{job_id}")
def download_export(
    job_id: int,
    user: dict = Depends(require_permission("exports:sensitive")),
) -> PlainTextResponse:
    try:
        content = download_sensitive_export(job_id, user["id"])
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    return PlainTextResponse(
        content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=sensitive-members-{job_id}.csv"},
    )


@router.get("/members/{member_id}/attendance-scores")
def member_attendance_scores(
    member_id: int,
    user: dict = Depends(require_permission("members:read")),
) -> dict:
    """Get attendance score detail for a member."""
    member = fetch_one("SELECT org_unit_id FROM members WHERE id=?", (member_id,))
    if not member:
        raise HTTPException(404, "学长不存在")
    allowed = accessible_org_ids(user["id"])
    if not can_access_member(member_id, member["org_unit_id"], allowed):
        raise HTTPException(403, "学长不在组织授权范围内")
    from app.services.attendance_scoring import member_scores
    scores = member_scores(member_id)
    total = sum(s["final_points"] for s in scores)
    return {
        "success": True,
        "data": {
            "member_id": member_id,
            "total_points": total,
            "records": scores,
        },
    }
