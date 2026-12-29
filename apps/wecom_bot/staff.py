"""Dedicated signed relay. No staff bearer tokens or chat transcripts."""
from hashlib import sha256
import json
import re
from time import time_ns, monotonic

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def business_question(text):
    q = re.sub(r"[\s，,。！!？?]", "", text)
    if re.search(r"电话|查号|手机|联系方式|怎么联系|下载|祝福|贺卡|文案|祝贺|发送|提醒", q):
        return None
    if q in ("业务查询", "查询帮助", "运营统计"):
        return "业务查询"
    if (re.search(r"生日|寿星|在册|在籍", q)
            or re.search(r"(?:班|组|分中心|指导团|塾).*(?:多少人|几人|几位|几名|多少位|人数|多少学员|多少学长)", q)
            or (re.search(r"入塾申请|待初审|待收款|跟进任务|回访任务", q)
                and re.search(r"统计|情况|多少|有几", q))):
        return "业务查询 " + q.removeprefix("业务查询")
    return None


class StaffRelay:
    def __init__(self, key, bot_id, http, *, operations=False):
        self.key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(key))
        self.http = http
        self.bot_id = bot_id
        self.choices = {}
        self.operations = operations
        self.pending = {}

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
                             timeout=60 if fields.get('action') == 'staff_operation' else self.http.timeout,
                             headers={"X-Wecom-Signature": signature})
        res.raise_for_status()
        return res.json()["data"]

    def operation(self, uid, text):
        pending = self.pending.pop(uid, None)
        fields = {}
        status = re.fullmatch(
            r"(?:请问|帮我查一下|我)?(?:企微|企业微信)?(?:绑定成功了吗|绑定好了吗|绑定了吗|已绑定吗|是否已绑定|绑定状态|查看绑定状态)[?？。!！]*",
            text,
        )
        if status:
            # Help requires a live bound employee, but has no business permission
            # prerequisite. Do not renew or consume a user's pending pairing code.
            text = "办理帮助"
        query = business_question(text)
        decision = re.fullmatch(r"(确认|取消)(?:办理)?\s*([0-9]{6})?", text)
        if decision:
            if not pending or pending[0] <= monotonic():
                return "没有有效预览，请重新发起。"
            if decision[1] == "确认" and decision[2] != pending[2]:
                return "确认码不匹配，未执行。请重新发起。"
            text = decision[1] + "办理"
            fields = {"proof": pending[1], "code": pending[2]}
        elif query:
            text = query
        elif not (text in ("自动初审入塾申请", "办理帮助", "测试通知")
                  or re.search(r"调到|调整到|转到|调至|转入|调整为|改到|(?:回访|跟进)(?:时间)?改为|(?:点|:\d\d|：\d\d)\s*(?:回访|跟进)|(?:创建|安排)(?:回访|跟进)任务|记录.*(?:接通|改约)", text)):
            return None
        self.choices.pop(uid, None)
        if len(text) > 120 or re.search(r"1[3-9]\d{9}|密码|验证码|身份证", text):
            return "请用姓名或学员ID办理，勿发送敏感资料。"
        try:
            data = self.signed_post(uid, "/api/v1/wecom/staff/operations", action="staff_operation",
                                    text=text, **fields)
        except httpx.HTTPStatusError as exc:
            if query and exc.response.status_code == 403:
                return "请发送「绑定成功了吗」核验专职身份。已绑定时，请核对该业务的查询权限。"
            if query:
                return "暂时无法读取业务数据，请稍后重试。"
            if exc.response.status_code == 403 and (status or text == "测试通知"):
                return ("未能核验专职身份。请私聊发送「绑定」，按提示在小程序首页底部「账号与绑定 → 绑定企微助手」"
                        "完成配对后再试。若已绑定，请核对小程序是否显示「工作人员」。")
            if exc.response.status_code in (401, 403):
                return "请核对企微绑定、在岗状态和操作权限。"
            return "未能确认办理结果，请先在运营平台核对。"
        except httpx.HTTPError:
            if query:
                return "暂时无法读取业务数据，请稍后重试。"
            return "未能确认办理结果，请先在运营平台核对。"
        if status:
            return "已绑定企微助手，专职身份核验通过。可以发送「办理帮助」查看可用操作。"
        if "proof" in data:
            if len(self.pending) >= 1024:
                self.pending.pop(next(iter(self.pending)))
            self.pending[uid] = (monotonic() + 300, data["proof"], data["code"])
            return data["text"] + "\n5分钟内回复「确认 " + data["code"] + "」，或回复「取消」。"
        return data["text"]

    def answer(self, uid, text):
        if self.operations:
            reply = self.operation(uid, text)
            if reply is not None:
                return reply
        choice = self.choices.pop(uid, None)
        pairing = re.sub(r"[\s，,。！!？?]", "", text)
        if pairing in ("绑定", "绑定企微", "绑定助手", "绑定企微助手", "绑定专职身份") or re.fullmatch(
            r"(?:你好|小塾)?(?:请问|请|帮我|麻烦)?(?:给我|发我|发给我|给我发|我要|我想要)?"
            r"(?:如何|怎么|在哪|在哪里)?(?:重新)?(?:获取|生成|申请|领取|发送|发)?(?:一下|一个)?"
            r"(?:企微|企业微信)?(?:12位|十二位)?(?:配对码|绑定码)(?:怎么获取|如何获取|在哪里|在哪|怎么拿|怎么获得|发我|给我)?",
            pairing,
        ):
            data = self.request(uid, "pair")
            if data["state"] == "bound":
                return "已绑定专职身份，无需配对码。可以发送「测试通知」验证。"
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
