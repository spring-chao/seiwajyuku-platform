from __future__ import annotations

import csv
import io
import json
import re
import secrets
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from typing import Any

from app.core.privacy import decrypt_text, encrypt_text, normalize_phone, phone_hash, protected_phone
from app.core.settings import get_settings
from app.core.business_time import business_today
from app.db import execute, fetch_all, fetch_one, transaction
from app.services.audit import write_audit
from app.services.birthday_calendar import normalize_lunar_birthday
from app.services.iam import accessible_org_ids, user_context
from app.services.organization_policy import (
    is_valid_member_class_parent,
    is_valid_member_primary_org,
)
from app.services.renewals import maybe_create_historical_cycle
from app.services.volunteer_positions import (
    MEMBER_ADMIN_CURRENT_SERVICE_SOURCE,
    get_current_member_study_orgs,
    read_member_current_volunteer_position,
    set_member_current_volunteer_position,
    sync_member_current_volunteer_scope,
)


# Class and group names are presentation fields derived from the organization
# master.  Never fall back to the legacy text columns here: doing so would make
# a profile or renewal row look assigned after its formal relation ended.
from app.services.study_membership import (
    CURRENT_CLASS_NAME_SQL as CURRENT_STUDY_CLASS_NAME_SQL,
    CURRENT_GROUP_NAME_SQL as CURRENT_STUDY_GROUP_NAME_SQL,
    CURRENT_CLASS_ID_SQL as CURRENT_STUDY_CLASS_ID_SQL,
    CURRENT_GROUP_ID_SQL as CURRENT_STUDY_GROUP_ID_SQL,
    effective_relation_sql,
)


PROFILE_APPLICATION_FIELDS = ('political_status', 'social_role', 'email', 'invoice_type', 'invoice_title', 'invoice_tax_id', 'goal_years', 'revenue_growth_target', 'profit_growth_target')
INVOICE_PROFILE_FIELDS = {"invoice_title", "invoice_tax_id"}


def _as_utc(value: str | datetime) -> datetime:
    # SQLite returns timestamps as strings, while PyMySQL returns DATETIME
    # columns as datetime objects. Contact access must support both drivers.
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def inferred_membership_years(join_date: str | datetime | None) -> float | None:
    """Infer elapsed membership years from the join date to the current day."""
    if not join_date:
        return None
    joined = (
        join_date.date()
        if isinstance(join_date, datetime)
        else datetime.fromisoformat(str(join_date)).date()
    )
    today = business_today(datetime.now(UTC))
    if joined > today:
        return 0.0
    return round((today - joined).days / 365.2425, 1)


def inferred_renewal_month(join_date: str | datetime | None) -> str | None:
    """Return the first eligible renewal month, one full year after joining."""
    if not join_date:
        return None
    if isinstance(join_date, datetime):
        joined = join_date.date()
    else:
        try:
            joined = datetime.fromisoformat(str(join_date).strip()).date()
        except ValueError:
            return None
    if joined.year >= 9999:
        return None
    return f"{joined.year + 1:04d}-{joined.month:02d}"


def effective_membership_years(
    join_date: str | datetime | None,
    stored_years: float | None,
    overridden: bool | int | None,
) -> float | None:
    if overridden and stored_years is not None:
        return float(stored_years)
    return inferred_membership_years(join_date)


def legacy_employee_count(company_size: str | None) -> int | None:
    match = re.search(r"([0-9][0-9,]*)\s*人", company_size or "")
    return int(match.group(1).replace(",", "")) if match else None


def legacy_annual_sales(company_size: str | None) -> str | None:
    match = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*万(?:元)?", company_size or "")
    return match.group(1) if match else None


def can_access_member(
    member_id: int, primary_org_id: str, allowed: set[str] | None
) -> bool:
    try:
        resolve_member_scope(member_id, primary_org_id, allowed)
    except PermissionError:
        return False
    return True


def resolve_member_scope(
    member_id: int, primary_org_id: str, allowed: set[str] | None
) -> str:
    """Resolve the formal member relation used to scope a task or contact."""
    if allowed is None or primary_org_id in allowed:
        return primary_org_id
    if not allowed:
        raise PermissionError("学员不在组织授权范围内")
    placeholders = ",".join("?" for _ in allowed)
    now = datetime.now(UTC).isoformat()
    relation = fetch_one(
        "SELECT mor.org_unit_id FROM member_org_relations mor JOIN members m ON m.id=mor.member_id "
        f"WHERE mor.member_id=? AND mor.org_unit_id IN ({placeholders}) "
        f"AND {effective_relation_sql('mor')} "
        f"AND (mor.relation_type NOT IN ('STUDY_GROUP','STUDY_CLASS','SPECIAL_COHORT') OR mor.org_unit_id=CASE WHEN mor.relation_type='STUDY_GROUP' THEN {CURRENT_STUDY_GROUP_ID_SQL} ELSE {CURRENT_STUDY_CLASS_ID_SQL} END) "
        "ORDER BY CASE mor.relation_type "
        "WHEN 'STUDY_GROUP' THEN 1 WHEN 'STUDY_CLASS' THEN 2 "
        "WHEN 'DEVELOPMENT_RELATION' THEN 3 ELSE 4 END, mor.id LIMIT 1",
        (member_id, *sorted(allowed)),
    )
    if not relation:
        raise PermissionError("学员不在组织授权范围内")
    return relation["org_unit_id"]


def create_member(
    actor_user_id: int,
    *,
    member_code: str | None,
    name: str,
    org_unit_id: str,
    development_org_unit_id: str | None,
    phone: str | None,
    company_name: str | None = None,
    gender: str | None = None,
    district: str | None = None,
    company_address: str | None = None,
    class_name: str | None = None,
    class_committee_name: str | None = None,
    group_name: str | None = None,
    class_org_unit_id: str | None = None,
    group_org_unit_id: str | None = None,
    birthday: str | None = None,
    birthday_lunar: str | None = None,
    join_date: str | None = None,
    study_start_date: str | None = None,
    membership_years: float | None = None,
    renewal_month: str | None = None,
    renewal_month_overridden: bool | None = None,
    status: str = "ACTIVE",
    position: str | None = None,
    referrer: str | None = None,
    referrer_center: str | None = None,
    industry_category: str | None = None,
    industry: str | None = None,
    company_products: str | None = None,
    annual_sales: str | None = None,
    employee_count: int | None = None,
    company_size: str | None = None,
    profit_margin: str | None = None,
    political_status: str | None = None,
    social_role: str | None = None,
    email: str | None = None,
    invoice_type: str | None = None,
    invoice_title: str | None = None,
    invoice_tax_id: str | None = None,
    goal_years: str | None = None,
    revenue_growth_target: str | None = None,
    profit_growth_target: str | None = None,
    notes: str | None = None,
    connection: Any | None = None,
    source_type: str = "MEMBER_CREATE",
    audit_action: str = "members.create",
    protected_phone_fields: dict[str, str] | None = None,
    enterprise_financial_ciphertext: str | None = None,
) -> int:
    if source_type not in {"MEMBER_CREATE", "ENROLLMENT_APPLICATION"}:
        raise ValueError("不支持的学员创建来源")
    if source_type != "ENROLLMENT_APPLICATION" and (invoice_title or invoice_tax_id):
        if "members:enterprise_view" not in (user_context(actor_user_id) or {}).get("permissions", []):
            raise PermissionError("当前角色不能维护开票资料")

    def select_one(statement: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        if connection is None:
            return fetch_one(statement, params)
        row = execute(connection, statement, params).fetchone()
        return dict(row) if row else None

    def select_all(statement: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        if connection is None:
            return fetch_all(statement, params)
        return [dict(row) for row in execute(connection, statement, params).fetchall()]

    allowed = accessible_org_ids(actor_user_id)
    if allowed is not None and org_unit_id not in allowed:
        raise PermissionError("不能在授权组织之外创建学长")
    primary_org = select_one(
        "SELECT unit_type, parent_id, is_active FROM org_units WHERE id=?", (org_unit_id,)
    )
    if not primary_org or not primary_org["is_active"]:
        raise ValueError("所属管理单元不存在或已停用")
    if not is_valid_member_primary_org(
        org_unit_id=org_unit_id,
        unit_type=primary_org["unit_type"],
        parent_id=primary_org.get("parent_id"),
    ):
        raise ValueError("学员主归属必须是正式区域分中心或无锡指导团")
    if development_org_unit_id:
        development_org = select_one(
            "SELECT unit_type, is_active FROM org_units WHERE id=?",
            (development_org_unit_id,),
        )
        if not development_org or not development_org["is_active"]:
            raise ValueError("发展组织不存在或已停用")
        if development_org["unit_type"] not in {"ROOT", "REGIONAL_CENTER"}:
            raise ValueError("发展组织必须是根节点或分中心")
        if allowed is not None and development_org_unit_id not in allowed:
            raise PermissionError("不能将学长关联到授权范围外的发展组织")
    if protected_phone_fields is not None:
        if phone and phone.strip():
            raise ValueError("受保护手机号字段与明文手机号不能同时提供")
        required_phone_keys = {
            "phone_ciphertext", "phone_hash", "phone_last4", "phone_masked"
        }
        if set(protected_phone_fields) != required_phone_keys or not all(
            protected_phone_fields.get(key) for key in required_phone_keys
        ):
            raise ValueError("受保护手机号字段不完整")
        fields: dict[str, str | None] = dict(protected_phone_fields)
    else:
        fields = (
            protected_phone(phone)
            if phone and phone.strip()
            else {
                "phone_ciphertext": None,
                "phone_hash": None,
                "phone_last4": None,
                "phone_masked": None,
            }
        )
    if fields["phone_hash"]:
        duplicate = select_one(
            "SELECT member_code FROM members WHERE phone_hash=? LIMIT 1",
            (fields["phone_hash"],),
        )
        if duplicate:
            raise ValueError(
                f"手机号已存在学员档案（{duplicate['member_code']}），请先人工核对或执行档案合并"
            )
    now = datetime.now(UTC).isoformat()
    member_code = (member_code or "").strip() or (
        f"MEM-{datetime.now(UTC):%Y%m%d%H%M%S}-{secrets.token_hex(2).upper()}"
    )
    financial_data = {
        key: value.strip()
        for key, value in {
            "annual_sales": annual_sales or "",
            "profit_margin": profit_margin or "",
        }.items()
        if value.strip()
    }
    if financial_data:
        actor = user_context(actor_user_id)
        if not actor or "members:enterprise_view" not in actor["permissions"]:
            raise PermissionError("当前角色不能维护敏感财务资料")
    if enterprise_financial_ciphertext and financial_data:
        raise ValueError("受保护财务字段与明文财务字段不能同时提供")
    financial_ciphertext = enterprise_financial_ciphertext or (
        encrypt_text(json.dumps(financial_data, ensure_ascii=False))
        if financial_data
        else None
    )
    if renewal_month_overridden is None:
        renewal_month_overridden = bool(renewal_month)
    if not renewal_month_overridden:
        renewal_month = inferred_renewal_month(join_date)
    class_org_id: str | None = None
    if class_org_unit_id:
        class_org = select_one(
            "SELECT id, name, unit_type, parent_id, is_active FROM org_units WHERE id=?",
            (class_org_unit_id,),
        )
        if (
            not class_org
            or not class_org["is_active"]
            or class_org["unit_type"] not in {"CLASS", "SPECIAL_COHORT"}
        ):
            raise ValueError("班级组织不存在、已停用或类型不正确")
        if not is_valid_member_class_parent(
            class_name=class_org["name"],
            parent_id=class_org["parent_id"],
            member_center_id=org_unit_id,
        ):
            raise ValueError("学习班级须属于所选管理单元，或为已确认的塾直属班级")
        class_org_id = class_org["id"]
        class_name = class_org["name"]
    elif class_name and class_name.strip():
        class_matches = select_all(
            "SELECT id, name, unit_type, parent_id FROM org_units "
            "WHERE is_active=1 AND name=? AND unit_type IN ('CLASS', 'SPECIAL_COHORT')",
            (class_name.strip(),),
        )
        if len(class_matches) != 1:
            raise ValueError("班级文本无法唯一匹配正式组织，请改用班级组织ID")
        if not is_valid_member_class_parent(
            class_name=class_matches[0]["name"],
            parent_id=class_matches[0]["parent_id"],
            member_center_id=org_unit_id,
        ):
            raise ValueError("学习班级须属于所选管理单元，或为已确认的塾直属班级")
        class_org_id = class_matches[0]["id"]
        class_name = class_matches[0]["name"]
    group_org_id: str | None = None
    if group_org_unit_id:
        group_org = select_one(
            "SELECT id, name, unit_type, parent_id, is_active FROM org_units WHERE id=?",
            (group_org_unit_id,),
        )
        if (
            not group_org
            or not group_org["is_active"]
            or group_org["unit_type"] != "GROUP"
        ):
            raise ValueError("小组组织不存在、已停用或类型不正确")
        if not class_org_id:
            raise ValueError("小组必须同时选择所属班级")
        if group_org["parent_id"] != class_org_id:
            raise ValueError("小组不属于所选班级")
        group_org_id = group_org["id"]
        group_name = group_org["name"]
    elif group_name and group_name.strip():
        group_sql = (
            "SELECT id, name FROM org_units WHERE is_active=1 AND unit_type='GROUP' "
            "AND name=?"
        )
        group_params: tuple[Any, ...] = (group_name.strip(),)
        if not class_org_id:
            raise ValueError("小组必须同时选择所属班级")
        group_sql += " AND parent_id=?"
        group_params += (class_org_id,)
        group_matches = select_all(group_sql, group_params)
        if len(group_matches) != 1:
            raise ValueError("小组文本无法唯一匹配正式组织，请改用小组组织ID")
        group_org_id = group_matches[0]["id"]
        group_name = group_matches[0]["name"]
    connection_scope = nullcontext(connection) if connection is not None else transaction()
    with connection_scope as connection:
        cursor = execute(
            connection,
            "INSERT INTO members(member_code, name, org_unit_id, development_org_unit_id, status, "
            "phone_ciphertext, phone_hash, phone_last4, phone_masked, company_name, "
            "gender, district, company_address, class_name, class_committee_name, group_name, birthday, join_date, "
            "study_start_date, membership_years, membership_years_overridden, renewal_month, renewal_month_overridden, position, referrer, "
            "referrer_center, industry_category, industry, company_products, employee_count, company_size, notes, "
            "enterprise_financial_ciphertext, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                member_code, name, org_unit_id, development_org_unit_id, status,
                fields["phone_ciphertext"], fields["phone_hash"], fields["phone_last4"],
                fields["phone_masked"], company_name, gender, district, company_address,
                class_name, class_committee_name, group_name, birthday, join_date, study_start_date,
                membership_years, 1 if membership_years is not None else 0,
                renewal_month, 1 if renewal_month_overridden else 0, position, referrer, referrer_center,
                industry_category, industry, company_products, employee_count,
                company_size, notes,
                financial_ciphertext, now, now,
            ),
        )
        member_id = cursor.lastrowid
        if birthday_lunar is not None:
            execute(connection, "UPDATE members SET birthday_lunar=? WHERE id=?",
                    (normalize_lunar_birthday(birthday_lunar), member_id))
        profile_values = {"political_status": political_status, "social_role": social_role, "email": email, "invoice_type": invoice_type, "invoice_title": invoice_title, "invoice_tax_id": invoice_tax_id, "goal_years": goal_years, "revenue_growth_target": revenue_growth_target, "profit_growth_target": profit_growth_target}
        if any(profile_values.values()):
            execute(connection, "UPDATE members SET "+", ".join(key+"=?" for key in profile_values)+" WHERE id=?", (*profile_values.values(),member_id))
        relations: list[tuple[str, str, bool]] = [
            ("PRIMARY_REGION", org_unit_id, True)
        ]
        if development_org_unit_id:
            relations.append(
                ("DEVELOPMENT_RELATION", development_org_unit_id, True)
            )

        if class_org_id:
            class_org = execute(
                connection, "SELECT unit_type FROM org_units WHERE id=?", (class_org_id,)
            ).fetchone()
            relation_type = (
                "SPECIAL_COHORT"
                if class_org["unit_type"] == "SPECIAL_COHORT"
                else "STUDY_CLASS"
            )
            relations.append((relation_type, class_org_id, True))
        if group_org_id:
            relations.append(("STUDY_GROUP", group_org_id, True))

        for relation_type, relation_org_id, is_primary in relations:
            execute(
                connection,
                "INSERT INTO member_org_relations"
                "(member_id, org_unit_id, relation_type, is_primary, "
                "source_type, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    member_id,
                    relation_org_id,
                    relation_type,
                    1 if is_primary else 0,
                    source_type,
                    now,
                    now,
                ),
            )
        write_audit(
            connection,
            actor_user_id=actor_user_id,
            action=audit_action,
            resource_type="member",
            resource_id=str(member_id),
            org_unit_id=org_unit_id,
            after={
                "member_code": member_code,
                "name": name,
                "phone": fields["phone_masked"],
            },
        )
        maybe_create_historical_cycle(
            connection,
            member_id=int(member_id),
            actor_user_id=actor_user_id,
            member_status=status,
            renewal_month=renewal_month,
            org_unit_id=org_unit_id,
        )
        return member_id


