"""Read-only, privacy-limited learning-credit view for the bound member."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Any
from zoneinfo import ZoneInfo

from app.db import connect, execute
from app.services.wechat_learning_years import learning_year_summary


BUSINESS_TIMEZONE = ZoneInfo("Asia/Shanghai")
RECENT_CREDIT_LIMIT = 20
_POSTED_STATUSES = ("POSTED", "REVERSED")
_CATEGORY_LABELS = {
    "STANDARD_LEARNING": "标准学习",
    "EXTENSION_ACTIVITY": "拓展活动",
}
_CREDIT_TYPE_LABELS = {
    "GROUP_MEETING_ATTENDANCE": "小组学习会出席",
    "COURSE_COMPLETION": "课程完成",
    "CLASS_MEETING_SCORE": "班级学习日",
    "DAILY_READING": "每日读书",
    "EXCELLENT_SHARE": "优秀分享",
    "MANUAL_ADJUSTMENT": "手工添加学分",
    "LEGACY_READING_AND_SHARE": "历史每日读书及分享",
    "LEGACY_CLASS_MEETING": "历史班级学习日",
}
_HISTORICAL_SOURCE_TYPE = "LEGACY_SUZHOU_2026_V1"


class MemberCreditEntryNotFound(ValueError):
    pass


def _require_active_member(connection, member_id):
    if not execute(connection, "SELECT id FROM members WHERE id=? AND status='ACTIVE' LIMIT 1",
                   (member_id,)).fetchone():
        raise ValueError("当前学员身份不可用")


def _safe_rule_text(value: Any, fallback: str) -> str:
    # Whitelist public rule labels; never publish raw snapshots or review notes.
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        return fallback
    if (
        not re.fullmatch(r"[\w\s·（）().,/，：:、—\-]+", value)
        or re.search(r"(?<!\d)1[3-9]\d{9}(?!\d)|secret|token|password|credential", value, re.I)
    ):
        return fallback
    return value.strip()


_ENTRY_COLUMNS = (
    "id,credit_category,credit_type,source_type,points,occurred_at,"
    "occurred_precision,occurred_year,occurred_month"
)
_ENTRY_ORDER = (
    "occurred_year DESC,(occurred_month IS NULL) ASC,occurred_month DESC,"
    "occurred_at DESC,id DESC"
)


def _entry_sql(connection) -> tuple[str, str, str]:
    """Read both the original exact-date ledger and the later precision schema.

    Schema inspection returns no ledger rows and never runs migrations. An old
    exact timestamp remains an exact date; partial precision upgrades fail closed.
    """
    cursor = execute(connection, "SELECT * FROM learning_credit_entries WHERE 1=0")
    columns = {item[0] for item in cursor.description}
    precision_columns = {"occurred_precision", "occurred_year", "occurred_month"}
    present = precision_columns & columns
    if present == precision_columns:
        return _ENTRY_COLUMNS, _ENTRY_ORDER, "occurred_year"
    if present or "occurred_at" not in columns:
        raise RuntimeError("学分账本结构不完整")
    if isinstance(connection, sqlite3.Connection):
        year = "CAST(strftime('%Y',occurred_at) AS INTEGER)"
        month = "CAST(strftime('%m',occurred_at) AS INTEGER)"
    else:
        year, month = "YEAR(occurred_at)", "MONTH(occurred_at)"
    projection = (
        "id,credit_category,credit_type,source_type,points,occurred_at,"
        f"'EXACT_DATE' AS occurred_precision,{year} AS occurred_year,{month} AS occurred_month"
    )
    return projection, "occurred_at DESC,id DESC", year


def get_member_credit_entries(
    member_id: int, *, limit: int = 20, offset: int = 0, snapshot_id: int | None = None,
) -> dict[str, Any]:
    """Paginate only the bound member's posted ledger, anchored against new inserts."""
    if not 1 <= limit <= 50 or offset < 0 or (snapshot_id is not None and snapshot_id < 0):
        raise ValueError("学分分页参数无效")
    connection = connect()
    try:
        _require_active_member(connection, member_id)
        entry_columns, entry_order, _ = _entry_sql(connection)
        maximum = execute(
            connection, "SELECT COALESCE(MAX(id),0) AS maximum FROM learning_credit_entries "
            "WHERE member_id=? AND status IN (?,?)", (member_id, *_POSTED_STATUSES),
        ).fetchone()
        anchor = int(maximum["maximum"]) if snapshot_id is None else min(int(maximum["maximum"]), snapshot_id)
        rows = execute(
            connection, "SELECT " + entry_columns + " FROM learning_credit_entries "
            "WHERE member_id=? AND status IN (?,?) AND id<=? ORDER BY " + entry_order + " LIMIT ? OFFSET ?",
            (member_id, *_POSTED_STATUSES, anchor, limit + 1, offset),
        ).fetchall()
        entries = [{**_entry_display(dict(row)), "entry_ref": str(row["id"])} for row in rows[:limit]]
        from app.services.credit_opening_balances import opening_summary
        return {"entries": entries, "opening_balance": opening_summary(connection, member_id=member_id), "snapshot_id": str(anchor), "has_more": len(rows) > limit,
                "next_offset": offset + len(entries)}
    finally:
        connection.close()


