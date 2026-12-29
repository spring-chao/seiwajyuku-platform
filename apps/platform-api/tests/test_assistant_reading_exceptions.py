from datetime import datetime
from unittest.mock import patch

import pytest

from app.db import execute, transaction
from app.services import iam, learning_credits as credits, monthly_core_export as monthly
from app.services import reading_weekly_export as weekly
from app.services.assistant_reading_exceptions import reading_exceptions
from test_credit_source_excel import source_fixture
from test_reading_weekly_export import reading_fixture, save


def test_class_and_center_share_monthly_exception_rules(reading_fixture):
    f = reading_fixture
    with transaction() as c:
        execute(c, "UPDATE org_units SET name='C7测试班精进组' WHERE id=?", (f["group_id"],))
    save(f, [(f"2026-10-{i:02}", "否") for i in range(5, 10)])
    with patch.object(monthly, "build_workbook", side_effect=AssertionError), \
            patch.object(monthly, "write_audit", side_effect=AssertionError):
        result = reading_exceptions(f["actor"], f["center_id"], "2026-10")
        assert result["pending"] and result["rows"] == []
        save(f, [("2026-10-10", "否")], "adjusted-workday.xlsx")
        center = reading_exceptions(f["actor"], f["center_id"], "2026-10")
        assert center == reading_exceptions(f["actor"], f["class_id"], "2026-10")
        assert center["cutoff"] == "2026-10-31" and center["pending"]
        assert {r["member_id"] for r in center["rows"]} == {f["member_id"], f["paused_id"]}
        assert all(r["missed"] == 6 for r in center["rows"])
        save(f, [("2026-10-06", "是")], "late-completion.xlsx")
        rows = reading_exceptions(f["actor"], f["class_id"], "2026-10")["rows"]
        assert rows == [{"member_id": f["paused_id"], "name": "临时暂停学员",
                         "class_name": "C7测试班", "missed": 6}]
        with transaction() as c:
            execute(c, "UPDATE members SET status='SUSPENDED' WHERE id=?", (f["paused_id"],))
        assert not reading_exceptions(f["actor"], f["class_id"], "2026-10")["rows"]


def test_pending_only_for_missing_sources_or_unknown_calendar_until_yesterday(reading_fixture):
    f = reading_fixture
    args = (f["actor"], f["class_id"], "2026-10")
    save(f, [(f"2026-10-{i:02}", "否") for i in range(5, 11)])
    with patch.object(monthly, "datetime") as clock, patch.object(monthly.activity, "is_workday",
            side_effect=lambda c, d: d.day >= 5):
        clock.now.return_value = datetime(2026, 10, 1)
        result = reading_exceptions(*args)
        assert result["cutoff"] == "2026-09-30" and not result["rows"] and not result["pending"]
        clock.now.return_value = datetime(2026, 10, 10)
        assert not reading_exceptions(*args)["rows"]
        clock.now.return_value = datetime(2026, 10, 11)
        result = reading_exceptions(*args)
        assert result["cutoff"] == "2026-10-10" and len(result["rows"]) == 2 and not result["pending"]
        clock.now.return_value = datetime(2026, 10, 12)
        assert reading_exceptions(*args)["pending"]
        with pytest.raises(ValueError):
            reading_exceptions(f["actor"], f["class_id"], "2026-11")


def test_staff_query_uses_live_intersection_of_report_permissions(reading_fixture):
    f = reading_fixture
    actor, cid = f["actor"], f["class_id"]
    save(f, [(f"2026-10-{i:02}", "否") for i in range(5, 11)])
    grants = [{"permissions": [permission], "scope_type": "ORG", "org_unit_id": cid}
              for permission in weekly.PERMISSIONS]
    principal = {"user_id": actor, "permissions": list(weekly.PERMISSIONS),
                 "authorization_sources": {"explicit_employee_grants": grants}}
    with patch.object(credits, "user_context", iam.user_context), \
            patch.object(credits, "accessible_org_ids", iam.accessible_org_ids), \
            iam.mobile_iam_context(principal, "exports:normal"):
        result = reading_exceptions(actor, f["center_id"], "2026-10")
        assert result["partial"] and len(result["rows"]) == 2
        with pytest.raises(PermissionError):
            reading_exceptions(actor, "org-suzhou", "2026-10")
        grants[-1]["org_unit_id"] = "other-class"
        for target in (cid, f["center_id"]):
            with pytest.raises(PermissionError):
                reading_exceptions(actor, target, "2026-10")
        grants[-1]["org_unit_id"] = cid
        principal["permissions"].pop()
        with pytest.raises(PermissionError):
            reading_exceptions(actor, cid, "2026-10")
