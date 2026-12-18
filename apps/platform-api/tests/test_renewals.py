from __future__ import annotations

import json
import tempfile
from asyncio import run
from datetime import UTC, date, datetime
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from openpyxl import Workbook
from starlette.datastructures import UploadFile

from app.api import renewals as renewals_api
from app.core.privacy import decrypt_text, phone_hash
from app.db import execute, fetch_one, transaction
from app.services.iam import create_user
from app.services.members import (
    create_member,
    get_member_timeline,
    inferred_renewal_month,
    update_member,
)
from app.services.renewals import (
    _linked_member_id,
    _master_index,
    _normalize_followup_datetime,
    add_followup,
    apply_preview,
    create_cycle_from_member,
    determine_renewal_stage,
    get_action_card,
    list_assignees,
    list_cycle_coverage,
    list_cycles,
    list_followups,
    list_overview,
    maybe_create_historical_cycle,
    list_today_actions,
    preview_result_view,
    rollback_import,
    save_preview,
    update_cycle,
)
from app.services.renewal_reconciliation import list_member_status_reconciliation


@pytest.mark.parametrize(
    ("renewal_year", "due_month", "as_of", "status", "expected"),
    [
        (2026, 11, date(2026, 8, 19), "PENDING_FIRST_CONTACT", "PREPARE"),
        (2026, 10, date(2026, 8, 19), "PENDING_FIRST_CONTACT", "OBSERVE_3"),
        (2026, 9, date(2026, 8, 19), "IN_COMMUNICATION", "RENEW_2"),
        (2026, 8, date(2026, 8, 19), "IN_COMMUNICATION", "FOLLOW_1"),
        (2026, 7, date(2026, 8, 19), "DEFERRED", "RECOVERY"),
        (2027, 1, date(2026, 11, 30), "PENDING_FIRST_CONTACT", "OBSERVE_3"),
        (2026, 11, date(2026, 11, 6), "IN_COMMUNICATION", "FOLLOW_1"),
        (2026, 12, date(2026, 11, 6), "IN_COMMUNICATION", "RENEW_2"),
        (2027, 1, date(2026, 11, 6), "IN_COMMUNICATION", "OBSERVE_3"),
        (2026, 11, date(2026, 8, 19), "RENEWED", "CLOSED"),
        (2026, 11, date(2026, 8, 19), "NOT_RENEWING", "CLOSED"),
        (2026, 11, date(2026, 8, 19), "EXITED", "CLOSED"),
    ],
)
def test_renewal_stage_engine_is_calendar_based_and_closed_status_wins(
    renewal_year: int,
    due_month: int,
    as_of: date,
    status: str,
    expected: str,
) -> None:
    stage = determine_renewal_stage(
        renewal_year, due_month, status, as_of=as_of
    )
    assert stage["code"] == expected


def _action_card_fixture(*, with_memory: bool = True) -> tuple[int, int, str, int]:
    # Preserve the module's shared renewal seed before adding scoped fixtures;
    # several legacy tests intentionally reuse the first member row.
    if not fetch_one("SELECT id FROM members ORDER BY id LIMIT 1"):
        seed_now = datetime.now(UTC).isoformat()
        with transaction() as connection:
            execute(
                connection,
                "INSERT OR IGNORE INTO org_units(id, unit_code, name, unit_type, parent_id, is_active, created_at, updated_at) "
                "VALUES ('org-renewal-seed', 'RENEWAL_SEED', '续费测试分中心', 'REGIONAL_CENTER', 'org-suzhou', 1, ?, ?)",
                (seed_now, seed_now),
            )
            execute(
                connection,
                "INSERT INTO members(member_code, name, org_unit_id, status, created_at, updated_at) "
                "VALUES ('RENEWAL-TEST-SEED', '续费测试学长', ?, 'ACTIVE', ?, ?)",
                ("org-renewal-seed", seed_now, seed_now),
            )
    suffix = uuid4().hex[:8]
    center_id = f"renewal-action-center-{suffix}"
    class_id = f"renewal-action-class-{suffix}"
    group_id = f"renewal-action-group-{suffix}"
    now = datetime.now(UTC).isoformat()
    admin = fetch_one("SELECT id FROM app_users WHERE username='admin'")
    assert admin is not None
    with transaction() as connection:
        execute(
            connection,
            "INSERT INTO org_units(id, unit_code, name, unit_type, parent_id, is_active, created_at, updated_at) "
            "VALUES (?, ?, '行动卡测试分中心', 'REGIONAL_CENTER', 'org-suzhou', 1, ?, ?)",
            (center_id, f"ACTION_CENTER_{suffix}", now, now),
        )
        for org_id, code, name, unit_type in (
            (class_id, f"ACTION_CLASS_{suffix}", "行动卡测试班", "CLASS"),
            (group_id, f"ACTION_GROUP_{suffix}", "行动卡测试组", "GROUP"),
        ):
            execute(
                connection,
                "INSERT INTO org_units(id, unit_code, name, unit_type, parent_id, is_active, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, 1, ?, ?)",
                (org_id, code, name, unit_type, class_id if unit_type == "GROUP" else center_id, now, now),
            )
        member_id = execute(
            connection,
            "INSERT INTO members(member_code, name, org_unit_id, status, join_date, study_start_date, created_at, updated_at) "
            "VALUES (?, '行动卡测试学长', ?, 'ACTIVE', '2095-03-18', '2095-03-18', ?, ?)",
            (f"ACTION_MEMBER_{suffix}", center_id, now, now),
        ).lastrowid
        for relation_type, org_id in (
            ("PRIMARY_REGION", center_id),
            ("STUDY_CLASS", class_id),
            ("STUDY_GROUP", group_id),
        ):
            execute(
                connection,
                "INSERT INTO member_org_relations(member_id, org_unit_id, relation_type, is_primary, source_type, created_at, updated_at) "
                "VALUES (?, ?, ?, 1, 'TEST', ?, ?)",
                (member_id, org_id, relation_type, now, now),
            )
        cycle_id = execute(
            connection,
            "INSERT INTO renewal_cycles(member_id, renewal_year, org_unit_id, due_month, status, assigned_user_id, created_at, updated_at) "
            "VALUES (?, 2099, ?, 10, 'IN_COMMUNICATION', ?, ?, ?)",
            (member_id, center_id, admin["id"], now, now),
        ).lastrowid
        execute(
            connection,
            "INSERT INTO renewal_followups(renewal_cycle_id, followed_at, followed_by, channel, summary, intention, needs_support, next_action, next_followup_at, created_at) "
            "VALUES (?, ?, ?, 'WECHAT', '联系电话138-0013-8000，资金安排为人民币1,000,000元，另有五十万元，最近比较忙', '较高', 0, '9月20日再次联系', '2099-09-20', ?)",
            (cycle_id, now, admin["id"], now),
        )
        if with_memory:
            batch_id = execute(
                connection,
                "INSERT INTO import_batches(import_type, source_name, source_sha256, status, preview_json, created_by, created_at) "
                "VALUES ('LEGACY_ACTIVITY', 'test', ?, 'APPLIED', '{}', ?, ?)",
                (f"sha-{suffix}", admin["id"], now),
            ).lastrowid
            execute(
                connection,
                "INSERT INTO member_activity_facts(source_system, source_table, external_id, member_id, org_unit_id, activity_type, occurred_on, participation_status, title, import_batch_id, imported_at) "
                "VALUES ('TEST', 'activity', ?, ?, ?, 'REPORT_MEETING', '2099-06-18', 'PRESENT', '六月经营报告会', ?, ?)",
                (f"activity-{suffix}", member_id, center_id, batch_id, now),
            )
    allowed_user_id = create_user(
        admin["id"],
        username=f"renewal-action-user-{suffix}",
        display_name="续费行动卡测试",
        password="renewal-action-test-password",
        roles=["ops_center_operations"],
        scopes=[{"scope_type": "SUBTREE", "org_unit_id": center_id}],
    )
    return int(cycle_id), allowed_user_id, center_id, int(member_id)


def test_action_card_uses_verified_memory_redacts_sensitive_values_and_audits() -> None:
    cycle_id, user_id, center_id, _ = _action_card_fixture()
    card = get_action_card(cycle_id, user_id, as_of=date(2099, 8, 19))

    assert card["stage"]["code"] == "OBSERVE_3"
    assert card["member"]["org_unit_id"] == center_id
    assert card["member"]["class_name"] == "行动卡测试班"
    assert card["member"]["group_name"] == "行动卡测试组"
    assert card["member"]["membership_years"] == 4
    assert card["verified_memories"][0]["title"] == "六月经营报告会"
    assert card["verified_memories"][0]["verified"] is True
    assert card["current_context"]["intention"] == "较高"
    serialized = json.dumps(card, ensure_ascii=False)
    assert "138-0013-8000" not in serialized
    assert "1,000,000元" not in serialized
    assert "五十万元" not in serialized
    outbound = " ".join(
        filter(
            None,
            [
                card["action"]["wechat_reference"],
                card["action"]["phone_opening_reference"],
            ],
        )
    )
    assert all(term not in outbound for term in ("缴费", "付款", "续不续", "缴费链接"))
    audit = fetch_one(
        "SELECT after_json FROM audit_logs WHERE action='renewals.action_card.view' "
        "AND resource_id=? ORDER BY id DESC LIMIT 1",
        (str(cycle_id),),
    )
    assert audit is not None
    assert json.loads(audit["after_json"])["stage"] == "OBSERVE_3"


def test_action_card_falls_back_without_inventing_activity_facts() -> None:
    cycle_id, user_id, _, _ = _action_card_fixture(with_memory=False)
    card = get_action_card(cycle_id, user_id, as_of=date(2099, 8, 19))
    assert card["verified_memories"] == []
    assert card["data_quality"]["memory_fallback_used"] is True
    assert "不用急着回复" in card["action"]["wechat_reference"]
    assert "有一段时间没和您细聊了" not in card["action"]["wechat_reference"]
    assert "报告会" not in card["action"]["wechat_reference"]