def update_member(actor_user_id: int, member_id: int, updates: dict[str, Any]) -> int:
    """Update a member profile and its formal organization relations atomically."""
    current = fetch_one(
        "SELECT id, name, org_unit_id, development_org_unit_id, status, phone_masked, "
        "company_name, gender, district, company_address, class_committee_name, birthday, birthday_lunar, join_date, "
        "study_start_date, membership_years, membership_years_overridden, renewal_month, renewal_month_overridden, position, referrer, "
        "referrer_center, industry_category, industry, company_products, employee_count, company_size, "
        "notes, class_name, group_name, political_status, social_role, email, invoice_type, invoice_title, invoice_tax_id, goal_years, revenue_growth_target, profit_growth_target, enterprise_financial_ciphertext "
        "FROM members WHERE id=?",
        (member_id,),
    )
    if not current:
        raise ValueError("学员不存在")
    if not updates:
        raise ValueError("至少提供一项需要修改的字段")
    allowed_fields = {
        "name", "status", "phone", "company_name", "notes",
        "gender", "district", "company_address", "birthday", "birthday_lunar", "join_date",
        "study_start_date", "membership_years", "renewal_month", "renewal_month_overridden", "position",
        "referrer", "referrer_center", "industry_category", "industry",
        "company_products", "annual_sales", "employee_count", "company_size", "profit_margin",
        "org_unit_id", "development_org_unit_id", "class_org_unit_id",
        "group_org_unit_id",
        "current_volunteer_position_key",
        *PROFILE_APPLICATION_FIELDS,
    }
    unknown = set(updates) - allowed_fields
    if unknown:
        raise ValueError(f"不支持修改字段：{','.join(sorted(unknown))}")
    allowed = accessible_org_ids(actor_user_id)
    try:
        resolve_member_scope(member_id, current["org_unit_id"], allowed)
    except PermissionError as exc:
        raise PermissionError("学员不在组织授权范围内") from exc
    if INVOICE_PROFILE_FIELDS.intersection(updates) and "members:enterprise_view" not in (user_context(actor_user_id) or {}).get("permissions", []):
        raise PermissionError("当前角色不能维护开票资料")
    financial_update_requested = bool(
        {"annual_sales", "profit_margin"}.intersection(updates)
    )
    actor = user_context(actor_user_id)
    if financial_update_requested and (
        not actor or "members:enterprise_view" not in actor["permissions"]
    ):
        raise PermissionError("当前角色不能维护敏感财务资料")

    target_org = updates.get("org_unit_id", current["org_unit_id"])
    target_org_row = fetch_one(
        "SELECT unit_type, parent_id, is_active FROM org_units WHERE id=?", (target_org,)
    )
    if not target_org_row or not target_org_row["is_active"]:
        raise ValueError("所属管理单元不存在或已停用")
    if not is_valid_member_primary_org(
        org_unit_id=target_org,
        unit_type=target_org_row["unit_type"],
        parent_id=target_org_row.get("parent_id"),
    ):
        raise ValueError("学员主归属必须是正式区域分中心或无锡指导团")
    if allowed is not None and target_org not in allowed:
        raise PermissionError("不能将学员转入授权范围外的分中心")

    target_development = updates.get(
        "development_org_unit_id", current["development_org_unit_id"]
    )
    if target_development:
        development = fetch_one(
            "SELECT unit_type, is_active FROM org_units WHERE id=?",
            (target_development,),
        )
        if not development or not development["is_active"]:
            raise ValueError("发展组织不存在或已停用")
        if development["unit_type"] not in {"ROOT", "REGIONAL_CENTER"}:
            raise ValueError("发展组织必须是根节点或分中心")
        if allowed is not None and target_development not in allowed:
            raise PermissionError("不能将学员关联到授权范围外的发展组织")

    with transaction() as relation_connection:
        current_study_orgs = get_current_member_study_orgs(
            relation_connection, member_id
        )
    current_class_org = current_study_orgs["class"]
    current_group_org = current_study_orgs["group"]
    class_key_changed = "class_org_unit_id" in updates
    group_key_changed = "group_org_unit_id" in updates
    current_volunteer_update_requested = "current_volunteer_position_key" in updates
    target_class = (
        updates.get("class_org_unit_id")
        if class_key_changed
        else current_class_org["org_unit_id"] if current_class_org else None
    )
    target_group = (
        updates.get("group_org_unit_id")
        if group_key_changed
        else current_group_org["org_unit_id"] if current_group_org else None
    )
    if class_key_changed and not group_key_changed:
        target_group = None
    class_row = None
    if target_class:
        class_row = fetch_one(
            "SELECT id, name, unit_type, parent_id, is_active FROM org_units WHERE id=?",
            (target_class,),
        )
        if (
            not class_row
            or not class_row["is_active"]
            or class_row["unit_type"] not in {"CLASS", "SPECIAL_COHORT"}
        ):
            raise ValueError("班级组织不存在、已停用或类型不正确")
        if not is_valid_member_class_parent(
            class_name=class_row["name"],
            parent_id=class_row["parent_id"],
            member_center_id=target_org,
        ):
            raise ValueError("学习班级须属于所选管理单元，或为已确认的塾直属班级")
    group_row = None
    if target_group:
        group_row = fetch_one(
            "SELECT id, name, unit_type, parent_id, is_active FROM org_units WHERE id=?",
            (target_group,),
        )
        if (
            not group_row
            or not group_row["is_active"]
            or group_row["unit_type"] != "GROUP"
        ):
            raise ValueError("小组组织不存在、已停用或类型不正确")
        if not class_row:
            raise ValueError("小组必须同时选择所属班级")
        if group_row["parent_id"] != class_row["id"]:
            raise ValueError("小组不属于所选班级")

    phone_fields: dict[str, str | None] = {}
    if "phone" in updates:
        phone = updates["phone"]
        phone_fields = (
            protected_phone(phone)
            if phone and str(phone).strip()
            else {
                "phone_ciphertext": None,
                "phone_hash": None,
                "phone_last4": None,
                "phone_masked": None,
            }
        )
        if phone_fields["phone_hash"]:
            duplicate = fetch_one(
                "SELECT member_code FROM members WHERE phone_hash=? AND id<>? LIMIT 1",
                (phone_fields["phone_hash"], member_id),
            )
            if duplicate:
                raise ValueError(
                    f"手机号已存在其他学员档案（{duplicate['member_code']}），请先人工核对或执行档案合并"
                )

    financial_ciphertext: str | None = current["enterprise_financial_ciphertext"]
    if financial_update_requested:
        financial_data = (
            json.loads(decrypt_text(financial_ciphertext))
            if financial_ciphertext
            else {}
        )
        for key in ("annual_sales", "profit_margin"):
            if key not in updates:
                continue
            value = str(updates[key] or "").strip()
            if value:
                financial_data[key] = value
            else:
                financial_data.pop(key, None)
        financial_ciphertext = (
            encrypt_text(json.dumps(financial_data, ensure_ascii=False))
            if financial_data
            else None
        )

    membership_years_changed = "membership_years" in updates
    join_date_changed = "join_date" in updates
    if membership_years_changed:
        updates["membership_years_overridden"] = updates["membership_years"] is not None
    elif join_date_changed and not current["membership_years_overridden"]:
        updates["membership_years"] = None

    renewal_fields_touched = bool(
        {"join_date", "renewal_month", "renewal_month_overridden"}.intersection(updates)
    )
    renewal_month_overridden_value = bool(current["renewal_month_overridden"])
    if renewal_fields_touched:
        if "renewal_month_overridden" in updates:
            renewal_month_overridden_value = bool(updates["renewal_month_overridden"])
        elif "renewal_month" in updates:
            renewal_month_overridden_value = bool(current["renewal_month_overridden"])
        if not renewal_month_overridden_value:
            updates["renewal_month"] = inferred_renewal_month(
                updates.get("join_date", current["join_date"])
            )
        updates["renewal_month_overridden"] = (
            1 if renewal_month_overridden_value else 0
        )

    before = {
        key: current[key]
        for key in (
            "name", "org_unit_id", "development_org_unit_id", "status",
            "phone_masked", "company_name", "gender", "district", "company_address", "class_committee_name",
            "birthday", "birthday_lunar", "join_date", "study_start_date", "membership_years",
            "membership_years_overridden",
            "renewal_month", "renewal_month_overridden", "position", "referrer", "referrer_center",
            "industry_category", "industry", "company_products", "employee_count", "company_size",
            "notes", "class_name", "group_name",
        )
    }
    before.update({key: current.get(key) for key in PROFILE_APPLICATION_FIELDS if key not in INVOICE_PROFILE_FIELDS})
    now = datetime.now(UTC).isoformat()
    column_values: dict[str, Any] = {}
    for key in (
        "name", "status", "company_name", "gender", "district",
        "company_address", "class_committee_name", "birthday", "birthday_lunar", "join_date", "study_start_date",
        "membership_years", "membership_years_overridden", "renewal_month", "renewal_month_overridden", "position", "referrer",
        "referrer_center", "industry_category", "industry", "company_products",
        "employee_count", "company_size", "notes",
        *PROFILE_APPLICATION_FIELDS,
    ):
        if key in updates:
            value = updates[key]
            column_values[key] = None if value == "" else value
    if "birthday_lunar" in updates:
        column_values["birthday_lunar"] = normalize_lunar_birthday(updates["birthday_lunar"])
    if "annual_sales" in updates and legacy_annual_sales(current["company_size"]):
        # Once an authorized editor confirms the separated sales value, remove
        # the legacy mixed plaintext instead of keeping two conflicting sources.
        column_values["company_size"] = None
    if "org_unit_id" in updates:
        column_values["org_unit_id"] = target_org
    if "development_org_unit_id" in updates:
        column_values["development_org_unit_id"] = target_development
    if class_key_changed:
        column_values["class_name"] = class_row["name"] if class_row else None
        column_values["group_name"] = group_row["name"] if group_row else None
    elif group_key_changed:
        column_values["group_name"] = group_row["name"] if group_row else None
    column_values.update(phone_fields)
    if financial_update_requested:
        column_values["enterprise_financial_ciphertext"] = financial_ciphertext
    column_values["updated_at"] = now
    relation_scope_changed = bool(
        {"org_unit_id", "class_org_unit_id", "group_org_unit_id"}.intersection(updates)
    )
    current_volunteer_service: dict[str, Any] | None = None
    with transaction() as connection:
        assignments = ", ".join(f"{key}=?" for key in column_values)
        execute(
            connection,
            f"UPDATE members SET {assignments} WHERE id=?",
            (*column_values.values(), member_id),
        )

        desired_relations = {
            "PRIMARY_REGION": target_org,
            "DEVELOPMENT_RELATION": target_development,
        }
        if class_key_changed:
            desired_relations["STUDY_CLASS"] = (
                target_class if class_row and class_row["unit_type"] == "CLASS" else None
            )
            desired_relations["SPECIAL_COHORT"] = (
                target_class if class_row and class_row["unit_type"] == "SPECIAL_COHORT" else None
            )
            desired_relations["STUDY_GROUP"] = target_group
        elif group_key_changed:
            desired_relations["STUDY_GROUP"] = target_group
        for relation_type, desired_org in desired_relations.items():
            if relation_type in {'STUDY_CLASS', 'SPECIAL_COHORT', 'STUDY_GROUP'}:
                from app.services.study_membership import set_formal_relation
                set_formal_relation(connection, member_id=member_id, relation_type=relation_type,
                                    org_id=desired_org, now=now)
                continue
            existing = execute(
                connection,
                "SELECT id FROM member_org_relations WHERE member_id=? AND relation_type=? LIMIT 1",
                (member_id, relation_type),
            ).fetchone()
            if desired_org:
                if existing:
                    execute(
                        connection,
                        "UPDATE member_org_relations SET org_unit_id=?, is_primary=1, "
                        "valid_from=NULL, valid_until=NULL, source_type='MEMBER_UPDATE', updated_at=? WHERE id=?",
                        (desired_org, now, existing["id"]),
                    )
                else:
                    execute(
                        connection,
                        "INSERT INTO member_org_relations(member_id, org_unit_id, relation_type, "
                        "is_primary, source_type, created_at, updated_at) VALUES (?, ?, ?, 1, 'MEMBER_UPDATE', ?, ?)",
                        (member_id, desired_org, relation_type, now, now),
                    )
            elif existing:
                execute(
                    connection,
                    "UPDATE member_org_relations SET is_primary=0, valid_until=?, "
                    "source_type='MEMBER_UPDATE', updated_at=? WHERE id=?",
                    (now, now, existing["id"]),
                )
        settings = get_settings()
        if current_volunteer_update_requested:
            requested_position_key = updates.get("current_volunteer_position_key")
            if not settings.identity_authorization_enabled:
                if requested_position_key:
                    raise PermissionError("身份与任职功能尚未启用")
            else:
                current_volunteer_service = read_member_current_volunteer_position(
                    member_id, connection=connection
                )
                current_position_key = current_volunteer_service.get("position_key")
                requested_key = (requested_position_key or "").strip() or None
                if (
                    requested_key != current_position_key
                    or current_volunteer_service.get("needs_manual_review")
                    or relation_scope_changed
                    or current_volunteer_service.get("source_reference")
                    != MEMBER_ADMIN_CURRENT_SERVICE_SOURCE
                ):
                    current_volunteer_service = set_member_current_volunteer_position(
                        actor_user_id,
                        member_id,
                        requested_position_key,
                        connection=connection,
                    )
        elif relation_scope_changed:
            current_volunteer_service = sync_member_current_volunteer_scope(
                connection, actor_user_id, member_id
            )
        protected_columns = {
            *INVOICE_PROFILE_FIELDS,
            "phone_ciphertext", "phone_hash", "phone_last4",
            "enterprise_financial_ciphertext",
        }
        after = {
            **before,
            **{
                key: value
                for key, value in column_values.items()
                if key not in protected_columns | {"updated_at"}
            },
            "phone_masked": phone_fields.get("phone_masked", current["phone_masked"]),
            "financial_fields_changed": financial_update_requested,
            "class_org_unit_id": target_class,
            "group_org_unit_id": target_group,
        }
        if current_volunteer_service is not None:
            after["current_volunteer_position"] = current_volunteer_service
        execute(
            connection,
            "INSERT INTO member_change_history(member_id, change_type, before_json, after_json, changed_by, changed_at) "
            "VALUES (?, 'PROFILE_UPDATE', ?, ?, ?, ?)",
            (member_id, json.dumps(before, ensure_ascii=False, default=str),
             json.dumps(after, ensure_ascii=False, default=str), actor_user_id, now),
        )
        write_audit(
            connection,
            actor_user_id=actor_user_id,
            action="members.update",
            resource_type="member",
            resource_id=str(member_id),
            org_unit_id=target_org,
            before={
                "org_unit_id": before["org_unit_id"],
                "status": before["status"],
                "phone_masked": before["phone_masked"],
            },
            after={
                "org_unit_id": target_org,
                "status": after["status"],
                "phone_masked": after["phone_masked"],
                "changed_fields": sorted(updates),
                "financial_fields_changed": financial_update_requested,
                "current_volunteer_position": current_volunteer_service,
            },
        )
        if renewal_fields_touched:
            maybe_create_historical_cycle(
                connection,
                member_id=member_id,
                actor_user_id=actor_user_id,
                member_status=updates.get("status", current["status"]),
                renewal_month=updates.get("renewal_month", current["renewal_month"]),
                org_unit_id=target_org,
            )
    return member_id


