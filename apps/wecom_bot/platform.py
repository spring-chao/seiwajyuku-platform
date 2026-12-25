"""Only the existing authenticated REST surface is available to the worker."""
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
                 client_secret: str, session: str):
        self.http = http
        self.operator = binding.operator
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
        if self._request("/api/v1/me")["id"] != self.operator:
            raise Notice("账号与绑定不符，已停止查询，请联系管理员。")

    def find(self, name):
        return self._request(PREFIX + "/members/match", json={"name": name, "limit": 50})

    def member(self, intent, member_id):
        params = {}
        if intent == "renewal":
            params["year"] = datetime.now(CST).year
        if intent == "learning":
            params["limit"] = 200
        return self._request(
            f"{PREFIX}/members/{int(member_id)}/{MEMBER_ROUTES[intent]}", params=params
        )

    def today(self):
        return self._request(
            PREFIX + "/today-actions", params={"as_of": datetime.now(CST).date().isoformat()}
        )