def test_renewal_action_card_reads_the_shared_annual_service_fee() -> None:
    suffix = uuid4().hex[:8]
    now = datetime.now(UTC).isoformat()
    admin = fetch_one("SELECT id FROM app_users WHERE username='admin'")
    assert admin is not None
    member_id: int
    with transaction() as connection:
        execute(
            connection,
            "INSERT OR IGNORE INTO enrollment_shuku_profiles"
            "(shuku_org_unit_id, display_name, joining_notice, is_active, created_at, updated_at) "
            "VALUES ('org-changzhou', '常州塾', '测试加入说明', 1, ?, ?)",
            (now, now),
        )
        execute(
            connection,
            "INSERT INTO enrollment_shuku_profile_terms"
            "(shuku_org_unit_id, fee_amount, fee_unit, service_address, is_active, created_at, updated_at) "
            "VALUES ('org-changzhou', 4800, '元/人/年', '常州测试服务地址', 1, ?, ?) "
            "ON CONFLICT(shuku_org_unit_id) DO UPDATE SET fee_amount=excluded.fee_amount, "
            "fee_unit=excluded.fee_unit, service_address=excluded.service_address, "
            "is_active=excluded.is_active, updated_at=excluded.updated_at",
            (now, now),
        )
        member_id = int(
            execute(
                connection,
                "INSERT INTO members(member_code, name, org_unit_id, status, "
                "join_date, created_at, updated_at) "
                "VALUES (?, '共享费用续费测试学长', 'org-changzhou', 'ACTIVE', ?, ?, ?)",
                (f"SHARED-FEE-{suffix}", "2095-03-18", now, now),
            ).lastrowid
        )
        cycle_id = int(
            execute(
                connection,
                "INSERT INTO renewal_cycles(member_id, renewal_year, org_unit_id, "
                "due_month, status, assigned_user_id, created_at, updated_at) "
                "VALUES (?, 2099, 'org-changzhou', 11, 'IN_COMMUNICATION', ?, ?, ?)",
                (member_id, admin["id"], now, now),
            ).lastrowid
        )
    user_id = create_user(
        admin["id"],
        username=f"shared-fee-renewal-{suffix}",
        display_name="共享费用续费测试",
        password="shared-fee-renewal-password",
        roles=["ops_center_operations"],
        scopes=[{"scope_type": "SUBTREE", "org_unit_id": "org-changzhou"}],
    )
    card = get_action_card(cycle_id, user_id, as_of=date(2099, 8, 19))
    assert card["annual_service_fee"] == {
        "status": "READY",
        "code": None,
        "amount": "4800",
        "unit": "元/人/年",
        "applies_to": ["ENROLLMENT", "RENEWAL"],
    }


def _today_actions_fixture() -> tuple[int, str, int, str]:
    suffix = uuid4().hex[:8]
    center_id = f"renewal-today-center-{suffix}"
    other_center_id = f"renewal-today-other-{suffix}"
    now = datetime.now(UTC).isoformat()
    admin = fetch_one("SELECT id FROM app_users WHERE username='admin'")
    assert admin is not None
    with transaction() as connection:
        for org_id, code, name in (
            (center_id, f"TODAY_CENTER_{suffix}", "今日行动测试分中心"),
            (other_center_id, f"TODAY_OTHER_{suffix}", "今日行动其他分中心"),
        ):
            execute(
                connection,
                "INSERT INTO org_units(id, unit_code, name, unit_type, parent_id, is_active, created_at, updated_at) "
                "VALUES (?, ?, ?, 'REGIONAL_CENTER', 'org-suzhou', 1, ?, ?)",
                (org_id, code, name, now, now),
            )
    member_specs = [
        ("逾期协助学长", 10, "IN_COMMUNICATION"),
        ("今日约定学长", 9, "IN_COMMUNICATION"),
        ("观3未触达学长", 10, "PENDING_FIRST_CONTACT"),
        ("续2下一步缺失学长", 9, "IN_COMMUNICATION"),
        ("续2未触达学长", 9, "PENDING_FIRST_CONTACT"),
        ("已闭环学长", 10, "RENEWED"),
        ("准备期学长", 12, "PENDING_FIRST_CONTACT"),
        ("挽回未触达学长", 7, "DEFERRED"),
    ]
    cycle_ids: list[int] = []
    with transaction() as connection:
        for index, (name, due_month, status) in enumerate(member_specs):
            member_id = execute(
                connection,
                "INSERT INTO members(member_code, name, org_unit_id, status, created_at, updated_at) "
                "VALUES (?, ?, ?, 'ACTIVE', ?, ?)",
                (f"TODAY-MEMBER-{suffix}-{index}", name, center_id, now, now),
            ).lastrowid
            cycle_id = execute(
                connection,
                "INSERT INTO renewal_cycles(member_id, renewal_year, org_unit_id, due_month, status, assigned_user_id, created_at, updated_at) "
                "VALUES (?, 2099, ?, ?, ?, ?, ?, ?)",
                (member_id, center_id, due_month, status, admin["id"], now, now),
            ).lastrowid
            cycle_ids.append(int(cycle_id))
        followups = [
            (cycle_ids[0], "2099-08-10T09:00:00+00:00", "2099-08-18", 1, "需要负责人协助"),
            (cycle_ids[1], "2099-08-12T09:00:00+00:00", "2099-08-20", 0, "已约定今天联系"),
            (cycle_ids[3], "2099-08-15T09:00:00+00:00", None, 0, "已沟通但待明确"),
        ]
        for cycle_id, followed_at, next_followup_at, needs_support, summary in followups:
            execute(
                connection,
                "INSERT INTO renewal_followups(renewal_cycle_id, followed_at, followed_by, channel, summary, intention, needs_support, next_action, next_followup_at, created_at) "
                "VALUES (?, ?, ?, 'PHONE', ?, '待确认', ?, ?, ?, ?)",
                (
                    cycle_id,
                    followed_at,
                    admin["id"],
                    summary,
                    needs_support,
                    "下一次联系" if cycle_id == cycle_ids[1] else None,
                    next_followup_at,
                    followed_at,
                ),
            )
    scoped_user = create_user(
        admin["id"],
        username=f"renewal-today-user-{suffix}",
        display_name="今日行动测试账号",
        password="renewal-today-test-password",
        roles=["ops_center_operations"],
        scopes=[{"scope_type": "SUBTREE", "org_unit_id": center_id}],
    )
    denied_user = create_user(
        admin["id"],
        username=f"renewal-today-denied-{suffix}",
        display_name="今日行动越权账号",
        password="renewal-today-test-password",
        roles=["ops_center_operations"],
        scopes=[{"scope_type": "UNIT", "org_unit_id": other_center_id}],
    )
    return scoped_user, center_id, denied_user, other_center_id


def test_today_actions_uses_explainable_rules_and_privacy_safe_fields() -> None:
    user_id, center_id, _, _ = _today_actions_fixture()
    result = list_today_actions(user_id, 2099, as_of=date(2099, 8, 20))
    items = result["items"]
    by_name = {item["member_name"]: item for item in items}

    assert result["summary"]["total"] == 6
    assert items[0]["primary_reason"] == "FOLLOWUP_OVERDUE"
    assert items[0]["stage"] == "OBSERVE_3"
    assert items[0]["reason_codes"] == ["FOLLOWUP_OVERDUE", "SUPPORT_NEEDED"]
    assert by_name["今日约定学长"]["primary_reason"] == "FOLLOWUP_TODAY"
    assert by_name["观3未触达学长"]["reason_codes"] == ["STAGE_UNTOUCHED"]
    assert by_name["续2下一步缺失学长"]["reason_codes"] == ["NEXT_STEP_MISSING"]
    assert by_name["续2未触达学长"]["reason_codes"] == ["STAGE_UNTOUCHED"]
    assert by_name["挽回未触达学长"]["stage"] == "RECOVERY"
    assert by_name["挽回未触达学长"]["reason_codes"] == ["STAGE_UNTOUCHED"]
    assert "已闭环学长" not in by_name
    assert "准备期学长" not in by_name
    assert all(
        not any("phone" in key.lower() for key in item)
        for item in items
    )
    assert all(item["org_unit_id"] == center_id for item in items)


def test_today_actions_supports_filters_and_rejects_out_of_scope_org() -> None:
    user_id, center_id, denied_user, other_center_id = _today_actions_fixture()
    by_reason = list_today_actions(
        user_id,
        2099,
        reason="FOLLOWUP_TODAY",
        as_of=date(2099, 8, 20),
    )
    assert len(by_reason["items"]) == 1
    assert by_reason["items"][0]["primary_reason"] == "FOLLOWUP_TODAY"
    by_stage = list_today_actions(
        user_id,
        2099,
        stage="RENEW_2",
        org_unit_id=center_id,
        as_of=date(2099, 8, 20),
    )
    assert {item["stage"] for item in by_stage["items"]} == {"RENEW_2"}
    with pytest.raises(PermissionError):
        list_today_actions(
            denied_user,
            2099,
            org_unit_id=center_id,
            as_of=date(2099, 8, 20),
        )
    with pytest.raises(renewals_api.HTTPException) as exc:
        renewals_api.today_actions(
            2099,
            org_unit_id=other_center_id,
            user={"id": user_id},
        )
    assert exc.value.status_code == 403


