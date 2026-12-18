from __future__ import annotations

import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from zipfile import BadZipFile

from app.core.business_time import business_today
from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from openpyxl.utils.exceptions import InvalidFileException
from pydantic import BaseModel, Field

from app.api.auth import require_permission
from app.core.settings import get_settings
from app.services.renewals import (
    add_followup,
    apply_preview,
    create_cycle_from_member,
    get_action_card,
    list_assignees,
    list_cycle_coverage,
    list_cycles,
    list_stage_board,
    generate_care_draft,
    list_followups,
    list_overview,
    list_today_actions,
    preview_result_view,
    preview_workbook,
    rollback_import,
    save_preview,
    update_cycle,
)
from app.services.renewal_support_network import (
    create_renewal_support_request,
    update_renewal_support_request,
)
from app.services.renewal_reconciliation import list_member_status_reconciliation
from app.services.renewal_analytics import get_annual_renewal_analytics

router = APIRouter(prefix="/api/v1/renewals", tags=["renewals"])


class RenewalApplyPayload(BaseModel):
    renewal_year: int = Field(ge=2020, le=2100)
    confirmation: str


class RenewalRollbackPayload(BaseModel):
    confirmation: str


class RenewalCycleUpdatePayload(BaseModel):
    status: str | None = Field(default=None, max_length=64)
    phase: str | None = Field(default=None, max_length=32)
    result: str | None = Field(default=None, max_length=64)
    assigned_user_id: int | None = None


class RenewalFollowupPayload(BaseModel):
    channel: str
    summary: str = Field(min_length=4, max_length=4000)
    intention: str | None = Field(default=None, max_length=64)
    needs_support: bool = False
    next_action: str | None = Field(default=None, max_length=4000)
    next_followup_at: str | None = None


class RenewalCycleFromMemberPayload(BaseModel):
    renewal_year: int = Field(ge=2020, le=2100)
    confirmation: str


class RenewalSupportRequestPayload(BaseModel):
    supporter_role: Literal[
        "REFERRER",
        "GROUP_LEADER",
        "GROUP_COUNSELOR",
        "CLASS_TEACHER",
        "DEPUTY_CLASS_TEACHER",
        "CLASS_DEVELOPMENT",
        "CENTER_DEVELOPMENT",
    ]
    supporter_member_id: int | None = Field(default=None, ge=1)
    supporter_person_id: str | None = Field(default=None, max_length=64)
    supporter_name_snapshot: str = Field(min_length=1, max_length=128)


class RenewalSupportRequestUpdatePayload(BaseModel):
    status: Literal["REQUESTED", "FEEDBACK_RECEIVED", "CLOSED", "CANCELLED"] | None = None
    feedback_summary: str | None = Field(default=None, max_length=1000)
    next_action: str | None = Field(default=None, max_length=1000)


def _current_year() -> int:
    return business_today(datetime.now(UTC)).year

@router.get("/overview")
def overview(
    year: int | None = Query(default=None, ge=2020, le=2100),
    user: dict = Depends(require_permission("renewals:read")),
) -> dict:
    return {"success": True, "data": list_overview(user["id"], year)}


@router.get("/analytics/annual")
def annual_analytics(
    year: int | None = Query(default=None, ge=2020, le=2100),
    org_unit_id: str | None = None,
    user: dict = Depends(require_permission("renewals:read")),
) -> dict:
    try:
        data = get_annual_renewal_analytics(
            user["id"], year or _current_year(), org_unit_id=org_unit_id
        )
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True, "data": data}


@router.get("/reconciliation/member-status")
def member_status_reconciliation(
    org_unit_id: str | None = None,
    user: dict = Depends(require_permission("renewals:read")),
) -> dict:
    try:
        data = list_member_status_reconciliation(
            user["id"], org_unit_id=org_unit_id
        )
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    return {"success": True, "data": data}


@router.get("/actions/today")
def today_actions(
    year: int | None = Query(default=None, ge=2020, le=2100),
    org_unit_id: str | None = None,
    stage: str | None = None,
    reason: str | None = None,
    user: dict = Depends(require_permission("renewals:read")),
) -> dict:
    try:
        data = list_today_actions(
            user["id"],
            year,
            org_unit_id=org_unit_id,
            stage=stage,
            reason=reason,
        )
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True, "data": data}


@router.get("/cycles")
def cycles(
    year: int | None = Query(default=None, ge=2020, le=2100),
    status: str | None = None,
    org_unit_id: str | None = None,
    due_month: int | None = Query(default=None, ge=1, le=12),
    member_name: str | None = None,
    renewal_status: str = "UNRENEWED",
    include_past: bool = False,
    user: dict = Depends(require_permission("renewals:read")),
) -> dict:
    try:
        data = list_cycles(
            user["id"],
            year,
            status,
            org_unit_id=org_unit_id,
            due_month=due_month,
            member_name=member_name,
            renewal_status=renewal_status.strip().upper(),
            include_past=include_past,
            include_rescheduled=True,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True, "data": data}


@router.get("/coverage")
def coverage(
    year: int | None = Query(default=None, ge=2020, le=2100),
    org_unit_id: str | None = None,
    member_name: str | None = None,
    include_synced: bool = False,
    actionable_only: bool = True,
    limit: int = Query(default=200, ge=1, le=500),
    user: dict = Depends(require_permission("renewals:read")),
) -> dict:
    try:
        data = list_cycle_coverage(
            user["id"],
            year,
            org_unit_id=org_unit_id,
            member_name=member_name,
            include_synced=include_synced,
            actionable_only=actionable_only,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True, "data": data}


