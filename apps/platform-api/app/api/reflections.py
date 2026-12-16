"""Class-scoped, text-only archive. It never creates credit facts."""
from datetime import UTC, date, datetime
import hashlib
import json
import re
import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pymysql.err import IntegrityError

from app.api.auth import require_permission
from app.db import atomic_transaction, execute, fetch_all, fetch_one
from app.services.audit import write_audit
from app.services.study_meetings import study_meeting_filter_options


def no_cache(response: Response):
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(prefix="/api/v1/reflections", tags=["reflections"], dependencies=[Depends(no_cache)])
manager = require_permission("plans:credit_activity_fact_manage")


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    region_id: str = Field(default="", max_length=64)
    class_id: str = Field(default="", max_length=64)
    year: str = Field(default="", pattern=r"^(20[0-9]{2}|)$")
    revisit: bool = False
    keyword: str = Field(default="", max_length=80)
    page: int = Field(default=1, ge=1, le=100000)


class Article(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    class_id: str = Field(min_length=1, max_length=64)
    shared_on: str = Field(pattern=r"^20[0-9]{2}-[0-9]{2}-[0-9]{2}$")
    author: str = Field(min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=30000)
    revisit_text: str = Field(default="", max_length=5000)

    @field_validator("shared_on")
    @classmethod
    def check_date(cls, value):
        date.fromisoformat(value)
        return value

    @field_validator("author", "title", "body", "revisit_text")
    @classmethod
    def text_only(cls, value):
        if re.search(r"1[3-9][0-9]{9}", value):
            raise ValueError("请先隐去联系方式")
        if (re.search(r"(?i)<\s*(img|svg|picture|object|iframe)\b|data\s*:\s*image|"
                      r"!\[[^\]]*\]\(|[\x00-\x08\x0b\x0c\x0e-\x1f]", value)
                or re.search(r"[a-zA-Z0-9+/]{200,}", re.sub(r"\s", "", value))):
            raise ValueError("只接收纯文字")
        return value


class Revision(Article):
    revision: int = Field(ge=1)


def _options(user):
    return study_meeting_filter_options(actor_user_id=user["id"])


def _ids(options, q=None):
    return {key for row in options["classes"]
            if not q or ((not q.region_id or q.region_id == row["management_org_unit_id"])
                         and (not q.class_id or q.class_id == row["id"]))
            for key in row["related_class_ids"]}


@router.post("/search")
def search(q: Query, user=Depends(manager)):
    options = _options(user)
    ids = sorted(_ids(options, q))
    result = {**options, "total": 0, "items": []}
    if ids:
        column = "revisit_on" if q.revisit else "shared_on"
        order = "revisit_on ASC, id ASC" if q.revisit else "shared_on DESC, id DESC"
        where = " FROM excellent_reflections WHERE class_id IN (" + ",".join("?" for _ in ids) + ")"
        params = list(ids)
        if q.year:
            where += f" AND {column} LIKE ?"
            params.append(q.year + "-%")
        if q.keyword:
            where += " AND (INSTR(author,?)>0 OR INSTR(title,?)>0 OR INSTR(body,?)>0 OR INSTR(revisit_text,?)>0)"
            params.extend([q.keyword] * 4)
        result["total"] = fetch_one("SELECT COUNT(*) AS n" + where, tuple(params))["n"]
        result["items"] = fetch_all(
            "SELECT id, class_id, author, title, shared_on, revisit_on, "
            "CASE WHEN revisit_text='' THEN 0 ELSE 1 END AS revisited"
            + where + f" ORDER BY {order} LIMIT 20 OFFSET ?", (*params, (q.page - 1) * 20))
    return {"success": True, "data": result}


def _find(article_id, options):
    row = fetch_one("SELECT id, class_id, author, title, shared_on, revisit_on, body, "
                    "revisit_text, revision FROM excellent_reflections WHERE id=?", (article_id,))
    if not row or row["class_id"] not in _ids(options):
        raise HTTPException(404, "未找到该检视")
    return row


def _audit(connection, user, action, row):
    write_audit(connection, actor_user_id=user["id"], action="reflection." + action,
                resource_type="excellent_reflection", resource_id=str(row["id"]),
                org_unit_id=row["class_id"], after={"revision": row["revision"]})


@router.get("/{article_id}")
def detail(article_id: int, user=Depends(manager)):
    with atomic_transaction() as conn:
        row = _find(article_id, _options(user))
        _audit(conn, user, "read", row)
        return {"success": True, "data": row}


def _save(user, data, article_id=None):
    shared = date.fromisoformat(data.shared_on)
    try:
        due = shared.replace(year=shared.year + 3)
    except ValueError:  # 29 February
        due = shared.replace(year=shared.year + 3, day=28)
    try:
        with atomic_transaction() as conn:
            options = _options(user)
            current = _find(article_id, options) if article_id is not None else None
            if data.class_id not in {r["id"] for r in options["classes"]}:
                raise HTTPException(403, "该班级不在可维护范围内")
            # Keep the original organization ID when editing a historical alias.
            class_id = data.class_id
            if current and current["class_id"] in _ids(options, Query(class_id=data.class_id)):
                class_id = current["class_id"]
            key = [class_id, data.shared_on, data.author, "".join(data.body.split())]
            digest = hashlib.sha256(json.dumps(key, ensure_ascii=False).encode()).hexdigest()
            values = (class_id, data.shared_on, due.isoformat(), data.author, data.title, data.body,
                      data.revisit_text, digest, datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S"))
            if current:
                cursor = execute(conn, "UPDATE excellent_reflections SET class_id=?,shared_on=?,"
                                 "revisit_on=?,author=?,title=?,body=?,revisit_text=?,fingerprint=?,"
                                 "updated_at=?,revision=revision+1 WHERE id=? AND revision=? AND class_id=?",
                                 (*values, article_id, data.revision, current["class_id"]))
                if cursor.rowcount != 1:
                    raise HTTPException(409, "检视已有更新，请重新打开后核对")
            else:
                cursor = execute(conn, "INSERT INTO excellent_reflections(class_id,shared_on,revisit_on,"
                                 "author,title,body,revisit_text,fingerprint,updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                                 values)
                article_id = cursor.lastrowid
            row = _find(article_id, options)
            _audit(conn, user, "update" if current else "create", row)
            return {"success": True, "data": {"id": article_id}}
    except (IntegrityError, sqlite3.IntegrityError) as exc:
        if "fingerprint" in str(exc).lower():
            raise HTTPException(409, "本班当天已收录这位分享人的相同原文") from exc
        raise


@router.post("")
def create(data: Article, user=Depends(manager)):
    return _save(user, data)


@router.put("/{article_id}")
def update(article_id: int, data: Revision, user=Depends(manager)):
    return _save(user, data, article_id)
