"""On-device term selection and public enrollment replies for private chats."""
from base64 import b64decode
from hashlib import md5
import re
from time import monotonic

import httpx

from .dialog import SENSITIVE


class ApplicationCode(str):
    def __new__(cls, text, image):
        obj = super().__new__(cls, text)
        data = b64decode(image, validate=True)
        if len(data) > 2_000_000 or not data.startswith((b"\xff\xd8\xff", b"\x89PNG")):
            raise ValueError("invalid application code")
        obj.items = [{"msgtype": "image", "image": {"base64": image,
                      "md5": md5(data, usedforsecurity=False).hexdigest()}}]
        return obj


def enrollment(worker, text, topic, prior):
    res = worker.http.get("/api/v1/knowledge/enrollment", follow_redirects=False)
    res.raise_for_status()
    data = res.json()["data"]
    options = data["options"]
    selected = [r for r in options if r["name"].removesuffix("塾") in text]
    if not selected and prior and not re.search("全部|其他塾|各塾|哪些塾", text):
        selected = [r for r in options if r["id"] == prior]
    chosen = selected[0] if len(selected) == 1 else {}
    target = chosen.get("id")
    if topic == "applyCode":
        if not data["available"]:
            return "公开入塾申请入口暂未开放，请联系拟加入的塾。", target
        try:
            code = worker.http.get("/api/v1/knowledge/enrollment/code", follow_redirects=False, timeout=18)
            code.raise_for_status()
            hint = "请选择" + chosen["name"] + "。" if chosen else "请选择拟加入的塾。"
            return ApplicationCode("这是通用入塾申请码，请用微信识别后填写。" + hint,
                                   code.json()["data"]["image"]), target
        except (httpx.HTTPError, ValueError, TypeError, KeyError):
            return "暂时无法获取码图。请在小程序「问小塾」发「申请码」，点「直接填写入塾申请」。", target
    lines = []
    for row in selected or options:
        amount = row["price"] if "续费" not in text or row["renewal"] else None
        kind = "入塾费和续费" if row["renewal"] else "入塾费"
        lines.append(row["name"] + " · " + kind + " " + (amount or "请向该塾核实"))
    if not lines:
        return "暂时无法核实入塾费用。", None
    return ("\n".join(lines) + "\n来源 · 各塾当期缴费说明" +
            ("\n要报名，直接回复「发我申请码」。" if data["available"] else "")), target


def consult(worker, uid, text, catalog):
    last, target, expires = worker.dialogs.pop(uid, ("", None, 0))
    if expires < monotonic():
        last, target = "", None
    if SENSITIVE.search(text.replace('入塾金额', '入塾费用').replace('缴费金额', '缴费费用')) or len(text) > 120 or re.search(
            "我的学分|我的班级|我的学习记录|查人|电话|通讯录|名单|查号|办理任务|手机号|联系方式|个人记录", text):
        return
    rows = {r["id"]: r for r in catalog["entries"] if r["audience"] == "public"}
    if any(text == r["question"] or text in r["aliases"] for k, r in rows.items() if k.startswith("faq")):
        return
    terms = catalog.get("terms") or []
    words = re.findall("|".join(map(re.escape, terms)), text)[:24] if terms else []
    topic = None
    if words and worker.relay:
        try:
            topic = worker.relay.consult(uid, words, last)
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            pass
    related = last in ("price", "applyCode", "join", "fees", "eligible", "joinMaterials", "target")
    if re.search(r"申请码|入塾码|入塾二维码|入塾申请表|入塾链接|申请链接|入塾入口|申请入口|入塾.*发.*码", text) or (
            related and re.fullmatch(r"(那|再)?(发|给|要|来|拿|求|申请|怎么).{0,6}(码|链接|入口|表格)(呢|吧|吗|？)?", text)):
        topic = "applyCode"
    elif re.search(r"退费|退款|发票|转账|银行|缴费说明", text):
        topic = "fees"
    elif related and re.fullmatch(r"(那)?[\u3400-\u9fff]{2,6}塾[呢？?。]*", text):
        topic = "applyCode" if last == "applyCode" else "price"
    elif re.search(r"空巴|聚餐|活动|课程|停车|交通|餐费|酒店", text):
        if topic in ("applyCode", "price"):
            return
    elif re.search(r"入塾金额|缴费金额|学费|会费|年费|入塾费|续费|学员费|费用|价格|收费|多少钱|多钱|贵不贵|要交多少|要花多少|多少元|免费", text):
        topic = "price"
    elif topic == "applyCode" and not re.search("码|入口|链接|申请表|表单", text):
        return
    if topic in ("price", "applyCode"):
        reply, target = enrollment(worker, text, topic, target)
    elif topic in rows:
        row = rows[topic]
        reply = f'{row["answer"]}\n来源 · {row["source"]}'
        target = None
    else:
        return
    if len(worker.dialogs) >= 2048:
        worker.dialogs.pop(next(iter(worker.dialogs)))
    worker.dialogs[uid] = (topic, target, monotonic()+600)
    return reply