@router.post("/cycles/from-member/{member_id}")
def create_member_cycle(
    member_id: int,
    payload: RenewalCycleFromMemberPayload,
    user: dict = Depends(require_permission("renewals:manage")),
) -> dict:
    try:
        cycle_id = create_cycle_from_member(
            member_id,
            user["id"],
            renewal_year=payload.renewal_year,
            confirmation=payload.confirmation,
        )
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True, "data": {"id": cycle_id}}


@router.get("/assignees")
def assignees(
    org_unit_id: str | None = None,
    user: dict = Depends(require_permission("renewals:manage")),
) -> dict:
    try:
        data = list_assignees(user["id"], org_unit_id)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    return {"success": True, "data": data}

@router.post("/imports/preview")
async def import_preview(
    renewal_file: UploadFile = File(...), master_file: UploadFile = File(...),
    user: dict = Depends(require_permission("renewals:manage")),
) -> dict:
    if not all((item.filename or "").lower().endswith(".xlsx") for item in [renewal_file, master_file]):
        raise HTTPException(400, "续费名单和主档案都必须为 .xlsx 工作簿")
    content, master_content = await renewal_file.read(), await master_file.read()
    if max(len(content), len(master_content)) > 25 * 1024 * 1024:
        raise HTTPException(400, "工作簿超过 25MB 限制")
    with tempfile.TemporaryDirectory(prefix="seiwajyuku-renewal-") as directory:
        path = Path(directory) / "renewals.xlsx"; master_path = Path(directory) / "master.xlsx"
        path.write_bytes(content); master_path.write_bytes(master_content)
        try:
            preview = preview_workbook(path, master_path)
        except (ValueError, InvalidFileException, BadZipFile) as exc:
            raise HTTPException(400, str(exc)) from exc
    read_only = get_settings().deployment_read_only
    batch_id = None if read_only else save_preview(preview, user["id"])
    result = preview_result_view(preview)
    return {
        "success": True,
        "data": {
            "batch_id": batch_id,
            "persisted": not read_only,
            **result,
        },
    }


@router.post("/imports/{batch_id}/apply")
def apply_import(
    batch_id: int,
    payload: RenewalApplyPayload,
    user: dict = Depends(require_permission("renewals:manage")),
) -> dict:
    try:
        data = apply_preview(batch_id, user["id"], payload.renewal_year, payload.confirmation)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True, "data": data}


@router.post("/imports/{batch_id}/rollback")
def rollback_import_batch(
    batch_id: int,
    payload: RenewalRollbackPayload,
    user: dict = Depends(require_permission("renewals:manage")),
) -> dict:
    try:
        data = rollback_import(batch_id, user["id"], payload.confirmation)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True, "data": data}


@router.patch("/cycles/{cycle_id}")
def edit_cycle(
    cycle_id: int,
    payload: RenewalCycleUpdatePayload,
    user: dict = Depends(require_permission("renewals:manage")),
) -> dict:
    try:
        data = update_cycle(
            cycle_id, user["id"], **payload.model_dump(exclude_unset=True)
        )
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True, "data": data}


@router.get("/cycles/{cycle_id}/action-card")
def action_card(
    cycle_id: int,
    user: dict = Depends(require_permission("renewals:read")),
) -> dict:
    try:
        data = get_action_card(cycle_id, user["id"])
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True, "data": data}


@router.get("/cycles/{cycle_id}/followups")
def cycle_followups(
    cycle_id: int,
    user: dict = Depends(require_permission("renewals:read")),
) -> dict:
    try:
        data = list_followups(cycle_id, user["id"])
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True, "data": data}


@router.post("/cycles/{cycle_id}/followups")
def create_cycle_followup(
    cycle_id: int,
    payload: RenewalFollowupPayload,
    user: dict = Depends(require_permission("renewals:manage")),
) -> dict:
    try:
        followup_id = add_followup(cycle_id, user["id"], **payload.model_dump())
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True, "data": {"id": followup_id}}


@router.post("/cycles/{cycle_id}/support-requests")
def create_cycle_support_request(
    cycle_id: int,
    payload: RenewalSupportRequestPayload,
    user: dict = Depends(require_permission("renewals:manage")),
) -> dict:
    try:
        data = create_renewal_support_request(
            cycle_id,
            user["id"],
            **payload.model_dump(),
        )
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True, "data": data}


@router.patch("/cycles/{cycle_id}/support-requests/{request_id}")
def edit_cycle_support_request(
    cycle_id: int,
    request_id: int,
    payload: RenewalSupportRequestUpdatePayload,
    user: dict = Depends(require_permission("renewals:manage")),
) -> dict:
    try:
        data = update_renewal_support_request(
            cycle_id,
            request_id,
            user["id"],
            **payload.model_dump(exclude_unset=True),
        )
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"success": True, "data": data}


@router.get('/stage-board')
def stage_board(year:int|None=Query(None,ge=2020,le=2100),org_unit_id:str|None=None,member_name:str|None=None,user:dict=Depends(require_permission('renewals:read'))):
    return {'success':True,'data':list_stage_board(user['id'],year,org_unit_id=org_unit_id,member_name=member_name)}

@router.post('/cycles/{cycle_id}/care-draft')
def care_draft(cycle_id:int,user:dict=Depends(require_permission('renewals:read'))):
    try:return {'success':True,'data':generate_care_draft(cycle_id,user['id'])}
    except PermissionError as exc:raise HTTPException(403,str(exc)) from exc
    except ValueError as exc:raise HTTPException(400,str(exc)) from exc