def merge_members(
    actor_user_id: int,
    survivor_member_id: int,
    duplicate_member_id: int,
    reason: str,
) -> int:
    reason = reason.strip()
    if survivor_member_id == duplicate_member_id:
        raise ValueError("主档与重复档案不能是同一条记录")
    if len(reason) < 6:
        raise ValueError("档案合并必须填写至少6个字符的人工确认理由")
    members = fetch_all(
        "SELECT id, member_code, name, org_unit_id, status, phone_masked, company_name, "
        "notes FROM members WHERE id IN (?, ?)",
        (survivor_member_id, duplicate_member_id),
    )
    by_id = {row["id"]: row for row in members}
    survivor = by_id.get(survivor_member_id)
    duplicate = by_id.get(duplicate_member_id)
    if not survivor or not duplicate:
        raise ValueError("主档或重复档案不存在")
    allowed = accessible_org_ids(actor_user_id)
    for member in (survivor, duplicate):
        try:
            resolve_member_scope(member["id"], member["org_unit_id"], allowed)
        except PermissionError as exc:
            raise PermissionError("两个档案都必须在当前组织授权范围内") from exc

    if fetch_one(
        "SELECT 1 FROM member_identities WHERE member_id=?",
        (survivor_member_id,),
    ) and fetch_one(
        "SELECT 1 FROM member_identities WHERE member_id=?",
        (duplicate_member_id,),
    ):
        raise ValueError("两个档案都已绑定身份，不能自动合并，请先处理身份绑定")
    if fetch_one(
        "SELECT 1 FROM renewal_cycles d JOIN renewal_cycles s "
        "ON s.renewal_year=d.renewal_year WHERE d.member_id=? AND s.member_id=? LIMIT 1",
        (duplicate_member_id, survivor_member_id),
    ):
        raise ValueError("两个档案存在相同年度续费周期，不能自动合并")
    if fetch_one(
        "SELECT 1 FROM member_membership_periods d JOIN member_membership_periods s "
        "ON s.membership_year=d.membership_year WHERE d.member_id=? AND s.member_id=? LIMIT 1",
        (duplicate_member_id, survivor_member_id),
    ):
        raise ValueError("两个档案存在相同年度会籍记录，不能自动合并")

    now = datetime.now(UTC).isoformat()
    before = {
        "survivor": {
            key: survivor[key]
            for key in ("id", "member_code", "name", "org_unit_id", "status", "phone_masked")
        },
        "duplicate": {
            key: duplicate[key]
            for key in ("id", "member_code", "name", "org_unit_id", "status", "phone_masked")
        },
    }
    with transaction() as connection:
        duplicate_relations = execute(
            connection,
            "SELECT id, org_unit_id, relation_type FROM member_org_relations WHERE member_id=?",
            (duplicate_member_id,),
        ).fetchall()
        for relation in duplicate_relations:
            existing = execute(
                connection,
                "SELECT id FROM member_org_relations WHERE member_id=? AND org_unit_id=? "
                "AND relation_type=? LIMIT 1",
                (survivor_member_id, relation["org_unit_id"], relation["relation_type"]),
            ).fetchone()
            if existing:
                execute(connection, "DELETE FROM member_org_relations WHERE id=?", (relation["id"],))
            else:
                execute(
                    connection,
                    "UPDATE member_org_relations SET member_id=?, source_type='MEMBER_MERGE', updated_at=? WHERE id=?",
                    (survivor_member_id, now, relation["id"]),
                )

        for table in (
            "attendance_records", "attendance_score_records", "followup_tasks",
            "followup_records", "enterprise_visit_records", "renewal_import_staging",
            "renewal_cycles", "contact_access_logs", "member_change_history",
        ):
            execute(
                connection,
                f"UPDATE {table} SET member_id=? WHERE member_id=?",
                (survivor_member_id, duplicate_member_id),
            )
        execute(
            connection,
            "UPDATE member_identities SET member_id=? WHERE member_id=?",
            (survivor_member_id, duplicate_member_id),
        )
        execute(
            connection,
            "UPDATE member_membership_periods SET member_id=? WHERE member_id=?",
            (survivor_member_id, duplicate_member_id),
        )
        merged_note = f"档案已合并至 {survivor['member_code']}：{reason}"
        execute(
            connection,
            "UPDATE members SET status='INACTIVE', notes=?, updated_at=? WHERE id=?",
            (merged_note, now, duplicate_member_id),
        )
        after = {
            "survivor_member_id": survivor_member_id,
            "duplicate_member_id": duplicate_member_id,
            "migrated_relations": len(duplicate_relations),
            "status": "INACTIVE",
        }
        execute(
            connection,
            "INSERT INTO member_merge_history(survivor_member_id, duplicate_member_id, reason, "
            "before_json, after_json, merged_by, merged_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                survivor_member_id, duplicate_member_id, reason,
                json.dumps(before, ensure_ascii=False, default=str),
                json.dumps(after, ensure_ascii=False, default=str), actor_user_id, now,
            ),
        )
        write_audit(
            connection,
            actor_user_id=actor_user_id,
            action="members.merge",
            resource_type="member",
            resource_id=str(survivor_member_id),
            org_unit_id=survivor["org_unit_id"],
            purpose=reason,
            before=before,
            after=after,
        )
    return survivor_member_id


