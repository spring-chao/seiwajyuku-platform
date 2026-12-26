"""Download only callback attachments from explicitly configured HTTPS hosts."""
import asyncio
from email.message import Message
import re
from urllib.parse import quote

import httpx

from .platform import Notice, Platform, load_bindings

LIMIT = 4 * 1024 * 1024


async def attachment(file, hosts):
    from aibot.crypto_utils import decrypt_file
    url = httpx.URL(file.get("url", ""))
    if (url.scheme != "https" or not url.host or url.host not in hosts or url.userinfo
            or url.port not in (443, None) or url.fragment or not file.get("aeskey")):
        raise Notice("文件来源未核验，请改用管理中心上传。")
    async with httpx.AsyncClient(timeout=10, trust_env=False, follow_redirects=False) as http:
        async with http.stream("GET", url, headers={"Accept-Encoding": "identity"}) as resp:
            resp.raise_for_status()
            buf = bytearray()
            async for block in resp.aiter_raw():
                if len(buf) + len(block) > LIMIT + 64:
                    raise Notice("单份文件不能超过 4 MB。")
                buf.extend(block)
            info = Message()
            info["Content-Disposition"] = resp.headers.get("Content-Disposition", "")
            name = info.get_filename() or file.get("filename", "")
    data = decrypt_file(bytes(buf), file["aeskey"])
    if not data or len(data) > LIMIT or not re.search(r"\.(?:pptx|docx|pdf|txt|md)$", name, re.I):
        raise Notice("请发送不超过 4 MB、带文件名的 PPTX、DOCX、PDF、TXT 或 Markdown 文件。")
    return name, data


async def receive(worker, uid, file):
    def binding():
        return load_bindings(worker.path, worker.bot_id, worker.corp_id).get(uid)

    try:
        owner = binding()
        if not owner:
            return "请先绑定运营账号。"
        api = Platform(worker.http, owner, worker.client_id, worker.secret, "archive")
        await asyncio.to_thread(api.verify)
        if not api.can_archive:
            return "当前账号没有知识库编辑权限。"
        name, data = await asyncio.wait_for(attachment(file, worker.file_hosts), 18)
        if binding() != owner:
            return "账号已变化，未提交文件。"
        res = await asyncio.to_thread(
            worker.http.post, "/api/v1/knowledge/files", content=data, timeout=24, follow_redirects=False,
            headers={**api.auth, "Content-Type": "application/octet-stream", "X-Knowledge-Filename": quote(name, safe="")})
        if binding() != owner:
            return "账号已变化，请在管理中心核对结果。"
        if res.status_code == 409:
            return "文件内容已归档，没有重复添加。"
        if res.status_code in (413, 422):
            return "无法归档，请检查文件大小、名称、格式和内容。"
        res.raise_for_status()
        row = res.json()["data"]
        state = "已归档过，未重复添加" if row["duplicate"] else "已归档"
        return (f'{state} · {row["category"]} · 编号 {row["file_id"][:8]}\n'
                f'关联 {row["count"]} 条问答。{row["note"]}。请在知识库管理中心核对，审核通过后生效。')
    except Notice as exc:
        return str(exc)
    except Exception:
        return "未能核实归档结果，请到管理中心查看。重复发送相同文件会自动查重。"