def get_member_credit_entry(member_id: int, entry_id: int) -> dict[str, Any]:
    """Ownership is checked in SQL; foreign and absent entries both return not found."""
    connection = connect()
    try:
        _require_active_member(connection, member_id)
        entry_columns, _, _ = _entry_sql(connection)
        row = execute(
            connection, "SELECT " + entry_columns + ",rule_key,rule_version,rule_snapshot_json,"
            "posted_at,reversal_of_entry_id,status FROM learning_credit_entries "
            "WHERE id=? AND member_id=? AND status IN (?,?) LIMIT 1",
            (entry_id, member_id, *_POSTED_STATUSES),
        ).fetchone()
        if not row:
            raise MemberCreditEntryNotFound("学分记录不存在")
        row = dict(row)
        try:
            snapshot = json.loads(row["rule_snapshot_json"] or "{}")
        except (ValueError, TypeError, RecursionError):
            snapshot = {}
        if not isinstance(snapshot, dict):
            snapshot = {}
        display = _entry_display(row)
        title = _safe_rule_text(snapshot.get("course_name"), display["credit_type_label"])
        reversed_row = execute(
            connection, "SELECT id FROM learning_credit_entries WHERE reversal_of_entry_id=? "
            "AND member_id=? AND status IN (?,?) LIMIT 1", (entry_id, member_id, *_POSTED_STATUSES),
        ).fetchone()
        original = None
        if row["reversal_of_entry_id"]:
            original = execute(
                connection, "SELECT id FROM learning_credit_entries WHERE id=? AND member_id=? "
                "AND status IN (?,?) LIMIT 1", (row["reversal_of_entry_id"], member_id, *_POSTED_STATUSES),
            ).fetchone()
        return {
            **display, "entry_ref": str(entry_id), "title": title,
            "rule_key": _safe_rule_text(row["rule_key"], "规则信息待确认"),
            "rule_version": _safe_rule_text(row["rule_version"], "规则版本待确认"),
            "course_rule_version": _safe_rule_text(snapshot.get("course_rule_version_label"), "课程规则版本待确认")
                if row["credit_type"] == "COURSE_COMPLETION" else None,
            "source_label": "历史学分原始导入" if row["source_type"] == _HISTORICAL_SOURCE_TYPE
                else "已入账学分冲销" if display["is_reversal"] else display["credit_type_label"],
            "posted_at": str(row["posted_at"]) if row["posted_at"] else None,
            "is_reversed": bool(reversed_row) or row["status"] == "REVERSED",
            "original_entry_ref": str(original["id"]) if original else None,
        }
    finally:
        connection.close()