def list_members(
    user_id: int,
    org_unit_id: str | None = None,
    *,
    include_company_name: bool = False,
) -> list[dict[str, Any]]:
    """Return the minimum member summary needed for list views.

    Company name is retained only for the explicitly authorized normal export
    path; it is never part of the ordinary list response.
    """
    params: list[Any] = []
    company_column = ", m.company_name" if include_company_name else ""
    sql = (
        "SELECT m.id, m.member_code, m.name, m.org_unit_id, o.name AS org_name, "
        "m.status, m.phone_masked, m.phone_last4, "
        f"{CURRENT_STUDY_CLASS_NAME_SQL} AS class_name, "
        f"{CURRENT_STUDY_GROUP_NAME_SQL} AS group_name"
        f"{company_column} "
        "FROM members m JOIN org_units o ON o.id=m.org_unit_id"
    )
    if org_unit_id:
        sql += " WHERE m.org_unit_id=?"
        params.append(org_unit_id)
    sql += " ORDER BY o.name, m.name"
    rows = fetch_all(sql, tuple(params))
    allowed = accessible_org_ids(user_id)
    if allowed is not None:
        if not allowed:
            return []
        placeholders = ",".join("?" for _ in allowed)
        now = datetime.now(UTC).isoformat()
        related_ids = {
            row["member_id"]
            for row in fetch_all(
                "SELECT DISTINCT member_id FROM member_org_relations "
                f"WHERE org_unit_id IN ({placeholders}) "
                "AND (valid_from IS NULL OR valid_from<=?) "
                "AND (valid_until IS NULL OR valid_until>=?)",
                (*sorted(allowed), now, now),
            )
        }
        rows = [
            row
            for row in rows
            if row["org_unit_id"] in allowed or row["id"] in related_ids
        ]
    return rows


MEMBER_MANAGEMENT_UNIT_TYPES = frozenset({"REGIONAL_CENTER", "OPERATING_UNIT"})
MEMBER_CLASS_UNIT_TYPES = frozenset({"CLASS", "SPECIAL_COHORT"})
JIANGNAN_ROOT_ORG_UNIT_ID = "org-jiangnan"


def _member_org_rows() -> list[dict[str, Any]]:
    """Load the active organization master once for catalog/query planning."""
    return fetch_all(
        "SELECT id, unit_code, name, unit_type, parent_id, is_active, created_at "
        "FROM org_units WHERE is_active=1 ORDER BY name, id"
    )


def _org_descendants(
    rows_by_id: dict[str, dict[str, Any]], children: dict[str | None, list[str]], root_id: str
) -> set[str]:
    result: set[str] = set()
    pending = [root_id]
    while pending:
        current = pending.pop()
        if current in result or current not in rows_by_id:
            continue
        result.add(current)
        pending.extend(children.get(current, []))
    return result


def _member_org_catalog_rows(
    user_id: int,
) -> tuple[list[dict[str, Any]], set[str] | None, dict[str, dict[str, Any]], dict[str, list[str]]]:
    rows = _member_org_rows()
    rows_by_id = {str(row["id"]): row for row in rows}
    children: dict[str | None, list[str]] = {}
    for row in rows:
        children.setdefault(row.get("parent_id"), []).append(str(row["id"]))
    allowed = accessible_org_ids(user_id)
    visible_rows = [
        row for row in rows if allowed is None or str(row["id"]) in allowed
    ]
    return visible_rows, allowed, rows_by_id, children


def list_member_org_catalog(user_id: int) -> dict[str, Any]:
    """Return learner-management filter options from the org master.

    The catalog intentionally does not inspect ``members``.  Empty Wuxi or
    Changzhou units therefore remain selectable, while IAM scope still limits
    every option to the caller's accessible tree.
    """
    rows, allowed, rows_by_id, children = _member_org_catalog_rows(user_id)
    visible_ids = {str(row["id"]) for row in rows}
    jiangnan = rows_by_id.get(JIANGNAN_ROOT_ORG_UNIT_ID)
    shuku_ids = [
        str(row["id"])
        for row in rows
        if str(row.get("parent_id") or "") == JIANGNAN_ROOT_ORG_UNIT_ID
        and str(row.get("unit_type") or "").upper() == "ROOT"
    ]
    # ``SZ_ROOT`` predates the Jiangnan root migration and can still be an
    # orphan on a freshly bootstrapped database.  Its stable unit code is a
    # formal identity, so expose it as the Suzhou shuku without guessing from
    # a translated name; no data is mutated by this compatibility path.
    shuku_ids.extend(
        str(row["id"])
        for row in rows
        if str(row.get("unit_code") or "").upper() in {"SZ_ROOT", "CZ_ROOT", "WX_ROOT"}
        and str(row["id"]) not in shuku_ids
        and str(row.get("unit_type") or "").upper() == "ROOT"
    )
    if jiangnan and JIANGNAN_ROOT_ORG_UNIT_ID in visible_ids and not shuku_ids:
        shuku_ids = [JIANGNAN_ROOT_ORG_UNIT_ID]

    def nearest_shuku_id(org_id: str) -> str | None:
        current = rows_by_id.get(org_id)
        seen: set[str] = set()
        while current and str(current["id"]) not in seen:
            current_id = str(current["id"])
            seen.add(current_id)
            parent_id = current.get("parent_id")
            if current_id in shuku_ids:
                return current_id
            if parent_id == JIANGNAN_ROOT_ORG_UNIT_ID and current_id in shuku_ids:
                return current_id
            current = rows_by_id.get(str(parent_id)) if parent_id else None
        return None

    def payload(row: dict[str, Any]) -> dict[str, Any]:
        item = {
            "id": row["id"],
            "unit_code": row.get("unit_code"),
            "name": row["name"],
            "unit_type": row["unit_type"],
            "parent_id": row.get("parent_id"),
            "is_active": row.get("is_active", 1),
            "shuku_org_unit_id": nearest_shuku_id(str(row["id"])),
        }
        parent = rows_by_id.get(str(row.get("parent_id"))) if row.get("parent_id") else None
        item["parent_name"] = parent.get("name") if parent else None
        return item

    shukus = [payload(rows_by_id[org_id]) for org_id in shuku_ids if org_id in visible_ids]
    management_units = [
        payload(row)
        for row in rows
        if str(row.get("unit_type") or "").upper() in MEMBER_MANAGEMENT_UNIT_TYPES
        and nearest_shuku_id(str(row["id"])) is not None
    ]
    classes = [
        payload(row)
        for row in rows
        if str(row.get("unit_type") or "").upper() in MEMBER_CLASS_UNIT_TYPES
        and nearest_shuku_id(str(row["id"])) is not None
    ]
    groups = [
        payload(row)
        for row in rows
        if str(row.get("unit_type") or "").upper() == "GROUP"
        and nearest_shuku_id(str(row["id"])) is not None
    ]
    for collection in (shukus, management_units, classes, groups):
        collection.sort(key=lambda item: (str(item.get("name") or ""), str(item["id"])))
    return {
        "shukus": shukus,
        "management_units": management_units,
        "classes": classes,
        "groups": groups,
        "units": [payload(row) for row in rows],
    }


def _member_query_scope(
    user_id: int,
    *,
    shuku_org_unit_id: str | None,
    management_org_unit_id: str | None,
    class_org_unit_id: str | None,
    group_org_unit_id: str | None,
) -> tuple[list[dict[str, Any]], set[str] | None, dict[str, dict[str, Any]], dict[str, list[str]], set[str]]:
    rows, allowed, rows_by_id, children = _member_org_catalog_rows(user_id)
    visible_ids = {str(row["id"]) for row in rows}
    for name, org_id in (
        ("塾", shuku_org_unit_id),
        ("管理单元", management_org_unit_id),
        ("班级", class_org_unit_id),
        ("小组", group_org_unit_id),
    ):
        if org_id and org_id not in visible_ids:
            raise PermissionError(f"{name}不在当前用户授权范围内")
    if shuku_org_unit_id:
        shuku = rows_by_id.get(shuku_org_unit_id)
        if not shuku or shuku.get("unit_type") != "ROOT":
            raise ValueError("所选塾组织无效")
    if management_org_unit_id:
        management = rows_by_id.get(management_org_unit_id)
        if not management or management.get("unit_type") not in MEMBER_MANAGEMENT_UNIT_TYPES:
            raise ValueError("所选分中心/指导团无效")
    if class_org_unit_id:
        class_row = rows_by_id.get(class_org_unit_id)
        if not class_row or class_row.get("unit_type") not in MEMBER_CLASS_UNIT_TYPES:
            raise ValueError("所选班级无效")
    if group_org_unit_id:
        group = rows_by_id.get(group_org_unit_id)
        if not group or group.get("unit_type") != "GROUP":
            raise ValueError("所选小组无效")
        if class_org_unit_id and str(group.get("parent_id")) != class_org_unit_id:
            raise ValueError("所选小组不属于当前班级")

    def is_in_tree(unit_id: str, ancestor_id: str) -> bool:
        return unit_id in _org_descendants(rows_by_id, children, ancestor_id)

    if shuku_org_unit_id and management_org_unit_id and not is_in_tree(
        management_org_unit_id, shuku_org_unit_id
    ):
        raise ValueError("所选分中心/指导团不属于当前塾")
    if shuku_org_unit_id and class_org_unit_id and not is_in_tree(
        class_org_unit_id, shuku_org_unit_id
    ):
        raise ValueError("所选班级不属于当前塾")
    if management_org_unit_id and class_org_unit_id and not is_in_tree(
        class_org_unit_id, management_org_unit_id
    ):
        raise ValueError("所选班级不属于当前分中心/指导团")
    if shuku_org_unit_id and group_org_unit_id and not is_in_tree(
        group_org_unit_id, shuku_org_unit_id
    ):
        raise ValueError("所选小组不属于当前塾")
    if management_org_unit_id and group_org_unit_id and not is_in_tree(
        group_org_unit_id, management_org_unit_id
    ):
        raise ValueError("所选小组不属于当前分中心/指导团")

    scope_ids = set(visible_ids)
    if shuku_org_unit_id:
        scope_ids &= _org_descendants(rows_by_id, children, shuku_org_unit_id)
    if management_org_unit_id:
        scope_ids &= _org_descendants(rows_by_id, children, management_org_unit_id)
    return rows, allowed, rows_by_id, children, scope_ids


