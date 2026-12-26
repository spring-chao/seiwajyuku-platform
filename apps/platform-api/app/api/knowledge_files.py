"""Private source files and extractive review proposals for the knowledge center."""
from datetime import datetime, UTC
import base64
from typing import Literal
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import unquote, quote
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from app.api.auth import bearer, require_permission
from app.api.knowledge import Payload, entries, envelope, lock, persist, review_allowed, safe, validate
from app.api.wechat import _session_token
from app.services.iam import accessible_org_ids
from app.services.wechat_identity import WeChatIdentityError, resolve_member_session
from app.db import execute, fetch_all, fetch_one, transaction
from app.services.audit import write_audit

router = APIRouter(prefix="/api/v1/knowledge", tags=["knowledge"])
member_router = APIRouter(prefix=router.prefix, tags=["knowledge"])
editor = require_permission("knowledge:edit")
LIMIT = 4 * 1024 * 1024
READER = Path(__file__).parents[1] / "services" / "knowledge_reader.py"
PRIVATE = re.compile(r"内部|保密|员工|学员名单|员工名单|员工通讯录|薪酬|身份证|银行|联系方式|住址|备注|机密|仅供|通讯录|手机号")
TOPICS = [("运营办理", r"跟进|运营办理|回访|服务邀请|工作人员操作"),
          ("报名与签到", r"报名|签到|空巴|活动"),
          ("入塾申请", r"入塾|加入守则|申请表|缴费"),
          ("学习与学分", r"学习|学分|课程|读书|检视|班会"),
          ("身份与服务", r"绑定|资料|教学目标|志工|服务")]


def classify(text):
    return next((name for name, pattern in TOPICS if re.search(pattern, text)), "待分类")


def extract(data, ext):
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "PYTHONPATH", "LANG") if k in os.environ}
    try:
        result = subprocess.run([sys.executable, "-B", str(READER), ext], input=data,
                                env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=9)
    except subprocess.TimeoutExpired:
        return [], True
    if result.returncode:
        if ext == "pdf":
            return [], True
        raise HTTPException(422, "无法安全读取文件，请检查格式或转换为 UTF-8 文本")
    return json.loads(result.stdout)


def candidates(rows):
    """Use source wording only. Support Q/A pairs, heading paragraphs and plain policies."""
    question = location = ""
    for pos, raw in rows:
        line = re.sub(r"^\s*(?:[-*] |#{1,6}\s+|\d+[、.]\s*)", "", raw).strip("* ")
        pair = re.match(r"^(?:问题?|Q)\s*[：:]\s*(.+)", line, re.I)
        if pair:
            line = pair[1]
        parts = re.split(r"\s*(?:答案?|A)[：:]\s*", line, maxsplit=1)
        if len(parts) == 2 and parts[0]:
            yield pos, parts[0], parts[1]
            question = ""
        elif pair or line.endswith(("?", "？")) or raw.startswith("#"):
            location, question = pos, line
        elif question:
            yield location, question, parts[-1]
            question = ""
        elif re.match(r"^[^：:]{2,28}[：:]", line):
            title, answer = re.split("[：:]", line, maxsplit=1)
            yield pos, title + "有什么要求？", answer
        elif 10 <= len(line) <= 500 and classify(line) != "待分类":
            title = re.split(r"[，。、；]", line)[0][:16]
            yield pos, "关于「" + title + "」有哪些说明？", line


def receipt(row, duplicate):
    return {"success": True, "data": {"duplicate": duplicate, "file_id": row["file_id"],
            "category": row["category"], "count": len(json.loads(row["entry_ids"])), "note": row["note"]}}