def test_action_card_out_of_scope_becomes_http_403() -> None:
    cycle_id, _, _, _ = _action_card_fixture()
    admin = fetch_one("SELECT id FROM app_users WHERE username='admin'")
    assert admin is not None
    suffix = uuid4().hex[:8]
    other_center = f"renewal-action-other-{suffix}"
    now = datetime.now(UTC).isoformat()
    with transaction() as connection:
        execute(
            connection,
            "INSERT INTO org_units(id, unit_code, name, unit_type, parent_id, is_active, created_at, updated_at) "
            "VALUES (?, ?, '其他测试分中心', 'REGIONAL_CENTER', 'org-suzhou', 1, ?, ?)",
            (other_center, f"ACTION_OTHER_{suffix}", now, now),
        )
    denied_user_id = create_user(
        admin["id"],
        username=f"renewal-action-denied-{suffix}",
        display_name="续费行动卡越权测试",
        password="renewal-action-test-password",
        roles=["ops_center_operations"],
        scopes=[{"scope_type": "UNIT", "org_unit_id": other_center}],
    )
    with pytest.raises(renewals_api.HTTPException) as exc:
        renewals_api.action_card(cycle_id, user={"id": denied_user_id})
    assert exc.value.status_code == 403


@pytest.mark.parametrize(
    "headers",
    [
        ["姓名", "手机号码", "所在分中心"],
        ["name", "phone", "center"],
    ],
)
def test_master_index_accepts_chinese_and_standardized_headers(headers: list[str]) -> None:
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "master.xlsx"
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "2026 新在册表"
        sheet.append(headers)
        sheet.append(["测试学长", "13800138000", "吴江分中心"])
        workbook.save(path)
        workbook.close()

        by_phone, by_name_center = _master_index(path)

    assert by_phone["13800138000"][0]["source_row"] == 2
    assert by_name_center[("测试学长", "吴江分中心")][0]["source_row"] == 2


def test_read_only_import_preview_does_not_persist(monkeypatch) -> None:
    preview = {
        "summary": {
            "total": 1,
            "matched": 1,
            "needs_review": 0,
            "invalid": 0,
            "assistance_review": 0,
        },
        "rows": [
            {
                "row_no": 2,
                "name": "测试学长",
                "center_name": "吴江分中心",
                "class_name": "吴越一班",
                "due_month": 7,
                "match_status": "NEEDS_REVIEW",
                "issue_code": "MEMBER_NOT_MATCHED",
                "proposed_status": "PENDING_FIRST_CONTACT",
                "history_note": "",
                "assistance_note": "",
                "member_id": None,
                "raw": {"手机号": "13800138000"},
            }
        ],
    }
    monkeypatch.setattr(renewals_api, "preview_workbook", lambda *_: preview)
    monkeypatch.setattr(
        renewals_api,
        "get_settings",
        lambda: SimpleNamespace(deployment_read_only=True),
    )

    def reject_persistence(*_args, **_kwargs):
        raise AssertionError("read-only preview must not persist")

    monkeypatch.setattr(renewals_api, "save_preview", reject_persistence)
    result = run(
        renewals_api.import_preview(
            UploadFile(filename="renewals.xlsx", file=BytesIO(b"renewals")),
            UploadFile(filename="master.xlsx", file=BytesIO(b"master")),
            user={"id": 1},
        )
    )

    assert result["data"]["batch_id"] is None
    assert result["data"]["persisted"] is False
    assert result["data"]["summary"]["matched"] == 1
    assert len(result["data"]["review_rows"]) == 1
    assert "raw" not in result["data"]["review_rows"][0]
    assert "member_id" not in result["data"]["review_rows"][0]


def test_preview_result_view_returns_complete_review_queue_and_redacts_raw() -> None:
    rows = []
    for index in range(12):
        rows.append(
            {
                "row_no": index + 2,
                "name": f"复核学长{index}",
                "center_name": "吴江分中心",
                "class_name": "吴越一班",
                "due_month": 7,
                "match_status": "NEEDS_REVIEW",
                "issue_code": "MEMBER_NOT_MATCHED",
                "proposed_status": "PENDING_FIRST_CONTACT",
                "history_note": "",
                "assistance_note": "需要协助" if index == 0 else "",
                "member_id": 100 + index,
                "raw": {"手机号": f"13800138{index:03d}"},
            }
        )
    result = preview_result_view({"summary": {"total": 12}, "rows": rows})
    assert len(result["review_rows"]) == 12
    assert len(result["assistance_rows"]) == 1
    assert result["issue_summary"] == {"MEMBER_NOT_MATCHED": 12}
    assert all("raw" not in row and "member_id" not in row for row in result["review_rows"])


def _member_for_renewal_test() -> dict:
    member = fetch_one("SELECT id, org_unit_id FROM members ORDER BY id LIMIT 1")
    if member:
        return member
    admin = fetch_one("SELECT id FROM app_users WHERE username='admin'")
    assert admin is not None
    member_id = create_member(
        admin["id"],
        member_code="RENEWAL-TEST-SEED",
        name="续费测试学长",
        org_unit_id="org-suzhou",
        development_org_unit_id=None,
        phone="13900139001",
    )
    return fetch_one("SELECT id, org_unit_id FROM members WHERE id=?", (member_id,))


@pytest.fixture
def august_renewal_clock(monkeypatch):
    """These month-filter fixtures describe August, not the CI machine's date."""
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            value = cls(2026, 8, 19, 12, tzinfo=UTC)
            return value.astimezone(tz) if tz else value.replace(tzinfo=None)

    # Member maintenance passes its own timestamp to renewal reconciliation.
    # Freeze both callers so creating the fixture cannot auto-close September.
    monkeypatch.setattr("app.services.members.datetime", FixedDatetime)
    monkeypatch.setattr("app.services.renewals.datetime", FixedDatetime)
    return FixedDatetime


def test_list_cycles_defaults_to_remaining_unrenewed_and_supports_filters(august_renewal_clock) -> None:
    admin = fetch_one("SELECT id FROM app_users WHERE username='admin'")
    assert admin is not None
    now = august_renewal_clock.now().isoformat()
    year = august_renewal_clock.now().year
    suffix = f"{uuid4().int % 100000000:08d}"
    org_id = "org-renewal-filter"
    with transaction() as connection:
        execute(
            connection,
            "INSERT OR IGNORE INTO org_units(id, unit_code, name, unit_type, parent_id, is_active, created_at, updated_at) "
            "VALUES (?, ?, ?, 'REGIONAL_CENTER', 'org-suzhou', 1, ?, ?)",
            (org_id, "RENEWAL_FILTER", "续费筛选分中心", now, now),
        )
    member_id = create_member(
        admin["id"],
        member_code=f"RENEWAL-FILTER-{year}-{suffix}",
        name="续费筛选张三",
        org_unit_id=org_id,
        development_org_unit_id=None,
        phone=f"139{suffix}",
    )
    future_member_id = create_member(
        admin["id"],
        member_code=f"RENEWAL-FILTER-FUTURE-{year}-{suffix}",
        name="续费筛选李四",
        org_unit_id=org_id,
        development_org_unit_id=None,
        phone=f"138{suffix}",
    )
    renewed_member_id = create_member(
        admin["id"],
        member_code=f"RENEWAL-FILTER-RENEWED-{year}-{suffix}",
        name="续费筛选王五",
        org_unit_id=org_id,
        development_org_unit_id=None,
        phone=f"137{suffix}",
    )
    with transaction() as connection:
        for member, due_month, status, org_unit in [
            (member_id, 7, "IN_COMMUNICATION", org_id),
            (future_member_id, 9, "PENDING_FIRST_CONTACT", org_id),
            (renewed_member_id, 10, "RENEWED", org_id),
        ]:
            execute(
                connection,
                "INSERT INTO renewal_cycles(member_id, renewal_year, org_unit_id, due_month, status, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (member, year, org_unit, due_month, status, now, now),
            )

    # Other test modules can create legitimate future cycles in the shared
    # session database. Scope this fixture before asserting the default
    # remaining-month behavior.
    default_rows = list_cycles(admin["id"], year, org_unit_id=org_id)
    assert [row["due_month"] for row in default_rows] == [9]
    assert default_rows[0]["member_name"] == "续费筛选李四"

    past_rows = list_cycles(
        admin["id"],
        year,
        org_unit_id=org_id,
        due_month=7,
        member_name="张三",
        renewal_status="ALL",
    )
    assert len(past_rows) == 1
    assert past_rows[0]["status"] == "IN_COMMUNICATION"

    renewed_rows = list_cycles(
        admin["id"], year, org_unit_id=org_id, renewal_status="RENEWED"
    )
    assert [row["status"] for row in renewed_rows] == ["RENEWED"]

    all_rows = list_cycles(
        admin["id"],
        year,
        org_unit_id=org_id,
        renewal_status="ALL",
        include_past=True,
    )
    assert {row["due_month"] for row in all_rows} == {7, 9, 10}


