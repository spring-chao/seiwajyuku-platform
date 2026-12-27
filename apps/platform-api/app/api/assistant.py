"""Public enrollment answers and bounded, de-identified model routing."""
import base64
from hashlib import sha256
import json
import os
import re
from threading import Lock
from time import monotonic

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Response
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, ConfigDict, Field

from app.api.auth import bearer
from app.api.knowledge import BASE, entries, envelope, lock
from app.api.wechat import _session_token
from app.api.wecom_contact import check_signature
from app.core.settings import get_settings
from app.db import execute, fetch_one, transaction
from app.services.attendance_entry_codes import wechat_code
from app.services.audit import write_audit
from app.services.enrollment import _managed_enrollment_scene, _public_shuku_profile, _target_shuku_options
from app.services.wechat_identity import (WeChatIdentityError, WeChatProviderError,
                                          exchange_wechat_code, resolve_wechat_session)

router = APIRouter(prefix="/api/v1/knowledge", tags=["knowledge"])
MODEL = "deepseek-v4.1-flash"
RESERVATION = "knowledge.ai.pilot.v1"
LIMIT = 96  # Four approved offline expansions already consumed from the first 100.
# Deliberately finite. Neither user-defined aliases nor chat strings enter the model.
TERMS = """入塾 入学 加入 进塾 入会 学费 费用 会费 多少钱 收费 缴费 报价 价钱 价格 多钱 花费 交钱
花多少 交多少 多少 交费 缴纳 付款 每年 一年 续费 退费 退款 免费 标准 规则 怎么 如何 哪些 哪个 哪儿
哪里 何时 为什么 是什么 什么时候 可以 能否 不能 是否 有什么 区别 需要 必须 要不要 什么 多少次 多久 怎么办
申请码 报名码 二维码 申请 入塾码 小程序码 入口 链接 发给 发我 给我 发下 发个 来个 发一下 扫码 打开
申请表 表格 表单 条件 资格 对象 材料 资料 准备 携带 流程 手续 步骤 选塾 选择 提交 确认 灰色 点不了
成功 失败 正式 审核 通过 生效 报名 活动 课程 签到 签上 没签上 没签 忘签 补签 漏签 迟到 扫不了
忘了 没有 没能 没成功 不行 不会 不到 不对 看不到 无法 不显示 没显示 现场 嘉宾 客人 来宾 朋友 场次 分场
次数 参与 参加 次数 空巴 聚餐 晚餐 吃饭 订餐 意向 补填 单独 学习会 班会 学习 新人 新学长 过渡
安排 计划 周期 学分 积分 计算 怎么算 累计 获取 获得 增加 学年 学习日 到账 记上 加上 漏记 补录 补入
小数 负数 冲销 负分 记录 区分 绑定 解绑 身份 验证 登录 关联 更换 解除 换微信 视频 回放 课件
资源 教材 观看 下载 班组委 培训 教学目标 目标 自评 修改 更新 志工 志愿者 服务 登记 发广告 广告
学长群 群里 分享 宣传 重新 如果 以后 之后 之前 结束 还能 还要 一样 这个 那个 那么 接下来 下一步
不想 不用 不用吗 不可以 办理 想要 查询 查看 找到 还有 可以吗""".split()
TERMS = sorted(set(TERMS), key=lambda x: (-len(x), x))
TITLES = {k: v["question"] for k, v in BASE.items() if v["audience"] == "public"}
TITLES.update(price="查询入塾或续费金额、是否收费", applyCode="索取入塾申请码、表单或链接")
CHAPTER = re.compile(r"^[\u3400-\u9fff·]{2,18}塾$")


def general_link():
    return fetch_one("SELECT id,token_hash FROM member_enrollment_links WHERE status='ACTIVE' "
                     "AND target_shuku_org_unit_id IS NULL ORDER BY id DESC LIMIT 1")


@router.get("/enrollment")
def enrollment(response: Response):
    options = []
    for target in _target_shuku_options():
        if not CHAPTER.fullmatch(target["name"]):
            continue
        profile = _public_shuku_profile(target["id"])
        amount = str(profile.get("fee_amount") or "")
        unit = profile.get("fee_unit") or ""
        valid = (profile["status"] == "READY" and "ENROLLMENT" in profile["fee_applies_to"]
                 and re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,2})?", amount)
                 and re.fullmatch(r"元(?:[/／每](?:人|位|学员|年|年度|学年|期|次)){0,3}", unit))
        options.append({"id": target["id"], "name": target["name"],
                        "price": amount + unit if valid else None,
                        "renewal": bool(valid and "RENEWAL" in profile["fee_applies_to"])})
    return envelope(response, {"options": options, "available": bool(general_link())})


_image_lock = Lock()
_image_cache = {}