def archive(data, name, user):
    ext = name.rsplit(".", 1)[-1].lower()
    if not data or ext not in {"txt", "md", "docx", "pdf", "pptx"} or "." not in name:
        raise HTTPException(422, "请选择非空的 PPTX、DOCX、PDF、TXT 或 Markdown 文档")
    if not re.fullmatch(r"[\w .（）()《》【】、-]{1,120}", name) or ".." in name:
        raise HTTPException(422, "文件名请使用简短的文字、数字或常见分隔符")
    title = re.sub(r"(?<!\d)20\d{2}[01]\d[0-3]\d(?!\d)", "", name)
    # Private source filenames are not published as mini-program copy.
    safe(title.replace("盛和塾", ""))
    if ext == "pdf" and (not data.startswith(b"%PDF-") or b"%%EOF" not in data[-2048:]):
        raise HTTPException(422, "PDF 文件格式不符")
    digest = hashlib.sha256(data).hexdigest()
    rows, partial = extract(data, ext)
    overview = title + " " + " ".join(text for _, text in rows)
    category = classify(overview)
    restricted = bool(PRIVATE.search(overview) or re.search(r"(?:\d[- ()]*){7}|@", overview))
    uid, actor = "doc" + uuid4().hex[:29], user["id"]
    shareable = ext in {"pptx", "pdf", "docx"} and not (restricted or partial)
    with transaction() as c:
        lock(c)
        old = execute(c, "SELECT file_id,author_id,category,entry_ids,note FROM knowledge_files WHERE digest=?",
                      (digest,)).fetchone()
        if old:
            if old["author_id"] != actor:
                raise HTTPException(409, "该内容已归档，未重复添加")
            return receipt(dict(old), True)
        items, ids = entries(c), []
        skipped = 0
        if not restricted:
            for pos, question, answer in candidates(rows):
                if len(ids) >= 12 or len(items) >= 300:
                    partial = True
                    break
                if not 2 <= len(question) <= 54 or not 2 <= len(answer) <= 500:
                    skipped += 1
                    continue
                topic = classify(question + answer)
                if category == "运营办理" or topic == "待分类":
                    topic = category
                if topic == "待分类":
                    topic = "身份与服务"
                key = "faq" + uuid4().hex
                item = dict(id=key, question=question, answer=answer, category=topic, aliases=[],
                            audience="operator" if topic == "运营办理" else "public",
                            source=f"资料 {uid[:8]} · {pos}", link="", follow=[])
                try:
                    validate(item, items)
                except HTTPException:
                    skipped += 1
                    continue
                row = dict(id=key, revision=0, live=None, draft=item, status="pending", reason="", author_id=actor)
                persist(c, row, user, "import")
                items[key] = row
                ids.append(key)
        note = "请逐条核对原文及公开范围" if ids else "未提取到可用问答，请人工整理"
        if restricted:
            note = "检测到可能的内部或个人资料，仅归档，未生成问答"
        if skipped:
            note += f"，跳过 {skipped} 条重复或不符合条件的内容"
        if partial:
            note += "，文件未完整解析"
        encoded = json.dumps(ids)
        execute(c, "INSERT INTO knowledge_files (file_id,digest,author_id,filename,category,original,byte_size,"
                "entry_ids,note,share_status,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (uid, digest, actor, name, category, data, len(data), encoded, note,
                 "private" if shareable else "blocked", datetime.now(UTC).isoformat()))
        write_audit(c, actor_user_id=actor, action="knowledge.archive", resource_type="knowledge_file",
                    resource_id=uid, after={"count": len(ids), "size": len(data)})
        return receipt(dict(file_id=uid, category=category, entry_ids=encoded, note=note), False)


@router.post("/files")
async def upload(request: Request, user=Depends(editor)):
    name = unquote(request.headers.get("X-Knowledge-Filename", ""))
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > LIMIT:
            raise HTTPException(413, "单份资料不能超过 4 MB")
        data.extend(chunk)
    return await run_in_threadpool(archive, bytes(data), name, user)


@router.get("/files")
def files(response: Response, user=Depends(editor)):
    response.headers["Cache-Control"] = "no-store"
    full = review_allowed(user)
    rows = fetch_all("SELECT f.file_id,f.author_id,f.filename,f.category,f.byte_size,f.entry_ids,f.note,f.created_at,"
                     "f.share_status,f.share_revision,f.class_org_unit_id,f.study_year,f.study_month,f.meeting,"
                     "f.material,o.name AS class_name FROM knowledge_files f LEFT JOIN org_units o ON o.id=f.class_org_unit_id "
                     + ("" if full else "WHERE f.author_id=? ") + "ORDER BY f.created_at DESC",
                     () if full else (user["id"],))
    for row in rows:
        row["entry_ids"] = json.loads(row["entry_ids"])
    return {"success": True, "data": rows}