def test_renewal_ledger_uses_primary_member_org_and_preserves_import_snapshot() -> None:
    admin = fetch_one("SELECT id FROM app_users WHERE username='admin'")
    assert admin is not None
    now = datetime.now().isoformat()
    suffix = f"{uuid4().int % 100000000:08d}"
    primary_org = f"org-renewal-source-primary-{suffix}"
    development_org = f"org-renewal-source-development-{suffix}"
    with transaction() as connection:
        for org_id, code, name in [
            (primary_org, f"RENEWAL_SOURCE_PRIMARY_{suffix}", "续费主归属测试中心"),
            (development_org, f"RENEWAL_SOURCE_DEVELOPMENT_{suffix}", "学员管理发展中心"),
        ]:
            execute(
                connection,
                "INSERT INTO org_units(id, unit_code, name, unit_type, parent_id, is_active, created_at, updated_at) "
                "VALUES (?, ?, ?, 'REGIONAL_CENTER', 'org-suzhou', 1, ?, ?)",
                (org_id, code, name, now, now),
            )
    member_id = create_member(
        admin["id"],
        member_code=f"RENEWAL-SOURCE-{suffix}",
        name="原始姓名",
        org_unit_id=primary_org,
        development_org_unit_id=None,
        phone=f"139{suffix}",
    )
    with transaction() as connection:
        execute(
            connection,
            "INSERT INTO renewal_cycles(member_id, renewal_year, org_unit_id, due_month, status, created_at, updated_at) "
            "VALUES (?, ?, ?, 1, 'IN_COMMUNICATION', ?, ?)",
            (member_id, datetime.now().year, development_org, now, now),
        )

    update_member(
        admin["id"],
        member_id,
        {"name": "数据库维护后姓名", "development_org_unit_id": development_org},
    )

    rows = list_cycles(
        admin["id"],
        datetime.now().year,
        org_unit_id=primary_org,
        member_name="数据库维护后姓名",
        renewal_status="ALL",
        include_past=True,
    )
    assert len(rows) == 1
    assert rows[0]["member_name"] == "数据库维护后姓名"
    assert rows[0]["org_unit_id"] == primary_org
    assert rows[0]["org_name"] == "续费主归属测试中心"
    assert rows[0]["imported_org_unit_id"] == development_org

    assert list_cycles(
        admin["id"],
        datetime.now().year,
        org_unit_id=development_org,
        member_name="数据库维护后姓名",
        renewal_status="ALL",
        include_past=True,
    ) == []

    primary_user = create_user(
        admin["id"],
        username=f"renewal-primary-scope-{suffix}",
        display_name="续费主归属范围测试",
        password=f"test-{uuid4().hex}",
        roles=["regional_manager"],
        scopes=[{"scope_type": "UNIT", "org_unit_id": primary_org}],
    )
    development_user = create_user(
        admin["id"],
        username=f"renewal-development-scope-{suffix}",
        display_name="续费发展归属范围测试",
        password=f"test-{uuid4().hex}",
        roles=["regional_manager"],
        scopes=[{"scope_type": "UNIT", "org_unit_id": development_org}],
    )
    assert len(list_cycles(
        primary_user,
        datetime.now().year,
        member_name="数据库维护后姓名",
        renewal_status="ALL",
        include_past=True,
    )) == 1
    assert list_cycles(
        development_user,
        datetime.now().year,
        member_name="数据库维护后姓名",
        renewal_status="ALL",
        include_past=True,
    ) == []

    today_actions = list_today_actions(
        admin["id"],
        datetime.now().year,
        org_unit_id=primary_org,
        as_of=date(datetime.now().year, 8, 19),
    )
    assert any(
        item["member_name"] == "数据库维护后姓名"
        for item in today_actions["items"]
    )
    assert list_today_actions(
        admin["id"],
        datetime.now().year,
        org_unit_id=development_org,
        as_of=date(datetime.now().year, 8, 19),
    )["items"] == []

    overview = list_overview(admin["id"], datetime.now().year)
    assert any(
        row["org_unit_id"] == primary_org and row["count"] >= 1
        for row in overview["rows"]
    )

    timeline = get_member_timeline(member_id, admin["id"])
    assert any(
        item["event_type"] == "RENEWAL_CYCLE" for item in timeline["events"]
    )
    assert any(
        item["code"] == "RENEWAL_DUE" for item in timeline["service_signals"]
    )


def test_cycle_coverage_exposes_member_master_gaps_instead_of_hiding_them(august_renewal_clock) -> None:
    admin = fetch_one("SELECT id FROM app_users WHERE username='admin'")
    assert admin is not None
    now = august_renewal_clock.now().isoformat()
    year = august_renewal_clock.now().year
    suffix = f"{uuid4().int % 100000000:08d}"
    org_id = f"org-renewal-coverage-{suffix}"
    with transaction() as connection:
        execute(
            connection,
            "INSERT INTO org_units(id, unit_code, name, unit_type, parent_id, "
            "is_active, created_at, updated_at) VALUES (?, ?, ?, "
            "'REGIONAL_CENTER', 'org-suzhou', 1, ?, ?)",
            (org_id, f"RENEWAL_COVERAGE_{suffix}", "续费覆盖测试中心", now, now),
        )
    member_ids = {
        "synced": create_member(
            admin["id"],
            member_code=f"RENEWAL-COVERAGE-SYNCED-{suffix}",
            name=f"覆盖已同步{suffix}",
            org_unit_id=org_id,
            development_org_unit_id=None,
            phone=f"139{suffix}",
            renewal_month=f"{year}-08",
        ),
        "ready": create_member(
            admin["id"],
            member_code=f"RENEWAL-COVERAGE-READY-{suffix}",
            name=f"覆盖待建立{suffix}",
            org_unit_id=org_id,
            development_org_unit_id=None,
            phone=f"138{suffix}",
            renewal_month=f"{year - 1}-09",
        ),
        "not_due": create_member(
            admin["id"],
            member_code=f"RENEWAL-COVERAGE-NOT-DUE-{suffix}",
            name=f"覆盖未到首续费{suffix}",
            org_unit_id=org_id,
            development_org_unit_id=None,
            phone=f"133{suffix}",
            renewal_month=f"{year + 1}-09",
        ),
        "missing": create_member(
            admin["id"],
            member_code=f"RENEWAL-COVERAGE-MISSING-{suffix}",
            name=f"覆盖缺月份{suffix}",
            org_unit_id=org_id,
            development_org_unit_id=None,
            phone=f"137{suffix}",
        ),
        "inactive": create_member(
            admin["id"],
            member_code=f"RENEWAL-COVERAGE-INACTIVE-{suffix}",
            name=f"覆盖已停用{suffix}",
            org_unit_id=org_id,
            development_org_unit_id=None,
            phone=f"136{suffix}",
            renewal_month=f"{year}-10",
            status="INACTIVE",
        ),
        "suspended": create_member(
            admin["id"],
            member_code=f"RENEWAL-COVERAGE-SUSPENDED-{suffix}",
            name=f"覆盖已暂停{suffix}",
            org_unit_id=org_id,
            development_org_unit_id=None,
            phone=f"134{suffix}",
            renewal_month=f"{year}-11",
            status="SUSPENDED",
        ),
    }
    with transaction() as connection:
        # Maintaining a past renewal month now creates a single audited
        # historical cycle.  Keep the fixture deterministic without trying to
        # insert a second row against the deliberate member/year uniqueness
        # constraint.
        existing = execute(
            connection,
            "SELECT id FROM renewal_cycles WHERE member_id=? AND renewal_year=?",
            (member_ids["synced"], year),
        ).fetchone()
        if not existing:
            execute(
                connection,
                "INSERT INTO renewal_cycles(member_id, renewal_year, org_unit_id, due_month, "
                "status, created_at, updated_at) VALUES (?, ?, ?, 8, "
                "'PENDING_FIRST_CONTACT', ?, ?)",
                (member_ids["synced"], year, org_id, now, now),
            )

    coverage = list_cycle_coverage(
        admin["id"],
        year,
        org_unit_id=org_id,
        member_name="覆盖",
        include_synced=True,
        actionable_only=False,
    )

    assert coverage["summary"] == {
        "member_total": 6,
        "active_member_total": 4,
        "cycle_total": 1,
        "ready_to_create_count": 1,
        "missing_renewal_month_count": 1,
        "inactive_member_count": 1,
        "suspended_member_count": 1,
    }
    by_member_id = {row["member_id"]: row for row in coverage["rows"]}
    assert by_member_id[member_ids["synced"]]["sync_status"] == "SYNCED"
    assert by_member_id[member_ids["ready"]]["sync_status"] == "READY_TO_CREATE"
    assert by_member_id[member_ids["ready"]]["due_month"] == 9
    assert by_member_id[member_ids["not_due"]]["sync_status"] == "NOT_DUE_YET"
    assert by_member_id[member_ids["not_due"]]["can_create_cycle"] is False
    assert by_member_id[member_ids["missing"]]["sync_status"] == "MISSING_RENEWAL_MONTH"
    assert by_member_id[member_ids["inactive"]]["sync_status"] == "INACTIVE"
    assert by_member_id[member_ids["suspended"]]["sync_status"] == "SUSPENDED"

    actionable = list_cycle_coverage(
        admin["id"],
        year,
        org_unit_id=org_id,
        member_name="覆盖",
        include_synced=True,
    )
    assert {row["sync_status"] for row in actionable["rows"]} == {
        "READY_TO_CREATE",
        "MISSING_RENEWAL_MONTH",
    }
    assert actionable["summary"] == coverage["summary"]

    scoped_user_id = create_user(
        admin["id"],
        username=f"renewal-coverage-scoped-{suffix}",
        display_name="续费覆盖范围测试",
        password=f"test-{uuid4().hex}",
        roles=["regional_manager"],
        scopes=[{"scope_type": "UNIT", "org_unit_id": "org-suzhou"}],
    )
    scoped_coverage = list_cycle_coverage(
        scoped_user_id,
        year,
        org_unit_id=org_id,
        member_name="覆盖",
        include_synced=True,
    )
    assert scoped_coverage["summary"]["member_total"] == 0
    assert scoped_coverage["rows"] == []