def member_org_labels(page_rows, rows_by_id=None):
    """Use the same organization hierarchy for already scoped member rows."""
    if rows_by_id is None:
        rows_by_id = {str(row["id"]): row for row in _member_org_rows()}
    shuku_ids = {
        str(row["id"])
        for row in rows_by_id.values()
        if str(row.get("unit_type") or "").upper() == "ROOT"
        and (
            row.get("parent_id") == JIANGNAN_ROOT_ORG_UNIT_ID
            or str(row.get("unit_code") or "").upper()
            in {"SZ_ROOT", "CZ_ROOT", "WX_ROOT"}
        )
    }

    def nearest_shuku_id(org_id: str) -> str | None:
        current = rows_by_id.get(org_id)
        seen: set[str] = set()
        while current and str(current["id"]) not in seen:
            current_id = str(current["id"])
            seen.add(current_id)
            if current_id in shuku_ids:
                return current_id
            current = rows_by_id.get(str(current.get("parent_id"))) if current.get("parent_id") else None
        return None

    def management_for(row: dict[str, Any]) -> dict[str, Any] | None:
        primary = rows_by_id.get(str(row["org_unit_id"]))
        if primary and primary.get("unit_type") in MEMBER_MANAGEMENT_UNIT_TYPES:
            return primary
        class_row = rows_by_id.get(str(row.get("class_org_unit_id"))) if row.get("class_org_unit_id") else None
        if class_row and class_row.get("parent_id") in rows_by_id:
            parent = rows_by_id[str(class_row["parent_id"])]
            if parent.get("unit_type") in MEMBER_MANAGEMENT_UNIT_TYPES:
                return parent
        return None

    items: list[dict[str, Any]] = []
    for row in page_rows:
        item = dict(row)
        shuku_id = nearest_shuku_id(str(row["org_unit_id"]))
        shuku = rows_by_id.get(shuku_id) if shuku_id else None
        management = management_for(row)
        item["shuku_org_unit_id"] = shuku_id
        item["shuku_name"] = shuku.get("name") if shuku else None
        item["management_org_unit_id"] = management.get("id") if management else None
        item["management_org_name"] = management.get("name") if management else None
        items.append(item)
    return items


def list_members_page(
    user_id: int,
    *,
    shuku_org_unit_id: str | None = None,
    management_org_unit_id: str | None = None,
    class_org_unit_id: str | None = None,
    group_org_unit_id: str | None = None,
    status: str = "ACTIVE",
    keyword: str | None = None,
    page: int = 1,
    page_size: int = 20,
    permission_scopes: tuple[str, ...] = (),
    export_scope: set[str] | None = None,
) -> dict[str, Any]:
    """Server-side, IAM-scoped learner query with independent status filter."""
    if not 1 <= int(page):
        raise ValueError("页码必须大于等于1")
    if not 1 <= int(page_size) <= 100:
        raise ValueError("每页条数必须在1至100之间")
    normalized_status = str(status or "ACTIVE").strip().upper()
    if normalized_status not in {"ACTIVE", "SUSPENDED", "INACTIVE", "ALL"}:
        raise ValueError("状态筛选值无效")
    normalized_keyword = str(keyword or "").strip()
    if len(normalized_keyword) > 100:
        raise ValueError("搜索关键词不能超过100个字符")
    _, allowed, rows_by_id, children, scope_ids = _member_query_scope(
        user_id,
        shuku_org_unit_id=shuku_org_unit_id,
        management_org_unit_id=management_org_unit_id,
        class_org_unit_id=class_org_unit_id,
        group_org_unit_id=group_org_unit_id,
    )
    if export_scope is not None:
        scope_ids &= export_scope
    for permission in permission_scopes:
        permission_ids = accessible_org_ids(user_id, permission)
        if permission_ids is not None:
            scope_ids &= permission_ids
    if not scope_ids:
        return {
            "items": [],
            "pagination": {"page": int(page), "page_size": int(page_size), "total": 0, "total_pages": 0},
            "summary": {"active_count": 0},
            "scope": {
                "shuku_org_unit_id": shuku_org_unit_id,
                "management_org_unit_id": management_org_unit_id,
                "class_org_unit_id": class_org_unit_id,
                "group_org_unit_id": group_org_unit_id,
                "status": normalized_status,
                "keyword": normalized_keyword or None,
            },
        }

    now = datetime.now(UTC).isoformat()
    allowed_ids = set(scope_ids)
    if allowed is not None:
        allowed_ids &= allowed
    if not allowed_ids:
        return {
            "items": [],
            "pagination": {"page": int(page), "page_size": int(page_size), "total": 0, "total_pages": 0},
            "summary": {"active_count": 0},
            "scope": {
                "shuku_org_unit_id": shuku_org_unit_id,
                "management_org_unit_id": management_org_unit_id,
                "class_org_unit_id": class_org_unit_id,
                "group_org_unit_id": group_org_unit_id,
                "status": normalized_status,
                "keyword": normalized_keyword or None,
            },
        }
    scope_placeholders = ",".join("?" for _ in allowed_ids)

    def relation_exists(ids: set[str], relation_types: tuple[str, ...] | None = None) -> tuple[str, list[Any]]:
        if not ids:
            return "0", []
        placeholders = ",".join("?" for _ in ids)
        conditions = [f"mor.org_unit_id IN ({placeholders})", effective_relation_sql('mor')]
        values: list[Any] = [*sorted(ids)]
        if relation_types:
            type_placeholders = ",".join("?" for _ in relation_types)
            conditions.append(f"mor.relation_type IN ({type_placeholders})")
            values.extend(relation_types)
        conditions.append(f"(mor.relation_type NOT IN ('STUDY_GROUP','STUDY_CLASS','SPECIAL_COHORT') OR mor.org_unit_id=CASE WHEN mor.relation_type='STUDY_GROUP' THEN {CURRENT_STUDY_GROUP_ID_SQL} ELSE {CURRENT_STUDY_CLASS_ID_SQL} END)")
        return (
            "EXISTS (SELECT 1 FROM member_org_relations mor WHERE mor.member_id=m.id AND "
            + " AND ".join(conditions)
            + ")",
            values,
        )

    base_conditions: list[str] = []
    base_params: list[Any] = []
    primary_scope = f"m.org_unit_id IN ({scope_placeholders})"
    base_params.extend(sorted(allowed_ids))
    relation_scope, relation_params = relation_exists(allowed_ids)
    base_conditions.append(f"({primary_scope} OR {relation_scope})")
    base_params.extend(relation_params)
    if class_org_unit_id:
        base_conditions.append(f"{CURRENT_STUDY_CLASS_ID_SQL}=?")
        base_params.append(class_org_unit_id)
    if group_org_unit_id:
        base_conditions.append(f"{CURRENT_STUDY_GROUP_ID_SQL}=?")
        base_params.append(group_org_unit_id)
    conditions = list(base_conditions)
    params = list(base_params)
    if normalized_status != "ALL":
        conditions.append("m.status=?")
        params.append(normalized_status)
    keyword_condition: str | None = None
    keyword_params: list[str] = []
    if normalized_keyword:
        keyword_condition = "(m.name LIKE ? OR m.member_code LIKE ? OR m.phone_last4 LIKE ?)"
        pattern = f"%{normalized_keyword}%"
        keyword_params = [pattern, pattern, pattern]
        conditions.append(keyword_condition)
        params.extend(keyword_params)
    where = " AND ".join(conditions)
    total_row = fetch_one("SELECT COUNT(*) AS total FROM members m WHERE " + where, tuple(params))
    total = int((total_row or {}).get("total") or 0)
    # Build the active summary from the same scope/class/group/keyword
    # predicates, independent of the selected status filter.
    active_conditions = list(base_conditions)
    active_query_params = list(base_params)
    if keyword_condition:
        active_conditions.append(keyword_condition)
        active_query_params.extend(keyword_params)
    active_conditions.append("m.status='ACTIVE'")
    active_where = " AND ".join(active_conditions)
    active_total_row = fetch_one(
        "SELECT COUNT(*) AS total FROM members m WHERE "
        + active_where,
        tuple(active_query_params),
    )
    active_count = int((active_total_row or {}).get("total") or 0)
    offset = (int(page) - 1) * int(page_size)
    # Compare UTC application times with local admission dates at Beijing midnight.
    join_midnight_utc = (
        "strftime('%Y-%m-%dT%H:%M:%S', m.join_date, '-8 hours')"
        if get_settings().database_url.startswith("sqlite")
        else "DATE_SUB(CAST(m.join_date AS DATETIME), INTERVAL 8 HOUR)"
    )
    select_sql = (
        "SELECT m.id, m.member_code, m.name, m.org_unit_id, o.name AS org_name, "
        "m.status, m.phone_masked, m.phone_last4, "
        f"{CURRENT_STUDY_CLASS_NAME_SQL} AS class_name, "
        f"{CURRENT_STUDY_GROUP_NAME_SQL} AS group_name, "
        f"{CURRENT_STUDY_CLASS_ID_SQL} AS class_org_unit_id, "
        f"{CURRENT_STUDY_GROUP_ID_SQL} AS group_org_unit_id "
        "FROM members m JOIN org_units o ON o.id=m.org_unit_id "
        "LEFT JOIN (SELECT converted_member_id, MAX(created_at) AS applied_at "
        "FROM member_enrollment_applications WHERE application_status='ENROLLED' "
        "AND converted_member_id IS NOT NULL GROUP BY converted_member_id) enrolled "
        "ON enrolled.converted_member_id=m.id WHERE "
        + where
        + f" ORDER BY COALESCE(enrolled.applied_at, {join_midnight_utc}) DESC, m.id DESC LIMIT ? OFFSET ?"
    )
    page_rows = fetch_all(select_sql, (*params, int(page_size), offset))

    items = member_org_labels(page_rows, rows_by_id)
    total_pages = (total + int(page_size) - 1) // int(page_size) if total else 0
    return {
        "items": items,
        "pagination": {
            "page": int(page),
            "page_size": int(page_size),
            "total": total,
            "total_pages": total_pages,
        },
        "summary": {"active_count": active_count},
        "scope": {
            "shuku_org_unit_id": shuku_org_unit_id,
            "management_org_unit_id": management_org_unit_id,
            "class_org_unit_id": class_org_unit_id,
            "group_org_unit_id": group_org_unit_id,
            "status": normalized_status,
            "keyword": normalized_keyword or None,
        },
    }


def get_member_access_context(member_id: int, actor_user_id: int) -> dict[str, Any]:
    """Return the privacy-safe member scope resolved by the domain rules."""
    member = fetch_one(
        "SELECT m.id, m.name, m.org_unit_id, o.name AS org_name "
        "FROM members m JOIN org_units o ON o.id=m.org_unit_id WHERE m.id=?",
        (member_id,),
    )
    if not member:
        raise ValueError("学长不存在")
    scoped_org_id = resolve_member_scope(
        member_id, member["org_unit_id"], accessible_org_ids(actor_user_id)
    )
    scoped_org = fetch_one("SELECT name FROM org_units WHERE id=?", (scoped_org_id,))
    return {
        **member,
        "org_unit_id": scoped_org_id,
        "org_name": scoped_org["name"] if scoped_org else member["org_name"],
    }