def _points(value: Any) -> str:
    return format(Decimal(str(value or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), ".2f")


def _period_display(row: Any) -> str:
    precision = str(row.get("occurred_precision") or "EXACT_DATE")
    year = row.get("occurred_year")
    month = row.get("occurred_month")
    if precision == "YEAR" and year is not None:
        return f"{int(year):04d}年"
    if precision == "MONTH" and year is not None and month is not None:
        return f"{int(year):04d}年{int(month)}月"
    occurred_at = row.get("occurred_at")
    return str(occurred_at)[:10].replace("-", "/") if occurred_at else "时间待确认"


def _entry_display(row: Any) -> dict[str, Any]:
    credit_type = str(row.get("credit_type") or "")
    source_type = str(row.get("source_type") or "")
    credit_type_label = _CREDIT_TYPE_LABELS.get(credit_type, "其他学习")
    is_reversal = source_type == "REVERSAL"
    if source_type == _HISTORICAL_SOURCE_TYPE:
        rule_basis = "历史学分原始记录（按原值保留，未重算）"
    elif is_reversal:
        rule_basis = "原学分记录冲销"
    else:
        rule_basis = f"{credit_type_label}规则"
    category = str(row.get("credit_category") or "")
    return {
        "period_display": _period_display(row),
        "credit_category_label": _CATEGORY_LABELS.get(category, "学分"),
        "credit_type_label": "冲销记录" if is_reversal else credit_type_label,
        "rule_basis": rule_basis,
        "points": _points(row.get("points")),
        "is_reversal": is_reversal,
    }


def get_member_credit_summary(member_id: int) -> dict[str, Any]:
    """Return totals and recent posted entries for one active member only."""

    connection = connect()
    try:
        member = execute(
            connection,
            "SELECT id FROM members WHERE id=? AND status='ACTIVE' LIMIT 1",
            (member_id,),
        ).fetchone()
        if not member:
            raise ValueError("当前学员身份不可用")

        entry_columns, entry_order, year_column = _entry_sql(connection)

        status_sql = "status IN (?, ?)"
        category_rows = execute(
            connection,
            "SELECT credit_category,COALESCE(SUM(points),0) AS points "
            "FROM learning_credit_entries WHERE member_id=? AND " + status_sql +
            " GROUP BY credit_category",
            (member_id, *_POSTED_STATUSES),
        ).fetchall()
        totals = {str(row["credit_category"]): _points(row["points"]) for row in category_rows}
        standard = Decimal(totals.get("STANDARD_LEARNING", "0.00"))
        extension = Decimal(totals.get("EXTENSION_ACTIVITY", "0.00"))
        from app.services.credit_opening_balances import opening_summary
        opening = opening_summary(connection, member_id=member_id)

        current_year = datetime.now(BUSINESS_TIMEZONE).year
        annual = execute(
            connection,
            "SELECT COALESCE(SUM(points),0) AS points "
            "FROM learning_credit_entries WHERE member_id=? AND " + status_sql +
            " AND " + year_column + "=?",
            (member_id, *_POSTED_STATUSES, current_year),
        ).fetchone()
        entries = execute(
            connection,
            "SELECT " + entry_columns + " FROM learning_credit_entries WHERE member_id=? AND " + status_sql +
            " ORDER BY " + entry_order + " LIMIT ?",
            (member_id, *_POSTED_STATUSES, RECENT_CREDIT_LIMIT),
        ).fetchall()
        return {
            **learning_year_summary(connection, member_id, opening),
            "current_year": current_year,
            "total_points": _points(standard + extension + Decimal(opening["total_points"])),
            "opening_balance_points": opening["total_points"],
            "opening_balance_cutoff_date": opening["cutoff_date"],
            "has_opening_balance": opening["entry_count"] > 0,
            "current_year_points": _points(annual["points"]),
            "standard_learning_points": _points(standard),
            "extension_activity_points": _points(extension),
            "recent_entries": [_entry_display(dict(row)) for row in entries],
        }
    finally:
        connection.close()
