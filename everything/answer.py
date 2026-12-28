"""Evidence-first answers. The offline path only quotes records and their explicit links."""

from __future__ import annotations

import re
from collections.abc import Iterable

from .generator import generate
from .retrieval import (
    QUESTION_SOURCE,
    RELATIONS,
    SPEAKERS,
    TYPES,
    overview,
    overview_filter,
    recall,
    select_records,
)

MEMORIZE = re.compile(
    r"^(?:请|帮我|请帮我)?(?:记住|记一下|记下|存一下|记录一下)[，,:：\s]*(.+)$", re.DOTALL
)


def excerpt(record, size=86) -> str:
    raw = re.sub(r"\s+", " ", record.get("excerpt") or record["text"]).strip()
    if len(raw) <= size:
        return raw
    return raw[:size].rstrip() + "…"


def _public(rows: Iterable[dict]) -> list[dict]:
    # Hit snippets link to the full source via id. Old versions are available on demand only.
    result = []
    for row in rows:
        item = {k: v for k, v in row.items() if k not in {"history", "external_id", "text"}}
        if origin := item.get("conversation"):
            item["conversation"] = {
                k: v
                for k, v in origin.items()
                if k != "thread_id" and (k != "quote" or row["version"] == 1)
            }
        result.append({**item, "text": excerpt(row, 500)})
    return result


def _summary(memory, result, scope):
    recent = overview(memory, scope)
    result["memory_layers"], _ = recall(memory, result["query"], roots=recent)
    result["mode"] = "近期摘要"
    result["evidence"] = _public(recent)
    lines = [f"{r['来源']} · {r['内容'][:86]}" for r in result["memory_layers"]]
    result["answer"] = "\n".join(lines) if lines else "还没有能归纳的个人记录。"
    result["next_step"] = "可以打开原始记录，补上最近的进展。" if recent else ""


def _linked(result):
    positive, negative, unknown = (result[k] for k in RELATIONS)
    if positive and negative:
        lead = "现有结果不一致，还不能确认这个判断。"
        result["next_step"] = "找两次条件相近的机会，分别按原计划和新方法尝试，再比较结果。"
    elif negative:
        lead = "现有记录里有反例，这个判断需要再核对。"
        result["next_step"] = "先核对这次与预期不符的条件，再决定要不要继续。"
    elif positive:
        lead = "有记录支持这个判断，目前还不能推断它普遍成立。"
        result["next_step"] = "补充条件不同或未达到预期的记录，再做比较。"
    else:
        lead = "反馈还没有明确结果，暂时无法判断。"
        result["next_step"] = "下次有实际结果时，把它关联到这条记录。"
    highlights = []
    for group in (positive, negative):
        if group:
            highlights.append(excerpt(group[0], 62).rstrip("。") + "。")
    result["answer"] = lead + ("\n" + "".join(highlights) if highlights else "")
    result["gaps"] = [excerpt(r, 90) for r in unknown[:2]]
    if not result["gaps"]:
        result["gaps"] = ["关联反馈是个人观察，尚未排除条件不同造成的影响。"]
    result["mode"] = "证据复核"