def search_members(
    user_id: int,
    *,
    name: str | None = None,
    phone: str | None = None,
    phone_last4: str | None = None,
    limit: int = 20,
    with_org_labels: bool = False,
) -> list[dict[str, Any]]:
    """Search members with the same scope and relation rules as member views."""
    name = (name or "").strip()
    if len(name) > 100:
        raise ValueError("姓名不能超过100个字符")
    if not 1 <= limit <= 50:
        raise ValueError("匹配条数必须在1至50之间")
    phone_digest = None
    if phone is not None and phone.strip():
        phone_digest = phone_hash(normalize_phone(phone))
    normalized_last4 = (phone_last4 or "").strip()
    if normalized_last4 and (len(normalized_last4) != 4 or not normalized_last4.isdecimal()):
        raise ValueError("手机号后4位必须为4个数字")
    if not any((name, phone_digest, normalized_last4)):
        raise ValueError("请输入姓名、完整手机号或手机号后4位")
    conditions: list[str] = []
    params: list[Any] = []
    if name:
        conditions.append("m.name LIKE ?")
        params.append(f"%{name}%")
    if phone_digest:
        conditions.append("m.phone_hash=?")
        params.append(phone_digest)
    if normalized_last4:
        conditions.append("m.phone_last4=?")
        params.append(normalized_last4)
    rows = fetch_all(
        "SELECT m.id, m.name, m.org_unit_id, o.name AS org_name, m.status, "
        "m.phone_masked, m.join_date, "
        f"{CURRENT_STUDY_CLASS_ID_SQL} AS class_org_unit_id, "
        f"{CURRENT_STUDY_CLASS_NAME_SQL} AS class_name, "
        f"{CURRENT_STUDY_GROUP_NAME_SQL} AS group_name "
        "FROM members m JOIN org_units o ON o.id=m.org_unit_id WHERE "
        + " AND ".join(conditions)
        + " ORDER BY CASE WHEN m.name=? THEN 0 ELSE 1 END, m.name, m.id LIMIT ?",
        (*params, name, limit),
    )
    allowed = accessible_org_ids(user_id)
    result: list[dict[str, Any]] = []
    for row in rows:
        try:
            scoped_org_id = resolve_member_scope(int(row["id"]), row["org_unit_id"], allowed)
        except PermissionError:
            continue
        scoped_org = fetch_one("SELECT name FROM org_units WHERE id=?", (scoped_org_id,))
        result.append(
            {
                **({"class_org_unit_id": row["class_org_unit_id"]} if with_org_labels else {}),
                "member_id": int(row["id"]),
                "name": row["name"],
                "org_unit_id": scoped_org_id,
                "org_name": scoped_org["name"] if scoped_org else row["org_name"],
                "class_name": row["class_name"],
                "group_name": row["group_name"],
                "status": row["status"],
                "phone_masked": row["phone_masked"],
                "join_date": row["join_date"],
            }
        )
    return member_org_labels(result) if with_org_labels and result else result


def reveal_contact(
    *, member_id: int, task_id: int, actor_user_id: int, purpose: str, client_reference: str | None
) -> dict[str, str]:
    def record_attempt(result: str, task: dict[str, Any] | None = None) -> None:
        with transaction() as connection:
            write_audit(
                connection,
                actor_user_id=actor_user_id,
                action="members.contact.reveal",
                resource_type="member",
                resource_id=str(member_id),
                org_unit_id=task["org_unit_id"] if task else None,
                purpose=purpose,
                result=result,
                after={
                    "task_id": task_id,
                    "client_reference": client_reference,
                },
            )
            if task and fetch_one("SELECT id FROM members WHERE id=?", (member_id,)):
                execute(
                    connection,
                    "INSERT INTO contact_access_logs(task_id, member_id, actor_user_id, purpose, "
                    "result, client_reference, accessed_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        task_id, member_id, actor_user_id, purpose, result,
                        client_reference, datetime.now(UTC).isoformat(),
                    ),
                )

    purpose = purpose.strip()
    if len(purpose) < 4:
        record_attempt("DENIED_INVALID_PURPOSE")
        raise ValueError("必须填写本次联系用途")
    task = fetch_one(
        "SELECT id, member_id, org_unit_id, assigned_user_id, status, due_at FROM followup_tasks WHERE id=?",
        (task_id,),
    )
    if not task or task["member_id"] != member_id:
        record_attempt("DENIED_TASK_MISMATCH", task)
        raise PermissionError("联系任务与学长不匹配")
    allowed = accessible_org_ids(actor_user_id)
    if allowed is not None and task["org_unit_id"] not in allowed:
        record_attempt("DENIED_ORG_SCOPE", task)
        raise PermissionError("联系任务不在当前组织授权范围内")
    now = datetime.now(UTC)
    if task["assigned_user_id"] != actor_user_id or task["status"] not in {"OPEN", "IN_PROGRESS"}:
        record_attempt("DENIED_TASK_OWNER_OR_STATUS", task)
        raise PermissionError("只有当前有效任务责任人可以查看")
    from app.services.followup_invitations import is_primary_assignee

    if not is_primary_assignee(task_id, actor_user_id):
        record_attempt("DENIED_INVITATION", task)
        raise PermissionError("接受服务邀请后才可以查看本次联系信息")
    if task["due_at"] and _as_utc(task["due_at"]) < now:
        record_attempt("DENIED_EXPIRED", task)
        raise PermissionError("联系任务已过期")
    allowed = accessible_org_ids(actor_user_id)
    if allowed is not None and task["org_unit_id"] not in allowed:
        record_attempt("DENIED_ORG_SCOPE", task)
        raise PermissionError("任务不在组织授权范围内")
    member = fetch_one(
        "SELECT id, name, phone_ciphertext, phone_masked FROM members WHERE id=?", (member_id,)
    )
    if not member or not member["phone_ciphertext"]:
        record_attempt("DENIED_NO_PHONE", task)
        raise ValueError("学长没有可用联系方式")
    try:
        phone = decrypt_text(member["phone_ciphertext"])
    except ValueError:
        record_attempt("DECRYPTION_FAILED", task)
        raise
    record_attempt("SUCCESS", task)
    return {"name": member["name"], "phone": phone, "expires_in": "60秒"}


def get_member_detail(member_id: int, actor_user_id: int, *, mobile_profile: bool = False) -> dict[str, Any]:
    """返回学长基本资料，手机号脱敏，不含企业敏感财务数据。

    完整手机号须经过 reveal_contact（任务用途控制）。
    完整企业敏感资料须经过 get_member_enterprise_detail（用途+审计）。
    """
    user = user_context(actor_user_id)
    if not user or "members:detail_view" not in user["permissions"]:
        raise PermissionError("当前角色不能查看学长资料")
    member = fetch_one(
        "SELECT m.id, m.name, m.org_unit_id, o.name AS org_name, "
        "m.phone_masked, m.phone_last4, "
        "m.gender, m.birthday, m.district, "
        f"{CURRENT_STUDY_CLASS_ID_SQL} AS class_org_unit_id, "
        f"{CURRENT_STUDY_CLASS_NAME_SQL} AS class_name, "
        f"{CURRENT_STUDY_GROUP_NAME_SQL} AS group_name, m.class_committee_name, m.join_date, "
        "m.study_start_date, m.membership_years, m.membership_years_overridden, m.renewal_month, m.status, m.position, "
        "m.referrer, m.referrer_center "
        "FROM members m "
        "JOIN org_units o ON o.id=m.org_unit_id WHERE m.id=?",
        (member_id,),
    )
    if not member:
        raise ValueError("学长不存在")
    allowed = accessible_org_ids(actor_user_id)
    if not can_access_member(member_id, member["org_unit_id"], allowed):
        raise PermissionError("学长不在组织授权范围内")
    with transaction() as connection:
        write_audit(
            connection,
            actor_user_id=actor_user_id,
            action="members.profile.view",
            resource_type="member",
            resource_id=str(member_id),
            org_unit_id=member["org_unit_id"],
            after={"fields": "basic_profile_masked"},
        )
    result = dict(member)
    result["membership_years"] = effective_membership_years(
        member["join_date"],
        member["membership_years"],
        member["membership_years_overridden"],
    )
    result.pop("membership_years_overridden", None)
    if mobile_profile:
        result = member_org_labels([result])[0]
    result.pop("class_org_unit_id", None)
    return result


def get_member_edit_profile(member_id: int, actor_user_id: int) -> dict[str, Any]:
    """Return current editable values to an authorized profile editor.

    The regular list, detail and timeline views remain masked.  Editing a
    profile is the only place where a maintainer needs current values to avoid
    accidental field clearing. Full phone access remains scoped and audited;
    financial values require the separate enterprise permission.
    """
    user = user_context(actor_user_id)
    if not user or "members:manage" not in user["permissions"]:
        raise PermissionError("当前角色不能编辑学员资料")
    member = fetch_one(
        "SELECT id, name, org_unit_id, development_org_unit_id, status, "
        "phone_ciphertext, company_name, gender, district, company_address, class_committee_name, "
        "birthday, birthday_lunar, join_date, study_start_date, membership_years, membership_years_overridden, renewal_month, renewal_month_overridden, "
        "position, referrer, referrer_center, industry_category, industry, "
        "company_products, employee_count, company_size, notes, political_status, social_role, email, invoice_type, invoice_title, invoice_tax_id, goal_years, revenue_growth_target, profit_growth_target, enterprise_financial_ciphertext "
        "FROM members WHERE id=?",
        (member_id,),
    )
    if not member:
        raise ValueError("学员不存在")
    allowed = accessible_org_ids(actor_user_id)
    if not can_access_member(member_id, member["org_unit_id"], allowed):
        raise PermissionError("学员不在组织授权范围内")
    phone = decrypt_text(member["phone_ciphertext"]) if member["phone_ciphertext"] else None
    financial_fields_editable = "members:enterprise_view" in user["permissions"]
    financial_data = (
        json.loads(decrypt_text(member["enterprise_financial_ciphertext"]))
        if financial_fields_editable and member["enterprise_financial_ciphertext"]
        else {}
    )
    if financial_fields_editable and not financial_data.get("annual_sales"):
        financial_data["annual_sales"] = legacy_annual_sales(member["company_size"])
    with transaction() as relation_connection:
        current_study_orgs = get_current_member_study_orgs(
            relation_connection, member_id
        )
    class_org = current_study_orgs["class"]
    group_org = current_study_orgs["group"]
    class_org_id = class_org["org_unit_id"] if class_org else None
    group_org_id = group_org["org_unit_id"] if group_org else None
    current_volunteer = read_member_current_volunteer_position(member_id)
    with transaction() as connection:
        write_audit(
            connection,
            actor_user_id=actor_user_id,
            action="members.profile.edit_view",
            resource_type="member",
            resource_id=str(member_id),
            org_unit_id=member["org_unit_id"],
            after={
                "fields": "current_profile_for_edit",
                "has_phone": bool(phone),
                "financial_fields_included": financial_fields_editable,
            },
        )
    profile = {
        key: value
        for key, value in {
            **member,
            "phone": phone,
            "class_org_unit_id": class_org_id,
            "class_org_name": class_org["org_name"] if class_org else None,
            "group_org_unit_id": group_org_id,
            "group_org_name": group_org["org_name"] if group_org else None,
            "current_volunteer_position_key": current_volunteer.get("position_key"),
            "current_volunteer_position_name": current_volunteer.get("position_name"),
            "current_volunteer_scope_level": current_volunteer.get("scope_level"),
            "current_volunteer_scope_org_unit_id": current_volunteer.get(
                "scope_org_unit_id"
            ),
            "current_volunteer_scope_name": current_volunteer.get("scope_name"),
            "current_volunteer_is_volunteer": current_volunteer.get("is_volunteer", False),
            "current_volunteer_needs_manual_review": current_volunteer.get(
                "needs_manual_review", False
            ),
            "current_volunteer_review_message": current_volunteer.get("review_message"),
            "annual_sales": financial_data.get("annual_sales"),
            "profit_margin": financial_data.get("profit_margin"),
            "financial_fields_editable": financial_fields_editable,
        }.items()
        if key
        not in {
            "phone_ciphertext",
            "enterprise_financial_ciphertext",
            "membership_years_overridden",
        }
    }
    profile["membership_years"] = effective_membership_years(
        member["join_date"],
        member["membership_years"],
        member["membership_years_overridden"],
    )
    profile["membership_years_inferred"] = not bool(
        member["membership_years_overridden"]
    )
    profile["renewal_month_overridden"] = bool(
        member["renewal_month_overridden"]
    )
    profile["employee_count"] = (
        member["employee_count"]
        if member["employee_count"] is not None
        else legacy_employee_count(member["company_size"])
    )
    profile["company_size"] = None
    if not financial_fields_editable:
        for key in INVOICE_PROFILE_FIELDS:
            profile.pop(key, None)
    # Preserve historical application-only data without a bulk production rewrite.
    # Only an explicitly converted, enrolled application may be attached.
    source = fetch_one("SELECT id, application_no, political_status, social_role, email, "
        "industry_other, goal_years, revenue_growth_target, profit_growth_target, "
        "books_read, enrollment_reason_philosophy, enrollment_reason_change, enrollment_reason_other, "
        "invoice_type, invoice_title, invoice_tax_id, invoice_registered_address, invoice_phone, invoice_bank, invoice_account "
        "FROM member_enrollment_applications WHERE converted_member_id=? AND application_status='ENROLLED' "
        "ORDER BY converted_at DESC, id DESC LIMIT 1", (member_id,))
    if source and not financial_fields_editable:
        for key in ("invoice_title", "invoice_tax_id", "invoice_registered_address", "invoice_phone", "invoice_bank", "invoice_account"):
            source.pop(key, None)
    profile["enrollment_supplement"] = source
    return profile


