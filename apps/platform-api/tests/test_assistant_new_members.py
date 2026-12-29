from datetime import UTC, date, datetime
from uuid import uuid4

import pytest

from app.db import execute, fetch_one, transaction
from app.services import assistant_new_members as growth, iam, members


@pytest.fixture
def roster(monkeypatch):
    monkeypatch.setattr(growth, "business_today", lambda: date(2026, 1, 10))
    now = datetime.now(UTC).isoformat()
    admin = fetch_one("SELECT id FROM app_users WHERE username='admin'")["id"]
    center, other, classroom, group = (uuid4().hex for _ in range(4))
    with transaction() as c:
        for unit, kind, parent in ((center, "REGIONAL_CENTER", "org-suzhou"),
                                   (other, "REGIONAL_CENTER", "org-suzhou"),
                                   (classroom, "CLASS", center), (group, "GROUP", classroom)):
            execute(c, "INSERT INTO org_units(id,unit_code,name,unit_type,parent_id,is_active,created_at,updated_at) "
                    "VALUES (?,?,?,?,?,1,?,?)", (unit, unit, "统计演练", kind, parent, now, now))

    def create(joined, **fields):
        members.create_member(admin, member_code=None, name="演练学长", phone=None, join_date=joined,
                              org_unit_id=fields.pop("unit", center), development_org_unit_id=None, **fields)

    create("2025-12-31")
    create("2026-01-01", class_org_unit_id=classroom, group_org_unit_id=group)
    create("2026-01-10", class_org_unit_id=classroom)
    create("2026-01-02", status="INACTIVE")
    create("2026-01-11")
    create(None)
    create("2026-01-05", unit=other)
    return center, other, classroom, group


def staff(plans, roster):
    grants = [{"scope_type": "SUBTREE", "org_unit_id": org, "permissions": [permission]}
              for permission, org in (("plans:read", plans), ("members:read", roster)) if org]
    return iam.mobile_iam_context({
        "user_id": 77,
        "permissions": [g["permissions"][0] for g in grants],
        "authorization_sources": {"explicit_employee_grants": grants},
    }, "plans:read")


def test_new_admissions_follow_calendar_join_date_and_current_roster(roster):
    center, other, classroom, group = roster
    with staff(center, center):
        assert growth.count_new_members(77, None, "2026-01", active_only=False) == 3
        assert growth.count_new_members(77, center, "2026-01", active_only=True) == 2
        assert growth.count_new_members(77, classroom, "2026-01", active_only=False) == 2
        assert growth.count_new_members(77, group, "2026-01", active_only=True) == 1
        assert growth.count_new_members(77, center, "2025-12", active_only=False) == 1
        assert growth.count_new_members(77, center, "2025-11", active_only=True) == 0
        with pytest.raises(PermissionError):
            growth.count_new_members(77, other, "2026-01", active_only=False)
        for month in ("2026-02", "2025-13", "2025-12-01"):
            with pytest.raises(ValueError):
                growth.count_new_members(77, center, month, active_only=False)


def test_roster_follow_up_requires_overlapping_grants(roster):
    center, other, classroom, _ = roster
    with staff(center, other):
        assert growth.count_new_members(77, center, "2026-01", active_only=False) == 3
        with pytest.raises(PermissionError):
            growth.count_new_members(77, None, "2026-01", active_only=True)
    with staff(center, classroom):
        assert growth.count_new_members(77, None, "2026-01", active_only=True) == 2
        with pytest.raises(PermissionError):
            growth.count_new_members(77, center, "2026-01", active_only=True)
    with staff(None, center):
        with pytest.raises(PermissionError):
            growth.count_new_members(77, center, "2026-01", active_only=False)