def _extract(memory, query, result):
    roots = select_records(memory, query, grounded=False)
    result["memory_layers"], selection = recall(memory, query, roots=roots)
    if selection.focused is not None:
        roots = selection.focused
    layers = result["memory_layers"]
    if layers and layers[0]["记忆层"] == "人物关系未确认":
        result["answer"] = "现有资料还不能确认这段关系。"
        result["mode"] = "人物待确认"
        result["gaps"] = ["缺少有效的关系依据。"]
        return
    if layers and layers[0]["记忆层"] == "人物同名待澄清":
        result["answer"] = "这个称呼可能指不同的人。你说的是哪一位？"
        result["mode"] = "人物待确认"
        result["gaps"] = ["缺少能区分同名人物的线索。"]
        return
    relations = [item for item in layers if item["记忆层"] == "人物关系"]
    if relations and (len(relations) == len(layers) or not roots):
        result["answer"] = "\n".join(f"[#{item['编号']}] {item['内容']}" for item in relations)
        result["mode"] = "人物关系"
        result["evidence"] = [
            {
                "id": r["编号"],
                "version": r["版本"],
                "source": r["来源"],
                "text": r["内容"],
                "kind": "note",
                "actor": "owner",
                "updated_at": r["记录时间"],
                "is_current": True,
            }
            for r in relations
        ]
        return
    if not roots:
        result["answer"] = "在当前记忆库里没有找到足够相关的记录。"
        result["next_step"] = "试试换个关键词，或先把这件事记下来。"
        return
    topics = [r["编号"] for r in layers if r.get("记忆层") != "人物关系"]
    if topics:
        roots = [r for r in roots if r["id"] in topics] or roots
    primary = roots[0]
    linked = memory.review(primary["id"])
    if any(linked[k] for k in RELATIONS) or primary["kind"] == "hypothesis":
        roots = [primary]
    result["evidence"] = _public(roots)
    for rel in RELATIONS:
        result[rel] = _public(linked[rel][:8])
    if any(linked[k] for k in RELATIONS):
        _linked(result)
    elif primary.get("conversation"):
        if primary["version"] > 1:
            result["answer"] = "该条已更正，当前版本为「" + excerpt(primary, 300) + "」"
        else:
            label = {"qq": "共享 QQ 私聊原话", "secondary": "本人 QQ 小号原话"}.get(
                primary.get("channel"), "你曾说过"
            )
            if any(r.get("编号") == primary["id"] and "本人已确认" in r.get("来源", "") for r in layers):
                label = "本人已确认的 QQ 私聊原话"
            result["answer"] = label + "「" + primary["conversation"]["quote"] + "」"
        event = next((r for r in result["memory_layers"] if r["编号"] == primary["id"]), None)
        if event and (later := event.get("同一会话后续原话")):
            result["answer"] += "\n同一会话后续原话「" + later["内容"] + "」"
        result["gaps"] = ["自动提炼的记忆需要核对原话，计划和推测不等于已发生的事实。"]
    elif primary["actor"] in SPEAKERS:
        result["answer"] = (
            f"只找到{SPEAKERS[primary['actor']]}，无法据此确认你的情况。\n{excerpt(primary)}"
        )
        result["gaps"] = ["缺少本人的陈述或实际观测。"]
    elif primary["kind"] == "hypothesis":
        result["answer"] = f"目前只有一个假设，还没有关联的结果。\n{excerpt(primary)}"
        result["gaps"] = ["你的原始判断不能单独作为支持它的证据。"]
        result["next_step"] = "在这条记忆上补充一次实际反馈。"
    else:
        lines = []
        for row in roots:
            label = (
                "对话摘要（待核实）"
                if row.get("conversation")
                else SPEAKERS.get(row["actor"], TYPES[row["kind"]])
            )
            if row["kind"] == "fact" and row["actor"] not in SPEAKERS:
                label = "已更正的记录" if row["version"] > 1 else "现有记录"
            lines.append(f"{label} · {excerpt(row, 118)}")
        result["answer"] = "\n".join(lines)
        if primary["kind"] == "plan":
            result["gaps"] = ["计划只说明当时的意向，不能据此确认已经执行。"]
        if primary["version"] > 1:
            result["next_step"] = "打开原文可以查看更正前的记录和修改原因。"
    if primary["version"] > 1 and re.search(r"以前|原来|之前|曾经|更正前|最初|历史", query):
        revisions = memory.get(primary["id"])["history"]
        if revisions:
            old = revisions[-1] if "最初" in query else revisions[0]
            result["answer"] += f"\n旧版本（已失效）· {excerpt(old)}"


def _remember(memory, text, result):
    # Never infer a verified fact. Labels can be changed by the owner in the inspector.
    if re.search(r"我猜|假设|也许|可能|似乎|我觉得|我认为|[？?]", text):
        kind = "hypothesis"
    elif re.search(r"决定|定下|确定采用", text):
        kind = "decision"
    elif re.search(r"打算|计划|准备|想试|我想|目标是", text):
        kind = "plan"
    else:
        kind = "note"
    row = memory.capture(text, source="聊天记录", actor="owner", kind=kind)
    result.update(
        mode="本地记忆",
        saved_id=row["id"],
        evidence=_public([row]),
        answer=f"已记为{TYPES[kind]}。\n{excerpt(row, 140)}",
        next_step="可以换个说法提问，或点击这条记忆更正内容、补充结果。",
    )
    return result


def ask(memory, query, save=False, *, model=None):
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 1024:
        raise ValueError("请输入 1 到 1024 个字符的问题。")
    query = query.strip()
    result = {
        "query": query,
        "mode": "本地摘录",
        "answer": "",
        "next_step": "",
        "gaps": [],
        "saved_id": None,
        "evidence": [],
        "memory_layers": [],
        **{key: [] for key in RELATIONS},
    }
    capture = MEMORIZE.match(query)
    if capture and capture.group(1).strip("，,:： "):
        if save:
            return _remember(memory, capture.group(1).strip(), result)
        result["answer"] = "自动记忆未开启，这条内容还没有保存。"
        result["next_step"] = "打开输入框下方的「自动记忆」再发送，或使用「新增记忆」。"
        return result
    if (scope := overview_filter(query)) is not None:
        _summary(memory, result, scope)
    elif (
        save
        and re.search(
            r"^(?:今天|最近|这周|昨天|明天)?我(?:的|已|打算|决定|计划|准备|想|叫|刚|猜|认为|觉得|在|喜欢|住在|有|正在|要)",
            query,
        )
        and not re.search(
            r"[?？]|吗|呢|吧|怎么|什么|哪|几|是否|是不是|何时|多少|能否|如何|为什么|有没有|对不对|能不能",
            query,
        )
    ):
        return _remember(memory, query, result)
    else:
        _extract(memory, query, result)
    generate(result, model)
    # Save only after retrieval and never use a previous question as its own evidence.
    if save:
        result["saved_id"] = memory.capture(query, source=QUESTION_SOURCE, actor="owner")["id"]
    return result