def member_visit_image(member_id: int, actor_user_id: int, recipient: str) -> dict:
    profile = get_member_edit_profile(member_id, actor_user_id)
    if not profile.get("phone"):
        raise ValueError("学员未维护手机号，请先补充并保存")
    user = user_context(actor_user_id)
    purpose = {"CLASS_TEACHER": "班主任走访面聊", "DIRECTOR": "董事走访面聊"}[recipient]
    org = fetch_one("SELECT name FROM org_units WHERE id=?", (profile["org_unit_id"],))
    from app.services.volunteer_positions import get_member_volunteer_services
    roles = get_member_volunteer_services(member_id).get("roles") or []
    profile["volunteer_names"] = "、".join(" · ".join(filter(None, (
        role.get("position_name"), role.get("service_unit_name") or role.get("scope_name")
    ))) for role in roles)
    profile = member_org_labels([profile])[0]
    profile["org_unit_name"] = profile.get("management_org_name") or (org or {}).get("name")
    with transaction() as connection:
        write_audit(connection, actor_user_id=actor_user_id, action="members.profile.visit_image_export",
                    resource_type="member", resource_id=str(member_id), org_unit_id=profile["org_unit_id"],
                    purpose=purpose, after={"format": "PNG", "recipient": recipient, "unmasked": True,
                                            "financial": profile["financial_fields_editable"]})
    return {"application": profile, "purpose": purpose, "exported_at": datetime.now(UTC).isoformat(),
            "exported_by": user.get("display_name") or user.get("username") or str(actor_user_id)}


def get_member_change_history(
    member_id: int, actor_user_id: int
) -> list[dict[str, Any]]:
    """Return privacy-safe member changes and audit the read.

    Change snapshots are an internal persistence detail and can contain notes or
    enterprise fields.  The ordinary history view only needs the fields that
    explain identity, status and formal organization changes, so it must not
    return the stored JSON blobs verbatim.
    """
    user = user_context(actor_user_id)
    if not user or "members:detail_view" not in user["permissions"]:
        raise PermissionError("当前角色不能查看学长变更历史")
    member = fetch_one(
        "SELECT id, org_unit_id FROM members WHERE id=?",
        (member_id,),
    )
    if not member:
        raise ValueError("学长不存在")
    allowed = accessible_org_ids(actor_user_id)
    if not can_access_member(member_id, member["org_unit_id"], allowed):
        raise PermissionError("学长不在组织授权范围内")

    safe_fields = {
        "name",
        "org_unit_id",
        "development_org_unit_id",
        "status",
        "phone_masked",
        "class_committee_name",
        "class_name",
        "group_name",
        "class_org_unit_id",
        "group_org_unit_id",
        "source",
        "renewal_cycle_id",
    }

    def safe_snapshot(value: Any) -> dict[str, Any]:
        try:
            parsed = json.loads(value or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            return {}
        if not isinstance(parsed, dict):
            return {}
        return {key: parsed[key] for key in safe_fields if key in parsed}

    rows = fetch_all(
        "SELECT id, change_type, before_json, after_json, changed_by, changed_at "
        "FROM member_change_history WHERE member_id=? ORDER BY changed_at DESC, id DESC",
        (member_id,),
    )
    result = [
        {
            **row,
            "before_json": json.dumps(
                safe_snapshot(row["before_json"]), ensure_ascii=False, default=str
            ),
            "after_json": json.dumps(
                safe_snapshot(row["after_json"]), ensure_ascii=False, default=str
            ),
        }
        for row in rows
    ]
    with transaction() as connection:
        write_audit(
            connection,
            actor_user_id=actor_user_id,
            action="members.change_history.view",
            resource_type="member",
            resource_id=str(member_id),
            org_unit_id=member["org_unit_id"],
            after={"change_count": len(result), "fields": "privacy_safe_history"},
        )
    return result


def get_member_timeline(
    member_id: int, actor_user_id: int, *, limit: int = 100
) -> dict[str, Any]:
    """Return a privacy-safe, read-only service timeline for one member.

    Timeline entries intentionally contain event metadata only. Follow-up notes,
    renewal summaries and enterprise visit narratives remain behind their own
    task/cycle permissions and are never copied into this aggregate response.
    """
    user = user_context(actor_user_id)
    if not user or "members:detail_view" not in user["permissions"]:
        raise PermissionError("当前角色不能查看学长服务时间线")
    member = fetch_one(
        "SELECT m.id, m.name, m.org_unit_id, m.development_org_unit_id, "
        "o.name AS org_name, m.phone_masked, "
        f"{CURRENT_STUDY_CLASS_NAME_SQL} AS class_name, "
        f"{CURRENT_STUDY_GROUP_NAME_SQL} AS group_name, m.status "
        "FROM members m JOIN org_units o ON o.id=m.org_unit_id WHERE m.id=?",
        (member_id,),
    )
    if not member:
        raise ValueError("学长不存在")
    allowed = accessible_org_ids(actor_user_id)
    if not can_access_member(member_id, member["org_unit_id"], allowed):
        raise PermissionError("学长不在组织授权范围内")

    def timestamp(value: Any) -> str | None:
        if value is None:
            return None
        if isinstance(value, datetime):
            return value.astimezone(UTC).isoformat()
        return str(value)

    events: list[dict[str, Any]] = []
    changes = fetch_all(
        "SELECT id, change_type, changed_by, changed_at FROM member_change_history "
        "WHERE member_id=? ORDER BY changed_at DESC, id DESC",
        (member_id,),
    )
    for row in changes:
        events.append(
            {
                "id": f"member-change-{row['id']}",
                "event_type": "PROFILE_CHANGE",
                "occurred_at": timestamp(row["changed_at"]),
                "title": "学员档案变更",
                "status": row["change_type"],
                "actor_id": row["changed_by"],
            }
        )

    if "members:read" in user["permissions"]:
        attendance_rows = fetch_all(
            "SELECT ar.id, ar.attendance_status, ar.checked_at, ar.participant_type, "
            "s.session_code, s.session_name, g.event_date, g.title, g.activity_type "
            "FROM attendance_records ar "
            "JOIN attendance_sessions s ON s.id=ar.attendance_session_id "
            "JOIN attendance_event_groups g ON g.id=s.event_group_id "
            "WHERE ar.member_id=? ORDER BY COALESCE(ar.checked_at, g.event_date) DESC, ar.id DESC",
            (member_id,),
        )
        for row in attendance_rows:
            events.append(
                {
                    "id": f"attendance-{row['id']}",
                    "event_type": "ATTENDANCE",
                    "occurred_at": timestamp(row["checked_at"] or row["event_date"]),
                    "title": row["title"] or "签到活动",
                    "status": row["attendance_status"],
                    "channel": row["session_name"] or row["session_code"],
                    "activity_type": row["activity_type"],
                    "participant_type": row["participant_type"],
                }
            )

        legacy_activity_rows = fetch_all(
            "SELECT id, activity_type, occurred_on, participation_status, title, "
            "duration_minutes, source_system FROM member_activity_facts "
            "WHERE member_id=? ORDER BY occurred_on DESC, id DESC",
            (member_id,),
        )
        for row in legacy_activity_rows:
            events.append(
                {
                    "id": f"legacy-activity-{row['id']}",
                    "event_type": "LEARNING_ACTIVITY",
                    "occurred_at": timestamp(row["occurred_on"]),
                    "title": row["title"] or "历史学习活动",
                    "status": row["participation_status"],
                    "channel": row["activity_type"],
                    "duration_minutes": row["duration_minutes"],
                    "source_system": row["source_system"],
                }
            )

    if "followups:manage" in user["permissions"]:
        task_rows = fetch_all(
            "SELECT id, org_unit_id, task_type, status, confidentiality_level, "
            "assigned_user_id, created_at, due_at, updated_at "
            "FROM followup_tasks WHERE member_id=? ORDER BY created_at DESC, id DESC",
            (member_id,),
        )
        from app.services.followup_visibility import can_view_followup_task_metadata

        visible_task_ids: list[int] = []
        for row in task_rows:
            if not can_view_followup_task_metadata(row, actor_user_id, allowed):
                continue
            visible_task_ids.append(row["id"])
            events.append(
                {
                    "id": f"followup-task-{row['id']}",
                    "event_type": "FOLLOWUP_TASK",
                    "occurred_at": timestamp(row["created_at"]),
                    "title": "关怀服务事项",
                    "status": row["status"],
                    "channel": row["task_type"],
                    "due_at": timestamp(row["due_at"]),
                    "updated_at": timestamp(row["updated_at"]),
                }
            )
        if visible_task_ids:
            placeholders = ",".join("?" for _ in visible_task_ids)
            record_rows = fetch_all(
                "SELECT id, channel, contacted_at, outcome_code FROM followup_records "
                f"WHERE member_id=? AND task_id IN ({placeholders}) "
                "ORDER BY contacted_at DESC, id DESC",
                (member_id, *visible_task_ids),
            )
            for row in record_rows:
                events.append(
                    {
                        "id": f"followup-record-{row['id']}",
                        "event_type": "FOLLOWUP_RECORD",
                        "occurred_at": timestamp(row["contacted_at"]),
                        "title": "关怀服务记录",
                        "status": row["outcome_code"],
                        "channel": row["channel"],
                    }
                )
            visit_rows = fetch_all(
                "SELECT id, visited_at, location_type FROM enterprise_visit_records "
                f"WHERE member_id=? AND task_id IN ({placeholders}) "
                "ORDER BY visited_at DESC, id DESC",
                (member_id, *visible_task_ids),
            )
            for row in visit_rows:
                events.append(
                    {
                        "id": f"enterprise-visit-{row['id']}",
                        "event_type": "ENTERPRISE_VISIT",
                        "occurred_at": timestamp(row["visited_at"]),
                        "title": "企业走访",
                        "status": "已记录",
                        "channel": row["location_type"],
                    }
                )

    if "renewals:read" in user["permissions"]:
        current_renewal_org_id = member["org_unit_id"]
        cycle_rows = fetch_all(
            "SELECT c.id, c.renewal_year, c.org_unit_id, c.due_month, c.phase, c.status, "
            "c.completed_at, c.updated_at FROM renewal_cycles c WHERE c.member_id=? "
            "ORDER BY c.renewal_year DESC, c.id DESC",
            (member_id,),
        )
        visible_cycle_ids: list[int] = []
        for row in cycle_rows:
            if allowed is not None and current_renewal_org_id not in allowed:
                continue
            visible_cycle_ids.append(row["id"])
            events.append(
                {
                    "id": f"renewal-cycle-{row['id']}",
                    "event_type": "RENEWAL_CYCLE",
                    "occurred_at": timestamp(row["updated_at"]),
                    "title": "续费周期",
                    "status": row["status"],
                    "channel": f"{row['renewal_year']}年{row['due_month']}月",
                    "phase": row["phase"],
                }
            )
        if visible_cycle_ids:
            placeholders = ",".join("?" for _ in visible_cycle_ids)
            renewal_rows = fetch_all(
                "SELECT id, followed_at, channel FROM renewal_followups "
                f"WHERE renewal_cycle_id IN ({placeholders}) ORDER BY followed_at DESC, id DESC",
                tuple(visible_cycle_ids),
            )
            for row in renewal_rows:
                events.append(
                    {
                        "id": f"renewal-followup-{row['id']}",
                        "event_type": "RENEWAL_FOLLOWUP",
                        "occurred_at": timestamp(row["followed_at"]),
                        "title": "续费跟进",
                        "status": "已记录",
                        "channel": row["channel"],
                    }
                )

    events.sort(key=lambda item: (item.get("occurred_at") or "", item["id"]), reverse=True)
    visible_events = events[: max(1, min(limit, 200))]
    summary: dict[str, int] = {}
    for event in events:
        summary[event["event_type"]] = summary.get(event["event_type"], 0) + 1
    from app.core.settings import get_settings
    from app.services.member_service_signals import (
        attach_latest_feedback,
        build_member_service_signals,
    )

    service_signals = build_member_service_signals(
        dict(member), actor_user_id, set(user["permissions"]), allowed
    )
    feedback_enabled = get_settings().member_service_signal_feedback_enabled
    if feedback_enabled:
        attach_latest_feedback(member_id, service_signals)
    with transaction() as connection:
        write_audit(
            connection,
            actor_user_id=actor_user_id,
            action="members.timeline.view",
            resource_type="member",
            resource_id=str(member_id),
            org_unit_id=member["org_unit_id"],
            after={
                "event_count": len(visible_events),
                "service_signal_count": len(service_signals),
            },
        )
    member_view = dict(member)
    member_view.pop("development_org_unit_id", None)
    return {
        "member": member_view,
        "summary": summary,
        "service_signal_feedback_enabled": feedback_enabled,
        "service_signals": service_signals,
        "events": visible_events,
    }


def record_member_service_signal_feedback(
    member_id: int,
    actor_user_id: int,
    *,
    signal_code: str,
    rule_version: str,
    feedback_status: str,
) -> dict[str, Any]:
    """Append feedback with the current privacy-safe rule evidence snapshot."""
    from app.core.settings import get_settings
    from app.services.member_service_signals import build_member_service_signals

    settings = get_settings()
    if not settings.member_service_signal_feedback_enabled:
        raise PermissionError("学员服务提示反馈尚未启用")
    user = user_context(actor_user_id)
    if not user or "members:manage" not in user["permissions"]:
        raise PermissionError("当前角色不能提交学员服务提示反馈")
    status = feedback_status.strip().upper()
    allowed_statuses = {"CONFIRMED_VALID", "NOT_APPLICABLE", "DATA_CORRECTED"}
    if status not in allowed_statuses:
        raise ValueError("不支持的服务提示反馈状态")

    member = fetch_one(
        "SELECT id, name, org_unit_id, phone_masked, class_name, status "
        "FROM members WHERE id=?",
        (member_id,),
    )
    if not member:
        raise ValueError("学长不存在")
    allowed = accessible_org_ids(actor_user_id)
    if not can_access_member(member_id, member["org_unit_id"], allowed):
        raise PermissionError("学长不在组织授权范围内")

    current_signals = build_member_service_signals(
        dict(member), actor_user_id, set(user["permissions"]), allowed
    )
    signal = next(
        (
            item
            for item in current_signals
            if item["code"] == signal_code and item["rule_version"] == rule_version
        ),
        None,
    )
    if signal is None:
        raise ValueError("服务提示已失效或规则版本已变化，请刷新后重试")

    now = datetime.now(UTC).isoformat()
    evidence_json = json.dumps(
        signal["evidence"], ensure_ascii=False, sort_keys=True, default=str
    )
    with transaction() as connection:
        previous = execute(
            connection,
            "SELECT feedback_status FROM member_service_signal_feedback "
            "WHERE member_id=? AND signal_code=? AND rule_version=? "
            "ORDER BY created_at DESC, id DESC LIMIT 1",
            (member_id, signal_code, rule_version),
        ).fetchone()
        cursor = execute(
            connection,
            "INSERT INTO member_service_signal_feedback"
            "(member_id, org_unit_id, signal_code, rule_version, feedback_status, "
            "evidence_json, actor_user_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                member_id,
                member["org_unit_id"],
                signal_code,
                rule_version,
                status,
                evidence_json,
                actor_user_id,
                now,
            ),
        )
        feedback_id = cursor.lastrowid
        write_audit(
            connection,
            actor_user_id=actor_user_id,
            action="members.service_signal.feedback",
            resource_type="member_service_signal_feedback",
            resource_id=str(feedback_id),
            org_unit_id=member["org_unit_id"],
            before={
                "status": previous["feedback_status"] if previous else None,
            },
            after={
                "member_id": member_id,
                "signal_code": signal_code,
                "rule_version": rule_version,
                "status": status,
                "evidence_fields": sorted(signal["evidence"]),
            },
        )
    return {"id": feedback_id, "status": status, "created_at": now}


