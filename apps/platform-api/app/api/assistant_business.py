"""Read-only projections for Xiaoshu. No question text or model calls."""
from collections import Counter
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from app.api.auth import require_any_permission, require_permission
from app.api.knowledge import envelope
from app.services import enrollment, followups, member_care_actions, plans, renewals
from app.services import staff_management, study_meetings, volunteer_management

router = APIRouter(prefix="/api/v1/knowledge/business", tags=["knowledge"])


def _read(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except PermissionError:
        raise HTTPException(403, "当前账号不能查询这项业务") from None
    except ValueError:
        raise HTTPException(422, "无法核实查询条件或业务状态") from None


@router.get("/enrollment")
def enrollment_counts(response: Response, start: date | None = None, end: date | None = None,
                      user: dict = Depends(require_permission("enrollment:read"))):
    if (start is None) != (end is None) or (start and end and not 0 <= (end - start).days <= 30):
        raise HTTPException(422, "请提供完整的查询日期，最多 31 天")
    return envelope(response, enrollment.application_counts(user["id"], start, end))


@router.get("/today")
def today(response: Response, user: dict = Depends(require_permission("org:read"))):
    data = _read(member_care_actions.build_member_care_actions, user["id"])
    sources = [item for item in data["source_coverage"].values() if item["accessible"]]
    if not sources:
        raise HTTPException(403, "无可查的行动来源")
    if not all(item["available"] for item in sources):
        raise HTTPException(503, "部分行动来源暂不可用")
    keys = ("people_total", "action_total", "overdue_people_count", "today_people_count",
            "completed_action_count", "completed_people_count")
    return envelope(response, {"day": data["as_of"], **{k: data["summary"][k] for k in keys}})


@router.get("/followups")
def tasks(response: Response, user: dict = Depends(require_permission("followups:manage"))):
    rows = _read(followups.list_tasks, user["id"])
    counts = Counter(row["status"] for row in rows)
    return envelope(response, {key: counts[key] for key in ("OPEN", "IN_PROGRESS", "CLOSED")})


@router.get("/renewal")
def renewal(response: Response, user: dict = Depends(require_permission("renewals:read"))):
    data = _read(renewals.list_today_actions, user["id"])
    keys = ("total", "today_count", "overdue_count", "support_needed_count", "next_step_missing_count")
    return envelope(response, {"day": data["as_of"], **{k: data["summary"][k] for k in keys}})


@router.get("/staff")
def staff(response: Response, user: dict = Depends(require_any_permission("staff:manage", "iam:manage"))):
    rows = _read(staff_management.list_staff, user["id"], is_active=True)
    return envelope(response, {"active": len(rows)})


@router.get("/volunteers")
def volunteers(response: Response, user: dict = Depends(require_permission("members:detail_view"))):
    rows = _read(volunteer_management.list_appointments, user["id"], status="ACTIVE")
    return envelope(response, {"members": len({r["member_id"] for r in rows}), "positions": len(rows)})


@router.get("/reporting")
def reporting(response: Response, year: int = Query(ge=2020, le=2100),
              month: int = Query(ge=1, le=12), user: dict = Depends(require_permission("plans:read"))):
    versions = [p for p in plans.list_plans() if int(p["year"]) == year]
    if not versions:
        return envelope(response, {"version": None})
    plan = max(versions, key=lambda p: int(p["version"]))
    rows = _read(plans.period_values, plan_id=plan["id"], user_id=user["id"], month=month)
    return envelope(response, {
        "version": int(plan["version"]),
        "organizations": len({r["org_unit_id"] for r in rows}),
        "total": len(rows),
        "missing": sum(r["numeric_value"] is None for r in rows),
    })


@router.get("/meetings")
def meetings(response: Response, start: date, end: date,
             center: str | None = Query(None, min_length=1, max_length=64),
             class_id: str | None = Query(None, min_length=1, max_length=64),
             user: dict = Depends(require_permission("plans:read"))):
    if not 0 <= (end - start).days <= 30 or (center and class_id):
        raise HTTPException(422, "一次查询一个月以内、一个组织的记录")
    rows = _read(study_meetings.list_study_meeting_records,
                 actor_user_id=user["id"], meeting_date_from=start.isoformat(),
                 meeting_date_to=end.isoformat(), management_org_unit_id=center,
                 class_org_unit_id=class_id, status="SUBMITTED", limit=101, prioritize_review=True)
    return envelope(response, {
        "count": min(len(rows), 100), "more": len(rows) > 100,
        "pending": sum(r["review_status"] == "UNCONFIRMED" for r in rows[:100]),
    })
