"""Read-only service guidance. Only verified operators reach this module."""
import json
from pathlib import Path
import re

from .dialog import SENSITIVE

_catalog = json.loads(Path(__file__).with_name("service_knowledge.json").read_text(encoding="utf-8"))
if _catalog["version"] != 1:
    raise ValueError("Unsupported service knowledge version")


def normalize(text):
    q = re.sub(r"[\s，。？！?!：:,.]", "", text)
    return re.sub(r"^(?:小塾|你好|您好|请问一下|请问|我想问一下|请教一下|我想知道|麻烦你|帮我看看|能告诉我|想了解一下)+",
                  "", q).rstrip("啊呀嘛呢")


def conversational(text, catalog):
    """Match only reviewed public wording. Close alternatives are offered, never combined."""
    if len(text) > 120 or SENSITIVE.search(text) or re.search(r"记录明细|我的学分|我的班级|查人|学长的|名单|续费情况", text):
        return None
    def tokens(s):
        s = re.sub(r"能不能|可不可以|一下|怎么|哪里|如何|我|你|请|到底|这个|可以|需要|的|了|吗", "", normalize(s))
        return {s[i:i+2] for i in range(len(s)-1)}
    query = tokens(text)
    ranked = []
    for row in catalog["entries"]:
        if row["audience"] != "public":
            continue
        best = 0
        for phrase in (row["question"], *row["aliases"]):
            words = tokens(phrase)
            same = len(query & words)
            if same >= 2:
                best = max(best, 2 * same / (len(query) + len(words)))
        if best >= .48:
            ranked.append((best, row))
    ranked.sort(key=lambda v: -v[0])
    if ranked and ranked[0][0] >= .70 and (len(ranked) == 1 or ranked[0][0] - ranked[1][0] >= .13):
        row = ranked[0][1]
        return f'{row["answer"]}\n来源 · {row["source"]}'
    if ranked:
        return "你想了解哪一项？\n" + "\n".join(row["question"] for _, row in ranked[:3])


def lookup(text, can_manage, catalog=None):
    q = normalize(text)
    explicit = q.startswith(("知识库", "服务指南"))
    if len(text) > 150 or SENSITIVE.search(text):
        return "请勿发送敏感信息，请简短提问。" if explicit else None
    if explicit:
        q = normalize(q.removeprefix("知识库").removeprefix("服务指南"))
    rows = (catalog or _catalog)["entries"]
    visible = [r for r in rows if r["audience"] == "public"
               or (can_manage and r["audience"] == "operator")]
    categories = dict.fromkeys(r["category"] for r in visible)
    if explicit and not q:
        return "服务指南 · 回复分类名查看常见问题\n" + "、".join(categories)
    if q in categories:
        return q + " · 回复完整问题查看解答\n" + "\n".join(
            r["question"] for r in visible if r["category"] == q)
    matches = []
    for row in rows:
        phrases = [normalize(p) for p in [row["question"], *row["aliases"]]]
        if q in phrases:
            if row not in visible:
                return "当前可见的服务指南中没有这项内容。"
            return f'{row["answer"]}\n来源 · {row["source"]}'
        if explicit and row in visible and any(q in p for p in phrases):
            matches.append(row["question"])
    if explicit:
        if matches:
            return "请回复完整问题查看解答\n" + "\n".join(matches[:5])
        return "当前可见的服务指南中没有这项内容。回复「知识库」查看分类。"
    return None
