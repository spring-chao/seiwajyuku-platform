"""Dedicated signed relay. No staff bearer tokens or chat transcripts."""
from hashlib import sha256
import json
import re
from time import time_ns, monotonic

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


class StaffRelay:
    def __init__(self, key, bot_id, http):
        self.key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(key))
        self.http = http
        self.bot_id = bot_id
        self.choices = {}

    def request(self, uid, action, **fields):
        return self.signed_post(uid, "/api/v1/wecom/staff/relay", action=action, **fields)

    def consult(self, uid, words, previous):
        return self.signed_post(uid, "/api/v1/knowledge/consult", words=words, previous=previous).get("topic")

    def signed_post(self, uid, path, **fields):
        subject = sha256(json.dumps([self.bot_id, uid]).encode()).hexdigest()
        body = dict(subject=subject, stamp=time_ns() // 1000, **fields)
        payload = json.dumps(body, sort_keys=True, separators=(",", ":"))
        signature = self.key.sign(("wecom-staff-v1:" + payload).encode()).hex()
        res = self.http.post(path, json=body, follow_redirects=False,
                             headers={"X-Wecom-Signature": signature})
        res.raise_for_status()
        return res.json()["data"]

    def answer(self, uid, text):
        choice = self.choices.pop(uid, None)
        if text in ("绑定", "绑定企微", "绑定助手", "绑定企微助手", "绑定专职身份"):
            data = self.request(uid, "pair")
            if data["state"] == "bound":
                return "已绑定专职身份。可以直接问「张三学长的电话是多少」。"
            return ("本人配对码（5 分钟有效，请勿转发）\n" + data["code"] +
                    "\n打开小程序首页 → 账号与绑定 → 绑定企微助手，输入配对码。请仅绑定本人账号。")
        if text in ("解绑企微", "解除企微绑定", "解绑助手"):
            self.request(uid, "unlink")
            return "已解除企微助手绑定。"
        if choice and monotonic() < choice[0] and re.fullmatch(r"[1-9]|1[0-9]|20", text):
            name = choice[1]
            data = self.request(uid, "contact", name=name, pick=int(text), selection=choice[2])
        else:
            if not re.search(r"查号|电话|手机(?:号|号码)|联系方式|怎么联系", text):
                return None
            q = re.sub(r"[\s，,？?。！!]", "", text)
            q = re.sub(r"^(?:小塾|你好|麻烦|请问|能不能|能否|可以|帮我|请|给我|发我|找一下|查一下|查下|查查|查号|查|告诉我|我想知道|我想要|怎么联系)+", "", q)
            match = re.fullmatch(r"([\u3400-\u9fff·]{2,12}?)(?:学长)?的?(?:电话|手机号码?|联系方式)"
                                 r"(?:号码|是多少|多少|发我|发给我|给我|呢|吗|呀|一下|是什么|谢谢)*", q)
            if not match and re.search("查号|怎么联系", text):
                match = re.fullmatch(r"([\u3400-\u9fff·]{2,12}?)(?:学长)?", q)
            if not match:
                return "想联系哪位学长？可以直接问「张三学长的电话是多少」。"
            name = match[1]
            data = self.request(uid, "contact", name=name)
        state = data["state"]
        if state == "unbound":
            return "请先在这里发送「绑定」，用小程序确认本人的在岗专职身份。"
        if state == "choose":
            if len(self.choices) >= 1024:
                self.choices.pop(next(iter(self.choices)))
            self.choices[uid] = (monotonic() + 120, name, data["selection"])
            return "有几位同名学长，请在两分钟内回复序号。\n" + "\n".join(
                f"{i}. {label}" for i, label in enumerate(data["choices"], 1))
        if state == "found" and re.fullmatch(r"1[3-9][0-9]{9}", data["phone"]):
            return f"{name}学长的电话\n{data['phone']}\n仅供工作联系，请勿转发。"
        if state == "no_phone":
            return "这位学长暂时没有可用的手机号。"
        return "没有匹配到学长，请核对完整姓名后再问。"
