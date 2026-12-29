"""Count new admissions in a verified organization without reading profile fields."""
from datetime import timedelta
import re

from app.core.business_time import business_today
from app.db import fetch_one
from app.services import iam, members, plans
from app.services.study_membership import CURRENT_CLASS_ID_SQL, CURRENT_GROUP_ID_SQL, effective_relation_sql


def _roster_filter(scope: set[str]):
    # Match the active roster's primary affiliation and current formal relations.
    ids = sorted(scope)
    marks = ",".join("?" for _ in ids)
    return (
        f" AND m.status='ACTIVE' AND (m.org_unit_id IN ({marks}) OR EXISTS ("
        "SELECT 1 FROM member_org_relations mor WHERE mor.member_id=m.id "
        f"AND mor.org_unit_id IN ({marks}) AND {effective_relation_sql('mor')} "
        "AND (mor.relation_type NOT IN ('STUDY_GROUP','STUDY_CLASS','SPECIAL_COHORT') "
        f"OR mor.org_unit_id=CASE WHEN mor.relation_type='STUDY_GROUP' THEN {CURRENT_GROUP_ID_SQL} "
        f"ELSE {CURRENT_CLASS_ID_SQL} END)))",
        ids + ids,
    )


def count_new_members(actor: int, org_id: str | None, month: str, *, active_only: bool) -> int:
    """Count by join date, intersecting both permissions for an active-roster follow-up."""
    if not re.fullmatch(r"20[2-9][0-9]-(?:0[1-9]|1[0-2])", month):
        raise ValueError("请使用有效的统计月份")
    today = business_today()
    if month > today.strftime("%Y-%m"):
        raise ValueError("不能查看未来月份")
    start, end, _ = plans._month_bounds(*map(int, month.split("-")))
    end = min(end, (today + timedelta(days=1)).isoformat())

    scope = iam.accessible_org_ids(actor, "plans:read")
    if active_only:
        roster = iam.accessible_org_ids(actor, "members:read")
        if roster is not None:
            scope = roster if scope is None else scope & roster
    if scope == set() or (org_id is not None and scope is not None and org_id not in scope):
        raise PermissionError("没有对应组织的新增统计权限")

    field = None
    if org_id is not None or active_only:
        _, _, units, children = members._member_org_catalog_rows(actor)
        selected = set(units)
        if org_id is not None:
            kind = units.get(org_id, {}).get("unit_type")
            if kind in members.MEMBER_CLASS_UNIT_TYPES:
                field = CURRENT_CLASS_ID_SQL
            elif kind == "GROUP":
                field = CURRENT_GROUP_ID_SQL
            elif kind == "ROOT" or kind in members.MEMBER_MANAGEMENT_UNIT_TYPES:
                selected = members._org_descendants(units, children, org_id)
            else:
                raise ValueError("不支持或已停用的统计组织")
        scope = selected if scope is None else scope & selected
        if not scope:
            raise PermissionError("没有对应组织的新增统计权限")

    condition, params = plans._member_filter("m", scope)
    if active_only:
        active_filter, ids = _roster_filter(scope)
        condition += active_filter
        params.extend(ids)
    if field:
        condition += f" AND {field}=?"
        params.append(org_id)
    row = fetch_one(
        "SELECT COUNT(*) AS n FROM members m WHERE m.join_date>=? AND m.join_date<?" + condition,
        (start, end, *params),
    )
    return int(row["n"])