def test_create_cycle_from_member_is_single_record_audited_and_idempotent() -> None:
    admin = fetch_one("SELECT id FROM app_users WHERE username='admin'")
    assert admin is not None
    now = datetime.now().isoformat()
    year = datetime.now().year
    suffix = f"{uuid4().int % 100000000:08d}"
    primary_org = f"org-renewal-create-primary-{suffix}"
    development_org = f"org-renewal-create-development-{suffix}"
    with transaction() as connection:
        for org_id, code, name in [
            (primary_org, f"RENEWAL_CREATE_PRIMARY_{suffix}", "续费建立主归属"),
            (
                development_org,
                f"RENEWAL_CREATE_DEVELOPMENT_{suffix}",
                "续费建立发展归属",
            ),
        ]:
            execute(
                connection,
                "INSERT INTO org_units(id, unit_code, name, unit_type, parent_id, "
                "is_active, created_at, updated_at) VALUES (?, ?, ?, "
                "'REGIONAL_CENTER', 'org-suzhou', 1, ?, ?)",
                (org_id, code, name, now, now),
            )
    member_id = create_member(
        admin["id"],
        member_code=f"RENEWAL-CREATE-{suffix}",
        name="续费单条建立测试",
        org_unit_id=primary_org,
        development_org_unit_id=development_org,
        phone=f"135{suffix}",
        renewal_month=f"{year + 1}-11",
    )

    with pytest.raises(ValueError, match=f"首个续费年度为{year + 1}"):
        create_cycle_from_member(
            member_id,
            admin["id"],
            renewal_year=year,
            confirmation="确认从学员主档建立续费周期",
        )
    cycle_id = create_cycle_from_member(
        member_id,
        admin["id"],
        renewal_year=year + 1,
        confirmation="确认从学员主档建立续费周期",
    )
    cycle = fetch_one("SELECT * FROM renewal_cycles WHERE id=?", (cycle_id,))
    assert cycle is not None
    assert cycle["member_id"] == member_id
    assert cycle["org_unit_id"] == primary_org
    assert cycle["due_month"] == 11
    assert cycle["status"] == "PENDING_FIRST_CONTACT"
    audit = fetch_one(
        "SELECT id FROM audit_logs WHERE action='renewals.cycle.create_from_member' "
        "AND resource_id=?",
        (str(cycle_id),),
    )
    assert audit is not None
    with pytest.raises(ValueError, match="本年度续费周期已存在"):
        create_cycle_from_member(
            member_id,
            admin["id"],
            renewal_year=year + 1,
            confirmation="确认从学员主档建立续费周期",
        )
    recurring_cycle_id = create_cycle_from_member(
        member_id,
        admin["id"],
        renewal_year=year + 2,
        confirmation="确认从学员主档建立续费周期",
    )
    assert fetch_one(
        "SELECT due_month FROM renewal_cycles WHERE id=?", (recurring_cycle_id,)
    ) == {"due_month": 11}


def test_join_date_infers_renewal_month_and_manual_override_is_preserved() -> None:
    admin = fetch_one("SELECT id FROM app_users WHERE username='admin'")
    assert admin is not None
    now = datetime.now()
    year = now.year
    suffix = f"{uuid4().int % 100000000:08d}"
    org_id = f"org-renewal-infer-{suffix}"
    with transaction() as connection:
        execute(
            connection,
            "INSERT INTO org_units(id, unit_code, name, unit_type, parent_id, "
            "is_active, created_at, updated_at) VALUES (?, ?, ?, "
            "'REGIONAL_CENTER', 'org-suzhou', 1, ?, ?)",
            (org_id, f"RENEWAL_INFER_{suffix}", "续费月份自动推导测试中心", now.isoformat(), now.isoformat()),
        )
    member_id = create_member(
        admin["id"],
        member_code=f"RENEWAL-INFER-{suffix}",
        name=f"续费月份自动推导{suffix}",
        org_unit_id=org_id,
        development_org_unit_id=None,
        phone=f"133{suffix}",
        join_date=f"{year}-04-20",
    )

    member = fetch_one(
        "SELECT renewal_month, renewal_month_overridden FROM members WHERE id=?",
        (member_id,),
    )
    assert member == {"renewal_month": f"{year + 1}-04", "renewal_month_overridden": 0}

    update_member(
        admin["id"],
        member_id,
        {"join_date": f"{year}-06-20", "renewal_month_overridden": False},
    )
    updated = fetch_one(
        "SELECT renewal_month, renewal_month_overridden FROM members WHERE id=?",
        (member_id,),
    )
    assert updated == {"renewal_month": f"{year + 1}-06", "renewal_month_overridden": 0}

    update_member(
        admin["id"],
        member_id,
        {"renewal_month": f"{year + 2}-11", "renewal_month_overridden": True},
    )
    update_member(
        admin["id"],
        member_id,
        {"join_date": f"{year}-07-20", "renewal_month_overridden": True},
    )
    manual = fetch_one(
        "SELECT renewal_month, renewal_month_overridden FROM members WHERE id=?",
        (member_id,),
    )
    assert manual == {"renewal_month": f"{year + 2}-11", "renewal_month_overridden": 1}

    update_member(
        admin["id"],
        member_id,
        {"renewal_month_overridden": False},
    )
    restored = fetch_one(
        "SELECT renewal_month, renewal_month_overridden FROM members WHERE id=?",
        (member_id,),
    )
    assert restored == {"renewal_month": f"{year + 1}-07", "renewal_month_overridden": 0}
    assert fetch_one(
        "SELECT id FROM renewal_cycles WHERE member_id=? AND renewal_year=?",
        (member_id, year),
    ) is None


def test_inferred_renewal_month_is_first_anniversary_month() -> None:
    assert inferred_renewal_month("2026-09-06") == "2027-09"
    assert inferred_renewal_month("2026-12-15") == "2027-12"
    assert inferred_renewal_month("2024-02-29") == "2025-02"


def test_past_renewal_month_maintenance_completes_existing_open_cycle() -> None:
    admin = fetch_one("SELECT id FROM app_users WHERE username='admin'")
    assert admin is not None
    # Match the service clock: local month can be ahead of UTC at month start.
    now = datetime.now(UTC)
    if now.month == 1:
        pytest.skip("当前月份没有可用于测试的历史月份")
    year = now.year
    past_month = now.month - 1
    suffix = f"{uuid4().int % 100000000:08d}"
    org_id = f"org-renewal-existing-{suffix}"
    created_at = now.isoformat()
    with transaction() as connection:
        execute(
            connection,
            "INSERT INTO org_units(id, unit_code, name, unit_type, parent_id, "
            "is_active, created_at, updated_at) VALUES (?, ?, ?, "
            "'REGIONAL_CENTER', 'org-suzhou', 1, ?, ?)",
            (
                org_id,
                f"RENEWAL_EXISTING_{suffix}",
                "历史续费已有周期测试中心",
                created_at,
                created_at,
            ),
        )
    member_id = create_member(
        admin["id"],
        member_code=f"RENEWAL-EXISTING-{suffix}",
        name=f"历史续费已有周期{suffix}",
        org_unit_id=org_id,
        development_org_unit_id=None,
        phone=f"132{suffix}",
    )
    with transaction() as connection:
        cycle_id = execute(
            connection,
            "INSERT INTO renewal_cycles(member_id, renewal_year, org_unit_id, due_month, "
            "status, created_at, updated_at) VALUES (?, ?, ?, ?, "
            "'CONTACTED_WAITING_REPLY', ?, ?)",
            (member_id, year, org_id, past_month, created_at, created_at),
        ).lastrowid

    update_member(
        admin["id"],
        member_id,
        {
            "renewal_month": f"{year}-{past_month:02d}",
            "renewal_month_overridden": True,
        },
    )

    cycle = fetch_one(
        "SELECT status, due_month, completed_at FROM renewal_cycles WHERE id=?",
        (cycle_id,),
    )
    assert cycle["status"] == "RENEWED"
    assert cycle["due_month"] == past_month
    assert cycle["completed_at"] is not None
    history = fetch_one(
        "SELECT from_status, to_status, reason FROM renewal_status_history "
        "WHERE renewal_cycle_id=? ORDER BY id DESC LIMIT 1",
        (cycle_id,),
    )
    assert history["from_status"] == "CONTACTED_WAITING_REPLY"
    assert history["to_status"] == "RENEWED"
    assert "已有周期自动标记为已续费" in history["reason"]
    audit = fetch_one(
        "SELECT id FROM audit_logs WHERE action='renewals.cycle.auto_complete_historical' "
        "AND resource_id=?",
        (str(cycle_id),),
    )
    assert audit is not None


def test_linked_member_id_prefers_unique_production_phone_match() -> None:
    phone = "13800138000"
    assert _linked_member_id(
        phone,
        "主档学员",
        "org-wujiang",
        {
            phone_hash(phone): [
                {"id": 42, "name": "生产学员", "org_unit_id": "org-wujiang"}
            ]
        },
        {},
    ) == 42


def test_save_preview_serializes_excel_datetime() -> None:
    preview = {
        "source_name": "renewals.xlsx",
        "source_sha256": "a" * 64,
        "summary": {
            "total": 1,
            "matched": 1,
            "needs_review": 0,
            "invalid": 0,
            "assistance_review": 0,
        },
        "rows": [
            {
                "row_no": 2,
                "match_status": "MASTER_PHONE_EXACT",
                "member_id": None,
                "org_unit_id": "org-wujiang",
                "due_month": 7,
                "proposed_status": "IN_COMMUNICATION",
                "history_note": "",
                "assistance_note": "",
                "issue_code": None,
                "raw": {"缴费日期": datetime(2025, 7, 1)},
            }
        ],
    }

    batch_id = save_preview(preview, actor_user_id=1)

    row = fetch_one(
        "SELECT preview_json, preview_ciphertext FROM renewal_import_batches WHERE id=?",
        (batch_id,),
    )
    saved = json.loads(row["preview_json"])
    assert saved["redacted"] is True
    encrypted = json.loads(decrypt_text(row["preview_ciphertext"]))
    assert encrypted["rows"][0]["raw"]["缴费日期"] == "2025-07-01 00:00:00"
    staging = fetch_one(
        "SELECT history_note, assistance_note, raw_json, raw_json_ciphertext "
        "FROM renewal_import_staging WHERE batch_id=?",
        (batch_id,),
    )
    assert staging["history_note"] is None
    assert staging["assistance_note"] is None
    assert staging["raw_json"] == "{}"
    assert json.loads(decrypt_text(staging["raw_json_ciphertext"]))["缴费日期"] == "2025-07-01 00:00:00"


