"""Scoped reading exceptions for a verified staff member, without an export job."""
from contextlib import closing

from app.db import connect, execute
from app.services import monthly_core_export as monthly
from app.services import reading_weekly_export as weekly


def _classes(c, actor, org_id):
    unit = execute(c, "SELECT unit_type FROM org_units WHERE id=? AND is_active=1", (org_id,)).fetchone()
    if unit and unit["unit_type"] in ("CLASS", "SPECIAL_COHORT"):
        item, _ = weekly._context(c, actor, org_id)
        return [item], False
    if unit and unit["unit_type"] in ("REGIONAL_CENTER", "OPERATING_UNIT"):
        # The core report permits a center with only a subset of its classes visible.
        centers, scope = monthly._selection(c, actor)
        if org_id in centers:
            return centers[org_id]["classes"], scope is not None
    raise PermissionError("请选择授权范围内的分中心或班级")


def reading_exceptions(actor: int, org_id: str, month: str) -> dict:
    """One row per qualifying class membership, including observers and late completions."""
    first, cutoff = monthly.period(month)
    rows = []
    pending = False
    checked = 0
    with closing(connect()) as c:
        classes, partial = _classes(c, actor, org_id)
        calendar, states, by_class, _, _ = monthly._reading_data(c, classes, first, cutoff)
        for item in classes:
            readings = monthly._class_readings(c, item, first, cutoff, calendar, states, by_class)
            for member, _, exception, recorded_days in readings:
                checked += 1
                if checked > 5000:
                    raise ValueError("统计名册超过5000人，请按班级查询")
                if member["status"] == "SUSPENDED":
                    continue
                if not pending:
                    pending = any(
                        day in member["included_days"] and (workday is None or day.isoformat() not in recorded_days)
                        for day, workday in calendar
                    )
                if exception:
                    rows.append({"member_id": member["id"], "name": exception["name"],
                                 "class_name": item["name"], "missed": exception["missed"]})
    rows.sort(key=lambda r: (-r["missed"], r["class_name"], r["name"], r["member_id"]))
    return {"rows": rows, "pending": pending, "cutoff": cutoff.isoformat(), "partial": partial}