@router.get("/files/{file_id}")
def original(file_id: str, user=Depends(editor)):
    full = review_allowed(user)
    row = fetch_one("SELECT filename,original FROM knowledge_files WHERE file_id=?" +
                    ("" if full else " AND author_id=?"), (file_id,) if full else (file_id, user["id"]))
    if not row:
        raise HTTPException(404, "找不到原件")
    with transaction() as c:
        write_audit(c, actor_user_id=user["id"], action="knowledge.download", resource_type="knowledge_file",
                    resource_id=file_id)
    return Response(row["original"], media_type="application/octet-stream", headers={
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(row["filename"], safe=""),
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


class Listing(Payload):
    class_org_unit_id: str | None = Field(default=None, min_length=1, max_length=128)
    study_year: int = Field(ge=1, le=3)
    study_month: int = Field(ge=1, le=12)
    meeting: Literal["班会", "小组学习会"]
    material: Literal["流程", "PPT", "讲义"]


class Share(Payload):
    revision: int = Field(ge=0)
    action: Literal["submit", "approve", "reject", "withdraw"]
    listing: Listing | None = None


@router.get("/material-classes")
def classes(response: Response, user=Depends(editor)):
    scope = accessible_org_ids(user["id"], "knowledge:edit")
    rows = fetch_all("SELECT id,name FROM org_units WHERE unit_type='CLASS' AND is_active=1 ORDER BY name,id")
    return envelope(response, [row for row in rows if scope is None or row["id"] in scope])


@router.post("/files/{file_id}/share")
def share(file_id: str, body: Share, user=Depends(editor)):
    actor = user["id"]
    reviewer = review_allowed(user)
    scope = accessible_org_ids(actor, "knowledge:edit")
    with transaction() as c:
        lock(c)
        row = execute(c, "SELECT author_id,filename,share_revision,share_status,class_org_unit_id "
                      "FROM knowledge_files WHERE file_id=?", (file_id,)).fetchone()
        if not row or (row["author_id"] != actor and not reviewer):
            raise HTTPException(404, "找不到原件")
        owner = row["author_id"] == actor
        state = row["share_status"]
        if state == "blocked":
            raise HTTPException(422, "此文件仅限归档，请提交可供学长下载的安全版本")
        if row["share_revision"] != body.revision:
            raise HTTPException(409, "资料状态已变化，请刷新")
        if body.action == "submit":
            if not owner:
                raise HTTPException(403, "请由上传人提交")
            if state != "private" or not body.listing:
                raise HTTPException(409, "请先核对资料状态及分类")
            meta = body.listing
            if (meta.material == "PPT") != row["filename"].lower().endswith(".pptx"):
                raise HTTPException(422, "PPT 类别需对应 PPTX 文件，流程与讲义请用 PDF 或 DOCX")
            org = meta.class_org_unit_id
            if org and ((scope is not None and org not in scope) or not execute(
                    c, "SELECT id FROM org_units WHERE unit_type='CLASS' AND is_active=1 AND id=?", (org,)
            ).fetchone()):
                raise HTTPException(403, "班级不存在或无权维护")
            execute(c, "UPDATE knowledge_files SET class_org_unit_id=?,study_year=?,study_month=?,meeting=?,"
                    "material=? WHERE file_id=?", (org, meta.study_year, meta.study_month, meta.meeting,
                                                   meta.material, file_id))
            target = "pending"
        elif body.action == "withdraw":
            if state not in {"pending", "published"}:
                raise HTTPException(409, "资料未上架或送审")
            target = "private"
        else:
            if not reviewer or owner:
                raise HTTPException(403, "需由另一位全局审核员审核资料")
            if state != "pending" or body.listing is not None:
                raise HTTPException(409, "只能审核已送审的版本")
            target = "published" if body.action == "approve" else "private"
        execute(c, "UPDATE knowledge_files SET share_revision=share_revision+1,share_status=? WHERE file_id=?",
                (target, file_id))
        write_audit(c, actor_user_id=actor, action="knowledge.share." + body.action, resource_type="knowledge_file",
                    resource_id=file_id, after={"status": target, "revision": body.revision + 1,
                    "listing": body.listing.model_dump() if body.action == "submit" else None})
    return {"success": True}


def member(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)):
    try:
        return resolve_member_session(_session_token(credentials))["member_id"]
    except WeChatIdentityError as exc:
        raise HTTPException(401, "请重新绑定学长身份") from exc


PUBLISHED = (" FROM knowledge_files f LEFT JOIN org_units o ON o.id=f.class_org_unit_id "
             "WHERE f.share_status='published' AND (f.class_org_unit_id IS NULL OR "
             "(o.unit_type='CLASS' AND o.is_active=1))")


@member_router.get("/materials")
def materials(response: Response, member_id=Depends(member)):
    rows = fetch_all("SELECT f.file_id,o.name AS class_name,f.study_year,f.study_month,f.meeting,f.material,"
                     "f.filename,f.byte_size" + PUBLISHED + " ORDER BY f.study_year,f.study_month,o.name,f.created_at DESC")
    for row in rows:
        row["ext"] = row.pop("filename").rsplit(".", 1)[1].lower()
    return envelope(response, rows)


@member_router.get("/materials/{file_id}")
def download(file_id: str, response: Response, member_id=Depends(member)):
    with transaction() as c:
        row = execute(c, "SELECT f.original" + PUBLISHED + " AND f.file_id=?", (file_id,)).fetchone()
        if not row:
            raise HTTPException(404, "资料不存在或已下架")
        write_audit(c, actor_user_id=None, action="knowledge.material.download", resource_type="knowledge_file",
                    resource_id=file_id, after={"member_id": member_id})
    return envelope(response, {"base64": base64.b64encode(row["original"]).decode("ascii")})