def test_apply_preview_imports_only_confirmed_production_links() -> None:
    member = _member_for_renewal_test()
    now = datetime.now().isoformat()
    with transaction() as connection:
        batch_id = execute(
            connection,
            "INSERT INTO renewal_import_batches(source_name, source_sha256, status, preview_json, created_by, created_at) "
            "VALUES ('renewal-safety-test.xlsx', ?, 'PREVIEWED', '{}', 1, ?)",
            ("f" * 64, now),
        ).lastrowid
        rows = [
            (2, "MASTER_PHONE_EXACT", member["id"], 7, "IN_COMMUNICATION", None),
            (3, "NEEDS_REVIEW", member["id"], 8, "NOT_RENEWING", "MASTER_PHONE_DUPLICATE"),
            (4, "MASTER_NAME_CENTER_EXACT", None, 9, "PENDING_FIRST_CONTACT", None),
        ]
        for row_no, match_status, member_id, due_month, status, issue_code in rows:
            execute(
                connection,
                "INSERT INTO renewal_import_staging("
                "batch_id,row_no,match_status,member_id,org_unit_id,due_month,"
                "proposed_status,raw_json,issue_code,created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, '{}', ?, ?)",
                (
                    batch_id,
                    row_no,
                    match_status,
                    member_id,
                    member["org_unit_id"],
                    due_month,
                    status,
                    issue_code,
                    now,
                ),
            )

    result = apply_preview(batch_id, 1, 2097, "确认正式导入续费周期")

    assert result == {"created": 1, "updated": 0, "skipped": 2}
    cycle = fetch_one(
        "SELECT due_month, status FROM renewal_cycles WHERE member_id=? AND renewal_year=2097",
        (member["id"],),
    )
    assert cycle == {"due_month": 7, "status": "IN_COMMUNICATION"}

    rollback = rollback_import(batch_id, 1, "确认回滚续费导入批次")
    assert rollback == {"deleted_cycles": 1}
    assert fetch_one(
        "SELECT id FROM renewal_cycles WHERE member_id=? AND renewal_year=2097",
        (member["id"],),
    ) is None
    assert fetch_one(
        "SELECT status FROM renewal_import_batches WHERE id=?", (batch_id,)
    )["status"] == "ROLLED_BACK"


def test_apply_preview_preserves_imported_org_for_history_but_uses_member_org_scope() -> None:
    admin = fetch_one("SELECT id FROM app_users WHERE username='admin'")
    assert admin is not None
    now = datetime.now().isoformat()
    suffix = f"{uuid4().int % 100000000:08d}"
    primary_org = f"org-renewal-import-primary-{suffix}"
    development_org = f"org-renewal-import-development-{suffix}"
    with transaction() as connection:
        for org_id, code, name in [
            (primary_org, f"RENEWAL_IMPORT_PRIMARY_{suffix}", "Excel旧分中心"),
            (development_org, f"RENEWAL_IMPORT_DEVELOPMENT_{suffix}", "数据库发展分中心"),
        ]:
            execute(
                connection,
                "INSERT INTO org_units(id, unit_code, name, unit_type, parent_id, is_active, created_at, updated_at) "
                "VALUES (?, ?, ?, 'REGIONAL_CENTER', 'org-suzhou', 1, ?, ?)",
                (org_id, code, name, now, now),
            )
    member_id = create_member(
        admin["id"],
        member_code=f"RENEWAL-IMPORT-SOURCE-{suffix}",
        name="导入来源学员",
        org_unit_id=primary_org,
        development_org_unit_id=development_org,
        phone=f"138{suffix}",
    )
    with transaction() as connection:
        batch_id = execute(
            connection,
            "INSERT INTO renewal_import_batches(source_name, source_sha256, status, preview_json, created_by, created_at) "
            "VALUES ('initial-renewal.xlsx', ?, 'PREVIEWED', '{}', ?, ?)",
            ("a" * 64, admin["id"], now),
        ).lastrowid
        execute(
            connection,
            "INSERT INTO renewal_import_staging(batch_id, row_no, match_status, member_id, org_unit_id, due_month, proposed_status, raw_json, created_at) "
            "VALUES (?, 2, 'MASTER_PHONE_EXACT', ?, ?, 8, 'IN_COMMUNICATION', '{}', ?)",
            (batch_id, member_id, development_org, now),
        )

    renewal_year = 2098 + uuid4().int % 10
    result = apply_preview(batch_id, admin["id"], renewal_year, "确认正式导入续费周期")
    assert result == {"created": 1, "updated": 0, "skipped": 0}
    cycle = fetch_one(
        "SELECT org_unit_id FROM renewal_cycles WHERE member_id=? AND renewal_year=?",
        (member_id, renewal_year),
    )
    assert cycle["org_unit_id"] == development_org
    rollback_import(batch_id, admin["id"], "确认回滚续费导入批次")


def test_apply_preview_refuses_to_overwrite_existing_year_cycle() -> None:
    member = _member_for_renewal_test()
    now = datetime.now().isoformat()
    with transaction() as connection:
        execute(
            connection,
            "INSERT OR IGNORE INTO renewal_cycles(member_id, renewal_year, org_unit_id, due_month, status, created_at, updated_at) "
            "VALUES (?, 2096, ?, 6, 'PENDING_FIRST_CONTACT', ?, ?)",
            (member["id"], member["org_unit_id"], now, now),
        )
        batch_id = execute(
            connection,
            "INSERT INTO renewal_import_batches(source_name, source_sha256, status, preview_json, created_by, created_at) "
            "VALUES ('renewal-overwrite-test.xlsx', ?, 'PREVIEWED', '{}', 1, ?)",
            ("e" * 64, now),
        ).lastrowid
        execute(
            connection,
            "INSERT INTO renewal_import_staging("
            "batch_id,row_no,match_status,member_id,org_unit_id,due_month,proposed_status,raw_json,created_at) "
            "VALUES (?, 2, 'MASTER_PHONE_EXACT', ?, ?, 7, 'IN_COMMUNICATION', '{}', ?)",
            (batch_id, member["id"], member["org_unit_id"], now),
        )

    with pytest.raises(ValueError, match="目标年度已存在续费周期"):
        apply_preview(batch_id, 1, 2096, "确认正式导入续费周期")
    assert fetch_one(
        "SELECT due_month, status FROM renewal_cycles WHERE member_id=? AND renewal_year=2096",
        (member["id"],),
    ) == {"due_month": 6, "status": "PENDING_FIRST_CONTACT"}


def test_renewal_cycle_followup_and_status_update() -> None:
    member = _member_for_renewal_test()
    now = datetime.now().isoformat()
    with transaction() as connection:
        cycle_id = execute(
            connection,
            "INSERT INTO renewal_cycles(member_id, renewal_year, org_unit_id, due_month, status, created_at, updated_at) "
            "VALUES (?, 2099, ?, 7, 'PENDING_FIRST_CONTACT', ?, ?)",
            (member["id"], member["org_unit_id"], now, now),
        ).lastrowid
        execute(
            connection,
            "INSERT OR IGNORE INTO org_units(id, unit_code, name, unit_type, parent_id, is_active, created_at, updated_at) "
            "VALUES ('org-renewal-other', 'RENEWAL_OTHER', '续费测试异地分中心', 'REGIONAL_CENTER', 'org-suzhou', 1, ?, ?)",
            (now, now),
        )
    expected_next_followup_at = _normalize_followup_datetime("9-28")
    followup_id = add_followup(
        cycle_id,
        1,
        channel="PHONE",
        summary="已完成首次续费联系",
        intention="继续沟通",
        next_followup_at="9-28",
    )
    update_cycle(cycle_id, 1, status="IN_COMMUNICATION", assigned_user_id=1)
    followups = list_followups(cycle_id, 1)
    assert followups[0]["id"] == followup_id
    assert followups[0]["next_followup_at"] == expected_next_followup_at
    cycle = fetch_one(
        "SELECT status, assigned_user_id FROM renewal_cycles WHERE id=?", (cycle_id,)
    )
    assert cycle["status"] == "IN_COMMUNICATION"
    assert cycle["assigned_user_id"] == 1
    audit = fetch_one(
        "SELECT after_json FROM audit_logs WHERE action='renewals.cycle.update' "
        "AND resource_id=? ORDER BY id DESC LIMIT 1",
        (str(cycle_id),),
    )
    assert json.loads(audit["after_json"])["assigned_user_id"] == 1
    update_cycle(cycle_id, 1, status="RENEWED")
    assert fetch_one(
        "SELECT completed_at FROM renewal_cycles WHERE id=?", (cycle_id,)
    )["completed_at"] is not None
    update_cycle(cycle_id, 1, status="IN_COMMUNICATION")
    assert fetch_one(
        "SELECT completed_at FROM renewal_cycles WHERE id=?", (cycle_id,)
    )["completed_at"] is None
    with pytest.raises(ValueError, match="不能超过64个字符"):
        update_cycle(cycle_id, 1, result="超长结果" * 20)


def _status_sync_fixture(member_status: str) -> tuple[int, int, int]:
    admin = fetch_one("SELECT id FROM app_users WHERE username='admin'")
    assert admin is not None
    suffix = uuid4().hex[:10]
    center_id = "renewal-status-center"
    now = datetime.now(UTC).isoformat()
    with transaction() as connection:
        execute(
            connection,
            "INSERT OR IGNORE INTO org_units(id, unit_code, name, unit_type, parent_id, is_active, created_at, updated_at) "
            "VALUES (?, 'RENEWAL_STATUS_CENTER', '续费状态同步测试中心', 'REGIONAL_CENTER', 'org-suzhou', 1, ?, ?)",
            (center_id, now, now),
        )
    member_id = create_member(
        admin["id"],
        member_code=f"RENEWAL-STATUS-{suffix}",
        name=f"续费状态测试学长{suffix}",
        org_unit_id=center_id,
        development_org_unit_id=None,
        phone=None,
        status=member_status,
    )
    with transaction() as connection:
        cycle_id = execute(
            connection,
            "INSERT INTO renewal_cycles(member_id, renewal_year, org_unit_id, due_month, "
            "status, created_at, updated_at) VALUES (?, 2099, ?, 11, "
            "'PENDING_FIRST_CONTACT', ?, ?)",
            (member_id, center_id, now, now),
        ).lastrowid
    return int(member_id), int(cycle_id), int(admin["id"])


