"""Organization and member selectors for scoped credit work."""
from app.db import connect, execute
from app.services.iam import accessible_org_ids
from app.services.study_membership import CURRENT_CLASS_ID_SQL, CURRENT_GROUP_ID_SQL


def _center_id(units, parent_id):
    seen = set()
    while parent_id in units and parent_id not in seen:
        seen.add(parent_id)
        unit = units[parent_id]
        if unit["unit_type"] == "REGIONAL_CENTER":
            return parent_id
        parent_id = unit["parent_id"]
    return None


def ledger_org_catalog(connection, allowed):
    units = {row["id"]: dict(row) for row in execute(
        connection, "SELECT id,name,unit_type,parent_id,is_active FROM org_units ORDER BY name,id"
    ).fetchall()}
    classes = [
        {"id": row["id"], "name": row["name"], "center_id": _center_id(units, row["parent_id"]),
         "is_active": bool(row["is_active"])}
        for row in units.values()
        if row["unit_type"] in {"CLASS", "SPECIAL_COHORT"} and (allowed is None or row["id"] in allowed)
    ]
    class_ids = {row["id"] for row in classes}
    center_ids = {row["center_id"] for row in classes}
    return {
        "centers": [{"id": row["id"], "name": row["name"]} for row in units.values() if row["id"] in center_ids],
        "classes": classes,
        "groups": [
            {"id": row["id"], "name": row["name"], "class_id": row["parent_id"]}
            for row in units.values()
            if row["unit_type"] == "GROUP" and row["is_active"] and row["parent_id"] in class_ids
        ],
    }


def list_ledger_organizations(actor_user_id):
    allowed = accessible_org_ids(actor_user_id, "plans:credit_settlement_preview")
    manage = accessible_org_ids(actor_user_id, "plans:credit_settlement_manage")
    connection = connect()
    try:
        catalog = ledger_org_catalog(connection, allowed)
        for row in catalog["classes"]:
            row["can_add_manual"] = row["is_active"] and (manage is None or row["id"] in manage)
        return catalog
    finally:
        connection.close()


def name_pattern(name):
    return "%" + name.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"


def search_adjustment_members(actor_user_id, class_id, name):
    allowed = accessible_org_ids(actor_user_id, "plans:credit_settlement_manage")
    if allowed is not None and class_id not in allowed:
        raise PermissionError("班级不在当前学分结算管理授权范围内")
    name = name.strip()
    if not name:
        return []
    connection = connect()
    try:
        return [dict(row) for row in execute(
            connection,
            "SELECT m.id,m.name,m.member_code,g.name AS group_name FROM members m "
            f"LEFT JOIN org_units g ON g.id={CURRENT_GROUP_ID_SQL} "
            f"WHERE m.status='ACTIVE' AND {CURRENT_CLASS_ID_SQL}=? "
            "AND m.name LIKE ? ESCAPE '!' ORDER BY m.name,m.id LIMIT 30",
            (class_id, name_pattern(name)),
        ).fetchall()]
    finally:
        connection.close()
