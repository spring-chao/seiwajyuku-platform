"""Read-only service guidance. Only verified operators reach this module."""
import json
from pathlib import Path
import re

from .dialog import SENSITIVE

_catalog = json.loads(Path(__file__).with_name("service_knowledge.json").read_text(encoding="utf-8"))
if _catalog["version"] != 1:
    raise ValueError("Unsupported service knowledge version")


def normalize(text):
    return re.sub(r"^(?:小塾)?(?:请问一下|请问|我想问一下|请教一下|我想知道)?", "",
                  re.sub(r"[\s，。？！?!：:,.]", "", text))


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