def test_followup_uses_current_member_status_without_losing_cycle():
    from app.services.renewals import list_stage_board

    member_id, cycle_id, admin_id = _status_sync_fixture("ACTIVE")
    name = fetch_one("SELECT name FROM members WHERE id=?", (member_id,))["name"]
    filters = dict(member_name=name, org_unit_id="renewal-status-center")
    assert [row["id"] for row in list_cycles(admin_id, 2099, due_month=11, **filters)] == [cycle_id]
    with transaction() as connection:
        execute(connection, "UPDATE members SET status='INACTIVE' WHERE id=?", (member_id,))
    for mode in ("UNRENEWED", "ALL"):
        assert list_cycles(admin_id, 2099, due_month=11, renewal_status=mode, **filters) == []
    assert list_stage_board(admin_id, 2099, **filters) == []
    assert fetch_one("SELECT member_id FROM renewal_cycles WHERE id=?", (cycle_id,))["member_id"] == member_id


def test_pending_renewal_follows_member_month_and_year():
    from app.services.renewals import get_action_card, list_overview

    member_id, cycle_id, admin_id = _status_sync_fixture("ACTIVE")
    name = fetch_one("SELECT name FROM members WHERE id=?", (member_id,))["name"]
    filters = dict(member_name=name, org_unit_id="renewal-status-center", include_rescheduled=True)
    update_member(admin_id, member_id, {"renewal_month": "2099-12", "renewal_month_overridden": True})
    assert list_cycles(admin_id, 2099, due_month=11, **filters) == []
    row, = list_cycles(admin_id, 2099, due_month=12, **filters)
    assert row["id"] == cycle_id
    assert get_action_card(cycle_id, admin_id)["cycle"]["due_month"] == 12

    update_member(admin_id, member_id, {"renewal_month": "2100-03", "renewal_month_overridden": True})
    assert list_cycles(admin_id, 2099, **filters) == []
    assert not any(row["count"] for row in list_overview(admin_id, 2099)["rows"]
                   if row["org_unit_id"] == filters["org_unit_id"] and row["due_month"] == 12)
    assert list_cycles(admin_id, 2100, due_month=11, **filters) == []
    def march_total():
        return sum(row["count"] for row in list_overview(admin_id, 2100)["rows"]
                   if row["org_unit_id"] == filters["org_unit_id"] and row["due_month"] == 3)
    before = march_total()
    assert before >= 1
    projected, = list_cycles(admin_id, 2100, due_month=3, **filters)
    assert projected["is_projection"] and projected["member_id"] == member_id
    assert fetch_one("SELECT due_month FROM renewal_cycles WHERE id=?", (cycle_id,))["due_month"] == 11
    new_id = create_cycle_from_member(
        member_id, admin_id, renewal_year=2100, confirmation="确认从学员主档建立续费周期",
    )
    assert march_total() == before
    new_row, = list_cycles(admin_id, 2100, due_month=3, **filters)
    assert new_row["id"] == new_id and not new_row.get("is_projection")


def test_live_renewed_reactivates_inactive_member_with_history_and_audit() -> None:
    member_id, cycle_id, admin_id = _status_sync_fixture("INACTIVE")

    result = update_cycle(cycle_id, admin_id, status="RENEWED")

    assert result["member_status_sync"]["code"] == "REACTIVATED"
    assert fetch_one("SELECT status FROM members WHERE id=?", (member_id,))["status"] == "ACTIVE"
    history = fetch_one(
        "SELECT change_type, before_json, after_json FROM member_change_history "
        "WHERE member_id=? AND change_type='RENEWAL_REACTIVATION' ORDER BY id DESC LIMIT 1",
        (member_id,),
    )
    assert history is not None
    assert json.loads(history["before_json"]) == {"status": "INACTIVE"}
    assert json.loads(history["after_json"]) == {
        "status": "ACTIVE",
        "source": "RENEWAL_RENEWED",
        "renewal_cycle_id": cycle_id,
    }
    audit = fetch_one(
        "SELECT result, before_json, after_json FROM audit_logs "
        "WHERE action='members.status.sync_from_renewal' AND resource_id=? "
        "ORDER BY id DESC LIMIT 1",
        (str(member_id),),
    )
    assert audit is not None
    assert audit["result"] == "SUCCESS"
    assert json.loads(audit["after_json"])["source"] == "RENEWAL_RENEWED"


def test_active_member_is_not_changed_or_given_duplicate_member_history() -> None:
    member_id, cycle_id, admin_id = _status_sync_fixture("ACTIVE")

    result = update_cycle(cycle_id, admin_id, status="RENEWED")

    assert result["member_status_sync"]["code"] == "UNCHANGED"
    assert fetch_one("SELECT status FROM members WHERE id=?", (member_id,))["status"] == "ACTIVE"
    assert fetch_one(
        "SELECT COUNT(*) AS count FROM member_change_history "
        "WHERE member_id=? AND change_type='RENEWAL_REACTIVATION'",
        (member_id,),
    )["count"] == 0


def test_suspended_member_returns_conflict_without_overwriting_master_status() -> None:
    member_id, cycle_id, admin_id = _status_sync_fixture("SUSPENDED")

    result = update_cycle(cycle_id, admin_id, status="RENEWED")

    assert result["member_status_sync"]["code"] == "MEMBER_STATUS_CONFLICT"
    assert "暂停状态" in result["member_status_sync"]["message"]
    assert fetch_one("SELECT status FROM members WHERE id=?", (member_id,))["status"] == "SUSPENDED"
    assert fetch_one(
        "SELECT COUNT(*) AS count FROM member_change_history "
        "WHERE member_id=? AND change_type='RENEWAL_REACTIVATION'",
        (member_id,),
    )["count"] == 0
    audit = fetch_one(
        "SELECT result, after_json FROM audit_logs "
        "WHERE action='members.status.sync_from_renewal' AND resource_id=? "
        "ORDER BY id DESC LIMIT 1",
        (str(member_id),),
    )
    assert audit is not None
    assert audit["result"] == "CONFLICT"
    assert json.loads(audit["after_json"])["code"] == "MEMBER_STATUS_CONFLICT"


@pytest.mark.parametrize("status", ["DEFERRED", "NOT_RENEWING"])
def test_non_live_renewal_results_do_not_change_member_status(status: str) -> None:
    member_id, cycle_id, admin_id = _status_sync_fixture("INACTIVE")
    with transaction() as connection:
        execute(
            connection,
            "UPDATE renewal_cycles SET status=? WHERE id=?",
            (status, cycle_id),
        )

    # A later edit of the same result is not an explicit transition into
    # RENEWED, so no status mapping is applied.
    result = update_cycle(cycle_id, admin_id, status=status)

    assert result["member_status_sync"]["code"] == "NOT_APPLICABLE"
    assert fetch_one("SELECT status FROM members WHERE id=?", (member_id,))["status"] == "INACTIVE"
    assert fetch_one(
        "SELECT COUNT(*) AS count FROM member_change_history "
        "WHERE member_id=? AND change_type='RENEWAL_REACTIVATION'",
        (member_id,),
    )["count"] == 0


def test_historical_auto_reconciliation_does_not_reactivate_inactive_member() -> None:
    member_id, _, admin_id = _status_sync_fixture("INACTIVE")
    now = datetime(2026, 8, 26, tzinfo=UTC)
    with transaction() as connection:
        cycle_id = maybe_create_historical_cycle(
            connection,
            member_id=member_id,
            actor_user_id=admin_id,
            member_status="INACTIVE",
            renewal_month="2026-07",
            org_unit_id="renewal-status-center",
            renewal_year=2026,
            now=now,
        )

    assert cycle_id is None
    assert fetch_one("SELECT status FROM members WHERE id=?", (member_id,))["status"] == "INACTIVE"
    assert fetch_one(
        "SELECT COUNT(*) AS count FROM member_change_history "
        "WHERE member_id=? AND change_type='RENEWAL_REACTIVATION'",
        (member_id,),
    )["count"] == 0


def test_historical_auto_reconciliation_never_creates_pre_first_renewal_cycle() -> None:
    member_id, _, admin_id = _status_sync_fixture("ACTIVE")
    with transaction() as connection:
        cycle_id = maybe_create_historical_cycle(
            connection,
            member_id=member_id,
            actor_user_id=admin_id,
            member_status="ACTIVE",
            renewal_month="2027-04",
            org_unit_id="renewal-status-center",
            renewal_year=2026,
            now=datetime(2026, 9, 10, tzinfo=UTC),
        )

    assert cycle_id is None
    assert fetch_one(
        "SELECT id FROM renewal_cycles WHERE member_id=? AND renewal_year=2026",
        (member_id,),
    ) is None


def test_import_snapshot_renewed_does_not_reactivate_inactive_member() -> None:
    member_id, _, admin_id = _status_sync_fixture("INACTIVE")
    preview = {
        "source_name": "historical-renewal.xlsx",
        "source_sha256": uuid4().hex,
        "summary": {"total": 1},
        "rows": [
            {
                "row_no": 2,
                "name": "历史导入测试学长",
                "center_name": "苏州分中心",
                "class_name": "",
                "due_month": 7,
                "match_status": "MATCHED",
                "issue_code": "",
                "proposed_status": "RENEWED",
                "history_note": "历史导入",
                "assistance_note": "",
                "member_id": member_id,
                "org_unit_id": "renewal-status-center",
                "raw": {"姓名": "历史导入测试学长"},
            }
        ],
    }
    batch_id = save_preview(preview, admin_id)
    apply_preview(batch_id, admin_id, 2098, "确认正式导入续费周期")

    assert fetch_one("SELECT status FROM members WHERE id=?", (member_id,))["status"] == "INACTIVE"
    assert fetch_one(
        "SELECT COUNT(*) AS count FROM member_change_history "
        "WHERE member_id=? AND change_type='RENEWAL_REACTIVATION'",
        (member_id,),
    )["count"] == 0


