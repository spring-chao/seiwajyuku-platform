"""Platform-wide, non-personal service guidance. No tenant records or chat history."""
from datetime import UTC, datetime
import json
from pathlib import Path
import re
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, ConfigDict, Field

from app.api.auth import bearer, current_user, require_permission
from app.api.wechat import _session_token
from app.db import execute, fetch_all, transaction
from app.services.audit import write_audit
from app.services.iam import accessible_org_ids
from app.services.wechat_identity import WeChatIdentityError, resolve_member_session

router = APIRouter(prefix="/api/v1/knowledge", tags=["knowledge"])
channel_router = APIRouter(prefix=router.prefix, tags=["knowledge"])
seed = json.loads((Path(__file__).parents[1] / "data/service_knowledge.json").read_text(encoding="utf8"))
BASE = {row["id"]: row for row in seed["entries"]}
CATEGORIES = ["入塾申请", "报名与签到", "学习与学分", "身份与服务", "运营办理"]
RESERVED = {*CATEGORIES, "知识库", "服务指南", "确认", "取消", "清空", "今日待办", "我的提醒",
            "我的学分", "我有多少学分", "我的学习记录", "我的活动记录", "我的班级", "帮助", "菜单"}
FIELDS = ("id", "category", "question", "answer", "aliases", "source", "audience", "link", "follow")
BLOCKED = re.compile(r"(?:\d[\s()－+.-]*){7}|@|https?:|www\.|密码|验证码|密钥|令牌|身份证|银行卡|"
                     r"[\x00-\x1f<>]|[a-zA-Z0-9_-]{24,}|盛和塾", re.I)


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Draft(Payload):
    revision: int = Field(ge=0)
    category: str
    question: str = Field(min_length=2, max_length=54)
    aliases: list[str] = Field(default_factory=list, max_length=16)
    answer: str = Field(min_length=2, max_length=500)
    source: str = Field(min_length=2, max_length=50)


class Decision(Payload):
    revision: int = Field(gt=0)
    action: Literal["submit", "approve", "reject"]
    reason: str = Field(default="", max_length=180)


class Feedback(Payload):
    question: str = Field(min_length=4, max_length=100)


def safe(text):
    if BLOCKED.search(text):
        raise HTTPException(422, "请去除个人信息、敏感内容、链接或特殊格式")


def key(text):
    return re.sub(r"^(?:小塾)?(?:请问一下|请问|我想问一下|请教一下|我想知道)?", "",
                  re.sub(r"[\s，。？！?!：:,.]", "", text))


def phrases(row):
    return [key(q) for q in [row["question"], *row["aliases"]]]


def validate(item, items):
    if item["category"] not in CATEGORIES:
        raise HTTPException(422, "分类无效")
    for text in [item["question"], item["answer"], item["source"], *item["aliases"]]:
        safe(text)
    keys = phrases(item)
    if (any(len(alias) > 54 for alias in item["aliases"]) or
            any(not 2 <= len(q) <= 54 or q.startswith(("知识库", "服务指南", "反馈问题")) or
                re.fullmatch(r"确认\d+|取消提醒.*|第?[1-5一二三四五][个位]?", q) for q in keys)):
        raise HTTPException(422, "请使用简短的通用问句，避免命令前缀")
    taken = RESERVED.copy()
    for other in items.values():
        if other["id"] != item["id"]:
            for version in (other["live"], other["draft"]):
                if version:
                    taken.update(phrases(version))
    if len(set(keys)) != len(keys) or taken.intersection(keys):
        raise HTTPException(409, "问题或其他问法与已有内容、分类或指令冲突")


def entries(c):
    items = {k: dict(id=k, revision=0, status="published", author_id=None, reason="",
                     live={f: v[f] for f in FIELDS}, draft=None, updated_at="") for k, v in BASE.items()}
    for raw in execute(c, "SELECT * FROM knowledge_entries WHERE entry_id <> '_lock'").fetchall():
        row = dict(raw)
        uid = row.pop("entry_id")
        items[uid] = dict(id=uid, live=json.loads(row.pop("live_json") or "null"),
                          draft=json.loads(row.pop("draft_json") or "null"), **row)
    return items


def lock(c):
    # Serialize duplicate checks across different entry IDs on SQLite and MySQL.
    if execute(c, "UPDATE knowledge_entries SET revision=revision+1 WHERE entry_id='_lock'").rowcount != 1:
        raise HTTPException(503, "知识库尚未初始化")


def review_allowed(user):
    return ("knowledge:review" in user["permissions"]
            and accessible_org_ids(user["id"], "knowledge:review") is None)


def envelope(response, data):
    response.headers["Cache-Control"] = "no-store"
    return {"success": True, "data": data}


def published(response, operator=False):
    with transaction() as c:
        rows = [v["live"] for v in entries(c).values() if v["live"]]
    allowed = {"public", "operator"} if operator else {"public"}
    return envelope(response, {"version": 1, "entries": [r for r in rows if r["audience"] in allowed]})


@channel_router.get("/public")
def public(response: Response):
    from app.api.assistant import TERMS
    result = published(response)
    result["data"]["terms"] = TERMS
    return result


@channel_router.get("/operator")
def operator(response: Response, user=Depends(current_user)):
    return published(response, "followups:manage" in user["permissions"])


@router.get("/center")
def center(response: Response, user=Depends(require_permission("knowledge:edit"))):
    can_review = review_allowed(user)
    with transaction() as c:
        rows = list(entries(c).values())
    if not can_review:
        rows = [r for r in rows if r["live"] or r["author_id"] == user["id"]]
        for row in rows:
            if row["draft"] and row["author_id"] != user["id"]:
                row.update(draft=None, reason="")
    questions = fetch_all("SELECT feedback_id,channel,question,created_at FROM knowledge_feedback "
                          "WHERE resolved_by IS NULL ORDER BY created_at DESC LIMIT 200")
    return envelope(response, dict(items=rows, feedback=questions, categories=CATEGORIES,
                                   admin_only=False,
                                   user_id=user["id"], can_review=can_review))


