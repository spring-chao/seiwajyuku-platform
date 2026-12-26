"""Private source files and extractive review proposals for the knowledge center."""
from datetime import datetime, UTC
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
from starlette.concurrency import run_in_threadpool

from app.api.auth import require_permission
from app.api.knowledge import entries, lock, persist, review_allowed, safe, validate
from app.db import execute, fetch_all, fetch_one, transaction
from app.services.audit import write_audit

router = APIRouter(prefix="/api/v1/knowledge/files", tags=["knowledge"])
editor = require_permission("knowledge:edit")
LIMIT = 4 * 1024 * 1024
READER = Path(__file__).parents[1] / "services" / "knowledge_reader.py"
PRIVATE = re.compile(r"内部|保密|员工|学员名单|员工名单|员工通讯录|薪酬|身份证|银行|联系方式|住址|备注|机密|仅供|通讯录|手机号")
TOPICS = [("运营办理", r"跟进|运营办理|回访|服务邀请|工作人员操作"),
          ("报名与签到", r"报名|签到|空巴|活动"),
          ("入塾申请", r"入塾|加入守则|申请表|缴费"),
          ("学习与学分", r"学习|学分|课程|读书|检视"),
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
    if not data or ext not in {"txt", "md", "docx", "pdf"} or "." not in name:
        raise HTTPException(422, "请选择非空的 DOCX、PDF、TXT 或 Markdown 文档")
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
                "entry_ids,note,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (uid, digest, actor, name, category, data, len(data), encoded, note, datetime.now(UTC).isoformat()))
        write_audit(c, actor_user_id=actor, action="knowledge.archive", resource_type="knowledge_file",
                    resource_id=uid, after={"count": len(ids), "size": len(data)})
        return receipt(dict(file_id=uid, category=category, entry_ids=encoded, note=note), False)


@router.post("")
async def upload(request: Request, user=Depends(editor)):
    name = unquote(request.headers.get("X-Knowledge-Filename", ""))
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > LIMIT:
            raise HTTPException(413, "单份资料不能超过 4 MB")
        data.extend(chunk)
    return await run_in_threadpool(archive, bytes(data), name, user)


@router.get("")
def files(response: Response, user=Depends(editor)):
    response.headers["Cache-Control"] = "no-store"
    full = review_allowed(user)
    rows = fetch_all("SELECT file_id,filename,category,byte_size,entry_ids,note,created_at FROM knowledge_files "
                     + ("" if full else "WHERE author_id=? ") + "ORDER BY created_at DESC",
                     () if full else (user["id"],))
    for row in rows:
        row["entry_ids"] = json.loads(row["entry_ids"])
    return {"success": True, "data": rows}


@router.get("/{file_id}")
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