def get_member_enterprise_detail(
    member_id: int, actor_user_id: int, purpose: str
) -> dict[str, Any]:
    """返回企业敏感资料，不返回完整手机号，必须填写用途并写审计。

    仅具有 members:enterprise_view 用途权限的岗位可调用。
    """
    purpose = purpose.strip()
    if len(purpose) < 4:
        raise ValueError("必须填写查看用途（至少4个字符）")
    user = user_context(actor_user_id)
    if not user or "members:enterprise_view" not in user["permissions"]:
        raise PermissionError("当前角色不能查看完整企业资料")
    member = fetch_one(
        "SELECT m.id, m.name, m.org_unit_id, o.name AS org_name, m.phone_masked, "
        "m.gender, m.birthday, m.district, "
        f"{CURRENT_STUDY_CLASS_NAME_SQL} AS class_name, "
        f"{CURRENT_STUDY_GROUP_NAME_SQL} AS group_name, m.join_date, "
        "m.study_start_date, m.membership_years, m.membership_years_overridden, m.renewal_month, m.status, m.position, "
        "m.referrer, m.referrer_center, m.company_name, m.company_address, "
        "m.industry_category, m.industry, m.company_products, m.employee_count, m.company_size, m.notes, "
        "m.enterprise_financial_ciphertext FROM members m "
        "JOIN org_units o ON o.id=m.org_unit_id WHERE m.id=?",
        (member_id,),
    )
    if not member:
        raise ValueError("学长不存在")
    allowed = accessible_org_ids(actor_user_id)
    if not can_access_member(member_id, member["org_unit_id"], allowed):
        raise PermissionError("学长不在组织授权范围内")
    financial_data = (
        json.loads(decrypt_text(member["enterprise_financial_ciphertext"]))
        if member["enterprise_financial_ciphertext"]
        else {}
    )
    if not financial_data.get("annual_sales"):
        financial_data["annual_sales"] = legacy_annual_sales(member["company_size"])
    with transaction() as connection:
        write_audit(
            connection,
            actor_user_id=actor_user_id,
            action="members.profile.enterprise_view",
            resource_type="member",
            resource_id=str(member_id),
            org_unit_id=member["org_unit_id"],
            purpose=purpose,
            after={"fields": "full_member_and_enterprise_profile"},
        )
    result = {
        key: value
        for key, value in {
            **member,
            "annual_sales": financial_data.get("annual_sales"),
            "profit_margin": financial_data.get("profit_margin"),
        }.items()
        if key
        not in {"enterprise_financial_ciphertext", "membership_years_overridden"}
    }
    result["membership_years"] = effective_membership_years(
        member["join_date"],
        member["membership_years"],
        member["membership_years_overridden"],
    )
    result["employee_count"] = (
        member["employee_count"]
        if member["employee_count"] is not None
        else legacy_employee_count(member["company_size"])
    )
    return result


def normal_export_csv(user_id: int) -> str:
    rows = list_members(user_id, include_company_name=True)
    output = io.StringIO()
    writer = csv.DictWriter(
        output,
        fieldnames=["member_code", "name", "org_name", "phone_masked", "company_name", "status"],
    )
    writer.writeheader()
    writer.writerows(
        {key: row.get(key) for key in writer.fieldnames}
        for row in rows
    )
    with transaction() as connection:
        write_audit(
            connection,
            actor_user_id=user_id,
            action="exports.members.normal",
            resource_type="member_export",
            after={"row_count": len(rows), "sensitive_fields": False},
        )
    return "\ufeff" + output.getvalue()


def create_sensitive_export(user_id: int, purpose: str, second_confirmed: bool) -> int:
    purpose = purpose.strip()
    if not second_confirmed or len(purpose) < 6:
        raise ValueError("敏感导出必须填写用途并完成二次确认")
    user = user_context(user_id)
    if not user or "exports:sensitive" not in user["permissions"]:
        raise PermissionError("仅数据安全管理员可执行敏感导出")
    rows = list_members(user_id)
    output = io.StringIO()
    writer = csv.DictWriter(
        output,
        fieldnames=["member_code", "name", "org_name", "phone", "company_name", "status"],
    )
    writer.writeheader()
    for row in rows:
        sensitive = fetch_one("SELECT phone_ciphertext FROM members WHERE id=?", (row["id"],))
        writer.writerow({
            "member_code": row["member_code"],
            "name": row["name"],
            "org_name": row["org_name"],
            "phone": decrypt_text(sensitive["phone_ciphertext"]) if sensitive["phone_ciphertext"] else "",
            "company_name": row.get("company_name"),
            "status": row["status"],
        })
    now = datetime.now(UTC)
    expires = now + timedelta(minutes=15)
    watermark = f"敏感数据｜仅限{user['display_name']}｜{now.isoformat()}"
    payload = encrypt_text(watermark + "\n" + output.getvalue())
    with transaction() as connection:
        cursor = execute(
            connection,
            "INSERT INTO sensitive_export_jobs(actor_user_id, export_type, org_scope_json, fields_json, "
            "purpose, second_confirmed, watermark_text, payload_ciphertext, status, expires_at, created_at) "
            "VALUES (?, 'SENSITIVE', ?, ?, ?, 1, ?, ?, 'READY', ?, ?)",
            (
                user_id, json.dumps(user["scopes"], ensure_ascii=False),
                json.dumps(writer.fieldnames, ensure_ascii=False), purpose, watermark, payload,
                expires.isoformat(), now.isoformat(),
            ),
        )
        job_id = cursor.lastrowid
        write_audit(
            connection,
            actor_user_id=user_id,
            action="exports.members.sensitive.create",
            resource_type="sensitive_export_job",
            resource_id=str(job_id),
            purpose=purpose,
            after={"row_count": len(rows), "expires_at": expires.isoformat()},
        )
        return job_id


def download_sensitive_export(job_id: int, user_id: int) -> str:
    user = user_context(user_id)
    if not user or "exports:sensitive" not in user["permissions"]:
        raise PermissionError("仅数据安全管理员可下载敏感导出")
    job = fetch_one("SELECT * FROM sensitive_export_jobs WHERE id=?", (job_id,))
    if not job or job["actor_user_id"] != user_id or job["status"] != "READY":
        raise PermissionError("导出任务不可用")
    if _as_utc(job["expires_at"]) < datetime.now(UTC):
        raise PermissionError("导出链接已过期")
    with transaction() as connection:
        execute(
            connection,
            "INSERT INTO export_download_logs(export_job_id, actor_user_id, result, downloaded_at) "
            "VALUES (?, ?, 'SUCCESS', ?)",
            (job_id, user_id, datetime.now(UTC).isoformat()),
        )
    return decrypt_text(job["payload_ciphertext"])
