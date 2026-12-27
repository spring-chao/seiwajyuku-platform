"""Authenticated Xiaoshu tools. Public model vocabulary and private metrics never mix."""
import os
import re
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from app.api.assistant import MODEL, reserve
from app.api.auth import current_user, require_permission
from app.api.knowledge import envelope
from app.services.plans import operations_snapshot

router = APIRouter(prefix="/api/v1/knowledge", tags=["knowledge"])

# Server-defined public concepts. No free text, retrieved documents, identities or metrics.
CONCEPTS = frozenset("""PDCA OKR KPI SWOT SMART 5S 5W2H BSC
阿米巴经营 京瓷哲学 经营十二条 六项精进 单位时间核算 经营哲学 利他思维
敬天爱人 付出不亚于任何人的努力 人生方程式 全员经营 经营管理 精益管理
企业文化 企业经营 企业管理 目标管理 绩效管理 时间管理 项目管理 战略管理
经营计划 人才培养 领导力 组织管理 团队管理 团队建设 复盘 经营分析
市场营销 客户管理 用户运营 活动策划 活动复盘 志愿者管理 知识管理
班会主持 会议纪要 小组学习 读书会 讨论提纲 行动计划 沟通技巧
人工智能 大语言模型 智能体 知识库 检索增强生成 数字化转型""".split())
TASKS = {"explain": "通俗解释概念和用途", "example": "给一个虚构的小案例",
         "plan": "列出可操作的步骤和检查方法", "outline": "写一份可直接使用的通用讨论提纲"}
STYLES = {"brief": "先给出结论，不超过120字", "detail": "分点说明，最多350字"}


class Explain(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    topic: str = Field(min_length=2, max_length=30, repr=False)
    task: Literal["explain", "example", "plan", "outline"] = "explain"
    style: Literal["brief", "detail"] = "brief"


@router.post("/explain")
def explain(body: Explain, response: Response, user: dict = Depends(current_user)):
    if body.topic not in CONCEPTS:
        raise HTTPException(422, "请选择公开学习主题")
    env = os.getenv("CLOUDBASE_AI_ENV_ID", "")
    key = os.getenv("CLOUDBASE_AI_API_KEY")
    if not key or not re.fullmatch("[a-z0-9-]{3,100}", env) or os.getenv("BIRTHDAY_AI_MODEL") != MODEL:
        raise HTTPException(503, "当前套餐模型暂不可用")
    if not reserve("admin", None):
        raise HTTPException(429, "本轮模型试用次数已用完")
    try:
        result = httpx.post(
            f"https://{env}.api.tcloudbasegateway.com/v1/ai/cloudbase/chat/completions",
            headers={"Authorization": f"Bearer {key}"}, follow_redirects=False,
            json={"model": MODEL, "max_tokens": 800, "thinking": {"type": "disabled"},
                  "messages": [
                      {"role": "system", "content": "你是小塾，帮助成人学习经营管理。使用中文纯文本。"
                       "不虚构出处，不涉及个人姓名或联系方式，不声称联网、读取内部数据或已执行操作。"},
                      {"role": "user", "content": "主题为" + body.topic + "。"
                       + TASKS[body.task] + "。" + STYLES[body.style] + "。"}]},
            timeout=httpx.Timeout(16, connect=3))
        result.raise_for_status()
        choice = result.json()["choices"][0]
        text = choice["message"]["content"].strip()
        if (choice["finish_reason"] != "stop" or not 1 <= len(text) <= 1600
                or re.search(r"https?://|(?:\d[\s-]*){7}|[\w.-]+@", text, re.I)):
            raise ValueError("invalid reply")
    except (httpx.HTTPError, IndexError, KeyError, AttributeError, ValueError, TypeError):
        raise HTTPException(503, "暂时没有可用的模型回答") from None
    return envelope(response, {"answer": text})


@router.get("/operations-brief")
def operations_brief(response: Response, year: int = Query(ge=2020, le=2100),
                     month: int = Query(ge=1, le=12),
                     user: dict = Depends(require_permission("plans:read"))):
    """Project only counters, using the same scope and definitions as the dashboard."""
    data = operations_snapshot(user_id=user["id"], year=year, month=month)
    quality = data["data_quality"]
    return envelope(response, {
        "year": year, "month": month,
        "new_members": data["summary"]["new_member_count"],
        "issues": {k: quality[k] for k in (
            "missing_join_date_count", "unscheduled_class_count", "unlinked_class_meeting_count",
            "duplicate_class_node_count", "invalid_direct_root_class_count")},
    })