def test_renewed_status_sync_is_atomic_and_rolls_back_on_audit_failure(monkeypatch) -> None:
    member_id, cycle_id, admin_id = _status_sync_fixture("INACTIVE")
    from app.services import renewals as renewals_service

    original_write_audit = renewals_service.write_audit

    def fail_member_sync_audit(connection, **kwargs):
        if kwargs.get("action") == "members.status.sync_from_renewal":
            raise RuntimeError("forced member sync audit failure")
        return original_write_audit(connection, **kwargs)

    monkeypatch.setattr(renewals_service, "write_audit", fail_member_sync_audit)
    with pytest.raises(RuntimeError, match="forced member sync audit failure"):
        update_cycle(cycle_id, admin_id, status="RENEWED")

    assert fetch_one("SELECT status FROM members WHERE id=?", (member_id,))["status"] == "INACTIVE"
    assert fetch_one("SELECT status FROM renewal_cycles WHERE id=?", (cycle_id,))["status"] == "PENDING_FIRST_CONTACT"
    assert fetch_one(
        "SELECT COUNT(*) AS count FROM renewal_status_history "
        "WHERE renewal_cycle_id=? AND to_status='RENEWED'",
        (cycle_id,),
    )["count"] == 0
    assert fetch_one(
        "SELECT COUNT(*) AS count FROM member_change_history "
        "WHERE member_id=? AND change_type='RENEWAL_REACTIVATION'",
        (member_id,),
    )["count"] == 0


def test_renewal_current_attribution_uses_member_org_not_development_org() -> None:
    admin = fetch_one("SELECT id FROM app_users WHERE username='admin'")
    assert admin is not None
    suffix = uuid4().hex[:8]
    current_org = f"renewal-current-org-{suffix}"
    development_org = f"renewal-development-org-{suffix}"
    now = datetime.now(UTC).isoformat()
    with transaction() as connection:
        for org_id, code, name in (
            (current_org, f"RENEWAL_CURRENT_{suffix}", "续费当前归属测试中心"),
            (development_org, f"RENEWAL_DEVELOPMENT_{suffix}", "续费发展归属测试中心"),
        ):
            execute(
                connection,
                "INSERT INTO org_units(id, unit_code, name, unit_type, parent_id, is_active, created_at, updated_at) "
                "VALUES (?, ?, ?, 'REGIONAL_CENTER', 'org-suzhou', 1, ?, ?)",
                (org_id, code, name, now, now),
            )
    member_id = create_member(
        admin["id"],
        member_code=f"RENEWAL-ORG-{suffix}",
        name=f"续费归属测试学长{suffix}",
        org_unit_id=current_org,
        development_org_unit_id=development_org,
        phone=None,
    )
    with transaction() as connection:
        execute(
            connection,
            "INSERT INTO renewal_cycles(member_id, renewal_year, org_unit_id, due_month, status, created_at, updated_at) "
            "VALUES (?, 2097, ?, 11, 'PENDING_FIRST_CONTACT', ?, ?)",
            (member_id, development_org, now, now),
        )

    rows = list_cycles(
        admin["id"], 2097, org_unit_id=current_org, renewal_status="ALL", include_past=True
    )
    assert any(row["member_id"] == member_id for row in rows)
    assert all(row["org_unit_id"] == current_org for row in rows)
    assert list_cycles(
        admin["id"], 2097, org_unit_id=development_org, renewal_status="ALL", include_past=True
    ) == []


def test_member_status_reconciliation_is_read_only_scoped_and_privacy_safe() -> None:
    member_id, cycle_id, admin_id = _status_sync_fixture("INACTIVE")
    now = datetime.now(UTC).isoformat()
    with transaction() as connection:
        batch_id = execute(
            connection,
            "INSERT INTO renewal_import_batches(source_name, source_sha256, status, preview_json, created_by, created_at) "
            "VALUES ('reconciliation-import.xlsx', ?, 'APPLIED', '{}', ?, ?)",
            (uuid4().hex, admin_id, now),
        ).lastrowid
        execute(
            connection,
            "UPDATE renewal_cycles SET status='RENEWED', completed_at=?, source_batch_id=? WHERE id=?",
            (now, batch_id, cycle_id),
        )
        execute(
            connection,
            "INSERT INTO renewal_status_history(renewal_cycle_id, from_status, to_status, reason, changed_by, created_at) "
            "VALUES (?, 'PENDING_FIRST_CONTACT', 'RENEWED', '续费名单正式导入（批次 #test）', ?, ?)",
            (cycle_id, admin_id, now),
        )

    data = list_member_status_reconciliation(
        admin_id, org_unit_id="renewal-status-center"
    )
    row = next(item for item in data["rows"] if item["member_id"] == member_id)
    assert row["renewal_cycle_id"] == cycle_id
    assert row["member_status"] == "INACTIVE"
    assert row["evidence"] == "IMPORT_SNAPSHOT"
    assert "phone" not in row
    assert "summary" not in row
    assert fetch_one("SELECT status FROM members WHERE id=?", (member_id,))["status"] == "INACTIVE"

    out_of_scope_org = "renewal-reconciliation-outside"
    with transaction() as connection:
        execute(
            connection,
            "INSERT OR IGNORE INTO org_units(id, unit_code, name, unit_type, parent_id, is_active, created_at, updated_at) "
            "VALUES (?, 'RENEWAL_RECON_OUTSIDE', '续费核验越权测试中心', 'REGIONAL_CENTER', 'org-suzhou', 1, ?, ?)",
            (out_of_scope_org, now, now),
        )
    out_of_scope_user = create_user(
        admin_id,
        username=f"renewal-reconciliation-out-{uuid4().hex[:8]}",
        display_name="续费核验越权测试",
        password="renewal-reconciliation-test-password",
        roles=["ops_center_operations"],
        scopes=[{"scope_type": "UNIT", "org_unit_id": out_of_scope_org}],
    )
    with pytest.raises(renewals_api.HTTPException) as exc:
        renewals_api.member_status_reconciliation(
            org_unit_id="renewal-status-center", user={"id": out_of_scope_user}
        )
    assert exc.value.status_code == 403


def test_followup_datetime_accepts_shorthand_and_rejects_invalid_input() -> None:
    reference = datetime(2026, 8, 26, 12, 0, tzinfo=UTC)
    assert _normalize_followup_datetime("9-28", now=reference) == (
        "2026-09-28 00:00:00"
    )
    assert _normalize_followup_datetime("1-5", now=datetime(2026, 12, 20)) == (
        "2027-01-05 00:00:00"
    )
    assert _normalize_followup_datetime("2026-09-28T09:30:00+08:00") == (
        "2026-09-28 09:30:00"
    )
    assert _normalize_followup_datetime("2026-09-28") == "2026-09-28 00:00:00"
    assert _normalize_followup_datetime("2026-10-15T00:30:00+08:00") == "2026-10-15 00:30:00"
    assert _normalize_followup_datetime("2026-10-14T16:30:00Z") == "2026-10-15 00:30:00"
    with pytest.raises(ValueError, match="下次跟进时间格式无效"):
        _normalize_followup_datetime("不是日期")


def test_renewal_assignee_requires_manage_permission_and_matching_scope() -> None:
    member = _member_for_renewal_test()
    admin = fetch_one("SELECT id FROM app_users WHERE username='admin'")
    assert admin is not None
    now = datetime.now().isoformat()
    with transaction() as connection:
        cycle_id = execute(
            connection,
            "INSERT INTO renewal_cycles(member_id, renewal_year, org_unit_id, due_month, status, created_at, updated_at) "
            "VALUES (?, 2098, ?, 7, 'PENDING_FIRST_CONTACT', ?, ?)",
            (member["id"], member["org_unit_id"], now, now),
        ).lastrowid
    read_only_assignee = create_user(
        admin["id"],
        username="renewal-read-only-assignee",
        display_name="续费只读候选",
        password="renewal-read-only-password",
        roles=["read_only"],
        scopes=[{"scope_type": "SUBTREE", "org_unit_id": "org-suzhou"}],
    )
    with pytest.raises(ValueError, match="续费运营权限"):
        update_cycle(cycle_id, admin["id"], assigned_user_id=read_only_assignee)
    out_of_scope_assignee = create_user(
        admin["id"],
        username="renewal-out-of-scope-assignee",
        display_name="续费异地候选",
        password="renewal-out-of-scope-password",
        roles=["regional_manager"],
        scopes=[{"scope_type": "SUBTREE", "org_unit_id": "org-renewal-other"}],
    )
    with pytest.raises(ValueError, match="不在续费归属组织范围"):
        update_cycle(cycle_id, admin["id"], assigned_user_id=out_of_scope_assignee)
    candidates = list_assignees(admin["id"], member["org_unit_id"])
    assert admin["id"] in {candidate["id"] for candidate in candidates}
    assert read_only_assignee not in {candidate["id"] for candidate in candidates}
    assert out_of_scope_assignee not in {candidate["id"] for candidate in candidates}


def test_overview_includes_active_profile_without_target_year_cycle():
    member_id, cycle_id, admin_id = _status_sync_fixture("ACTIVE")
    def count():
        return sum(r["count"] for r in list_overview(admin_id, 2101)["rows"]
                   if r["org_unit_id"] == "renewal-status-center" and r["due_month"] == 6)
    baseline = count()
    update_member(admin_id, member_id, {"renewal_month": "2101-06", "renewal_month_overridden": True})
    assert count() == baseline + 1
    update_member(admin_id, member_id, {"status": "SUSPENDED"})
    assert count() == baseline