def persist(c, row, user, action):
    uid = row["id"]
    rev = row["revision"]
    values = (rev + 1, json.dumps(row["live"], ensure_ascii=False), json.dumps(row["draft"], ensure_ascii=False),
              row["status"], row["author_id"], row["reason"], datetime.now(UTC).isoformat(), uid)
    if rev:
        count = execute(c, "UPDATE knowledge_entries SET revision=?,live_json=?,draft_json=?,status=?,"
                        "author_id=?,reason=?,updated_at=? WHERE entry_id=? AND revision=?", (*values, rev)).rowcount
        if count != 1:
            raise HTTPException(409, "版本已变化，请刷新")
    else:
        execute(c, "INSERT INTO knowledge_entries (revision,live_json,draft_json,status,author_id,reason,"
                "updated_at,entry_id) VALUES (?,?,?,?,?,?,?,?)", values)
    write_audit(c, actor_user_id=user["id"], action="knowledge." + action, resource_type="knowledge",
                resource_id=uid, after={"revision": rev+1, "status": row["status"]})
    return {"success": True, "data": {"id": uid, "revision": rev+1}}


@router.put("/draft/{entry_id}")
def save(entry_id: str, body: Draft, user=Depends(require_permission("knowledge:edit"))):
    with transaction() as c:
        lock(c)
        items = entries(c)
        if entry_id == "new":
            if len(items) >= 300:
                raise HTTPException(409, "知识库已达容量上限")
            row = dict(id="faq" + uuid4().hex, revision=0, live=None, draft=None, status="new")
        elif entry_id in items:
            row = items[entry_id]
        else:
            raise HTTPException(404, "未找到问答")
        if row["revision"] != body.revision or row["status"] == "pending":
            raise HTTPException(409, "版本已变化或正在审核，请刷新")
        if row["draft"] and row["author_id"] != user["id"]:
            raise HTTPException(403, "仅起草人可修改这份草稿")
        audience = "operator" if body.category == "运营办理" else "public"
        old = row["live"] or row["draft"]
        if old and old["audience"] != audience:
            raise HTTPException(409, "不能更改问答的可见范围")
        item = dict(link="", follow=[], **body.model_dump(exclude={"revision"}), id=row["id"], audience=audience)
        if old:
            item.update(link=old["link"], follow=old["follow"])
        validate(item, items)
        row.update(status="draft", author_id=user["id"], reason="", draft=item)
        return persist(c, row, user, "save")


@router.post("/review/{entry_id}")
def decide(entry_id: str, body: Decision, user=Depends(require_permission("knowledge:edit"))):
    reviewer = review_allowed(user)
    safe(body.reason)
    with transaction() as c:
        lock(c)
        items = entries(c)
        row = items.get(entry_id)
        if not row or not row["draft"] or row["revision"] != body.revision:
            raise HTTPException(409, "版本已变化，请刷新")
        if body.action == "submit":
            if user["id"] != row["author_id"] or row["status"] != "draft":
                raise HTTPException(403, "仅起草人可提交草稿")
            row.update(status="pending")
        else:
            if not reviewer or row["author_id"] == user["id"]:
                raise HTTPException(403, "须由另一位有全局审核权限的人员处理")
            if row["status"] != "pending":
                raise HTTPException(409, "该问答未提交审核")
            if body.action == "reject":
                if not body.reason:
                    raise HTTPException(422, "请填写退回原因")
                row.update(status="returned", reason=body.reason)
            else:
                validate(row["draft"], items)
                row.update(status="published", live=row["draft"], draft=None)
        return persist(c, row, user, body.action)


def collect(body, channel):
    safe(body.question)
    if re.search(r"电话|手机|微信号|住址|姓名|公司|学长的|备注|账号|联系人|付款|转账", body.question):
        raise HTTPException(422, "请只提交通用问题，不含个人资料")
    with transaction() as c:
        lock(c)
        exists = execute(c, "SELECT feedback_id FROM knowledge_feedback WHERE question=? AND resolved_by IS NULL",
                         (body.question,)).fetchone()
        if not exists:
            execute(c, "INSERT INTO knowledge_feedback (feedback_id,channel,question,created_at) VALUES (?,?,?,?)",
                    (uuid4().hex, channel, body.question, datetime.now(UTC).isoformat()))
    return {"success": True}


@channel_router.post("/feedback/member")
def feedback_member(body: Feedback, credentials: HTTPAuthorizationCredentials | None = Depends(bearer)):
    try:
        resolve_member_session(_session_token(credentials))
    except WeChatIdentityError as exc:
        raise HTTPException(401, "请重新绑定") from exc
    return collect(body, "小程序")


@channel_router.post("/feedback/operator")
def feedback_operator(body: Feedback, user=Depends(require_permission("followups:manage"))):
    return collect(body, "企微")


@router.post("/resolve/{feedback_id}")
def resolve(feedback_id: str, user=Depends(require_permission("knowledge:edit"))):
    with transaction() as c:
        if execute(c, "UPDATE knowledge_feedback SET resolved_by=? WHERE feedback_id=? AND resolved_by IS NULL",
                   (user["id"], feedback_id)).rowcount != 1:
            raise HTTPException(409, "该反馈已处理")
        write_audit(c, actor_user_id=user["id"], action="knowledge.resolve",
                    resource_type="knowledge_feedback", resource_id=feedback_id)
    return {"success": True}
