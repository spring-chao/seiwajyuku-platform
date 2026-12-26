"""Separate read-only Agent and opt-in sandbox operation clients."""
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
from uuid import uuid4

import httpx


CST = timezone(timedelta(hours=8))
PREFIX = "/api/agent/v1"
MEMBER_ROUTES = {
    "summary": "summary",
    "learning": "timeline",
    "renewal": "renewal-context",
    "followup": "followup-context",
}


class Notice(Exception):
    """Only static, operator-safe messages may be returned to the chat."""


class Uncertain(Exception):
    """An operation may have committed. Retain the original decision for a safe retry."""


@dataclass(frozen=True)
class Binding:
    operator: int
    token: str = field(repr=False)


def load_bindings(path: Path, bot_id: str, corp_id: str) -> dict[str, Binding]:
    # Read-only mount from the secret manager, rotated atomically by the operator.
    obj = json.loads(path.read_text(encoding="utf-8-sig"))
    if obj["bot_id"] != bot_id or obj["corp_id"] != corp_id:
        raise ValueError("binding scope mismatch")
    users = {}
    operators = set()
    for row in obj["bindings"]:
        uid, actor, token = row["userid"], row["operator_id"], row["access_token"]
        if (
            not isinstance(uid, str) or not uid.strip() or uid != uid.strip()
            or type(actor) is not int or actor < 1
            or not isinstance(token, str) or not token.strip()
            or uid in users or actor in operators
        ):
            raise ValueError("invalid or duplicate binding")
        users[uid] = Binding(actor, token)
        operators.add(actor)
    if not users:
        raise ValueError("missing bindings")
    return users


class Platform:
    def __init__(self, http: httpx.Client, binding: Binding, client_id: str,
                 client_secret: str, session: str, *, clock=None):
        self.http = http
        self.operator = binding.operator
        self.clock = clock or (lambda: datetime.now(CST))
        self.auth = {"Authorization": f"Bearer {binding.token}"}
        self.agent = {
            "X-Agent-Channel": "wecom",
            "X-Agent-Client-ID": client_id,
            "X-Agent-Client-Secret": client_secret,
            "X-Agent-Session-ID": session,
        }

    def _request(self, path, **kwargs):
        agent = path.startswith(PREFIX + "/")
        headers = {**self.auth, "X-Request-ID": uuid4().hex}
        if agent:
            headers.update(self.agent)
        response = self.http.request(
            "POST" if "json" in kwargs else "GET", path,
            headers=headers, follow_redirects=False, **kwargs
        )
        if response.status_code == 401:
            raise Notice("授权已失效或连接认证失败，请联系管理员重新核验绑定。")
        if response.status_code == 403:
            raise Notice("当前账号无权查看这项数据。")
        response.raise_for_status()
        result = response.json()
        if result["success"] is not True or (agent and result["meta"]["read_only"] is not True):
            raise ValueError("invalid response")
        return result["data"]

    def verify(self):
        user = self._request("/api/v1/me")
        if user["id"] != self.operator:
            raise Notice("账号与绑定不符，已停止查询，请联系管理员。")
        permissions = user.get("permissions")
        self.can_archive = isinstance(permissions, list) and "knowledge:edit" in permissions
        return isinstance(permissions, list) and "followups:manage" in permissions

    def knowledge(self):
        data = self._request("/api/v1/knowledge/operator")
        if data.get("version") != 1 or not isinstance(data.get("entries"), list):
            raise Notice("知识库版本不兼容，请稍后重试。")
        return data

    def feedback(self, question):
        response = self.http.post("/api/v1/knowledge/feedback/operator", headers=self.auth,
                                  json={"question": question}, follow_redirects=False)
        if response.status_code != 200 or response.json().get("success") is not True:
            raise Notice("反馈未核实，请检查权限并去除个人信息。")
        return "已向运营人员反馈通用问题。"

    def action(self, secret, stage, payload):
        if not secret or stage not in ("prepare", "commit", "cancel"):
            raise Notice("未启用业务办理。")
        headers = {**self.auth, **self.agent, "X-Request-ID": uuid4().hex,
                   "X-WeCom-Action-Secret": secret}
        try:
            response = self.http.post(f"/api/wecom/v1/actions/{stage}", headers=headers,
                                      follow_redirects=False, json=payload)
            if response.status_code == 409:
                reason = response.json().get("detail")
                raise Notice({
                    "task": "没有唯一可记录的进行中任务。请先创建个人任务，或在指令末尾注明「任务#编号」。",
                    "assignee": "未找到唯一的其他负责人，请核对姓名和服务范围。",
                    "time": "时间已过，请指定未来的时间。",
                    "decided": "此确认已经处理，请在平台核对结果。",
                    "duplicate": "刚刚已办理相同事项，请核对平台记录。本次未重复保存。",
                }.get(reason, "任务或人员信息已变化，请重新发起。"))
            if response.status_code in (400, 401, 403, 404, 422):
                raise Notice("办理未通过，请核对授权、任务状态和确认有效期。")
            response.raise_for_status()
            result = response.json()
            if result["success"] is not True:
                raise ValueError()
            return result["data"]
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            if stage != "prepare":
                raise Uncertain() from exc
            raise Notice("暂时无法生成预览，请稍后再试。") from None

    def find(self, name):
        return self._request(PREFIX + "/members/match", json={"name": name, "limit": 50})

    def member(self, intent, member_id):
        params = {}
        if intent == "renewal":
            params["year"] = self.clock().astimezone(CST).year
        if intent == "learning":
            params["limit"] = 200
        return self._request(
            f"{PREFIX}/members/{int(member_id)}/{MEMBER_ROUTES[intent]}", params=params
        )

    def today(self):
        return self._request(
            PREFIX + "/today-actions", params={"as_of": self.clock().astimezone(CST).date().isoformat()}
        )