@router.get("/enrollment/code")
def code(response: Response):
    # Only the already-public general portal, never a target-specific or admin link.
    # Check revocation before and after the network call, including on cache hits.
    with _image_lock:
        link = general_link()
        if not link:
            raise HTTPException(404, "公开申请入口暂未开放")
        scene = _managed_enrollment_scene(link)
        if _image_cache.get("scene") != scene or _image_cache["until"] <= monotonic():
            _image_cache.update(scene=scene, until=monotonic()+60, image=None)
            try:
                image, mime = wechat_code(scene, "release", page=get_settings().wechat_miniprogram_page)
                if (mime, image[:3]) not in (("image/png", b"\x89PN"), ("image/jpeg", b"\xff\xd8\xff")):
                    raise ValueError()
                _image_cache.update(image=base64.b64encode(image).decode("ascii"),
                                    mime=mime, until=monotonic()+1800)
            except Exception:
                raise HTTPException(503, "暂时无法取得申请码") from None
        if not _image_cache["image"] or general_link() != link:
            raise HTTPException(503, "申请入口暂不可用")
        return envelope(response, {"image": _image_cache["image"], "mime": _image_cache["mime"]})


class Consult(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    words: list[str] = Field(min_length=1, max_length=24)
    previous: str = Field(default="", max_length=32)
    wx_login_code: str | None = Field(default=None, min_length=1, max_length=512, repr=False)
    subject: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")
    stamp: int | None = Field(default=None, gt=0)


def reserve(channel, fingerprint):
    # Use the existing DB lock and append-only audit. Commit before sending,
    # including on timeout, so restarts or concurrent replicas cannot overspend.
    with transaction() as c:
        lock(c)
        row = execute(c, "SELECT COUNT(*) AS used, COUNT(CASE WHEN request_id=? THEN 1 END) AS repeated "
                      "FROM audit_logs WHERE action=?", (fingerprint, RESERVATION)).fetchone()
        if row["used"] >= LIMIT or row["repeated"]:
            return False
        write_audit(c, actor_user_id=None, action=RESERVATION, resource_type=channel,
                    result="RESERVED", request_id=fingerprint)
        return True


def classify(body, channel, fingerprint):
    env = os.getenv("CLOUDBASE_AI_ENV_ID", "")
    key = os.getenv("CLOUDBASE_AI_API_KEY", "")
    if (not key or not re.fullmatch(r"[a-z0-9-]{3,100}", env)
            or os.getenv("BIRTHDAY_AI_MODEL") != MODEL):
        return None
    if not reserve(channel, fingerprint):
        return None
    prompt = ("你是学长服务助手。根据本轮通用词和上一话题理解口语、追问和省略。"
              "只输出最合适的一个英文话题编号，无法判断就输出 unknown。区分费用金额、退费说明、"
              "索要申请码和申请流程。不要输出任何其他文字。话题如下：" +
              json.dumps(TITLES, ensure_ascii=False))
    try:
        res = httpx.post(f"https://{env}.api.tcloudbasegateway.com/v1/ai/cloudbase/chat/completions",
                         headers={"Authorization": f"Bearer {key}"}, follow_redirects=False,
                         json={"model": MODEL, "max_tokens": 32, "thinking": {"type": "disabled"},
                               "messages": [{"role": "system", "content": prompt},
                                            {"role": "user", "content": json.dumps({
                                                "上一话题": body.previous, "本轮通用词": body.words
                                            }, ensure_ascii=False)}]}, timeout=httpx.Timeout(6, connect=2))
        res.raise_for_status()
        choice = res.json()["choices"][0]
        topic = choice["message"]["content"].strip()
        if choice.get("finish_reason") == "stop" and topic in TITLES:
            return topic
    except (httpx.HTTPError, IndexError, KeyError, AttributeError, ValueError, TypeError):
        pass
    return None


@router.post("/consult")
def consult(body: Consult, response: Response, credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
            x_wecom_signature: str | None = Header(default=None)):
    if any(w not in TERMS for w in body.words) or (body.previous and body.previous not in TITLES):
        raise HTTPException(422, "仅支持通用服务话题")
    if body.subject and body.stamp:
        check_signature(body, x_wecom_signature)
        channel = "wecom"
        fingerprint = sha256(x_wecom_signature.lower().encode()).hexdigest()
    elif body.wx_login_code and not credentials:
        # Verify the mini-program client without creating any platform binding.
        if not get_settings().wechat_member_binding_enabled:
            raise HTTPException(403, "微信身份服务暂不可用")
        try:
            exchange_wechat_code(body.wx_login_code)
        except WeChatProviderError:
            raise HTTPException(401, "请重新登录") from None
        channel, fingerprint = "mini", None
    else:
        try:
            resolve_wechat_session(_session_token(credentials))
        except WeChatIdentityError:
            raise HTTPException(401, "请重新登录") from None
        channel, fingerprint = "mini", None
    topic = classify(body, channel, fingerprint)
    if topic in BASE:
        with transaction() as c:
            live = entries(c)[topic]["live"]
        if not live or live["audience"] != "public":
            topic = None
    return envelope(response, {"topic": topic})
