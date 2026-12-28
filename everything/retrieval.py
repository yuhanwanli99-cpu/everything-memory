"""Ground chat and read-only agents in source turns and versioned personal records."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta, timezone

from . import identity, people
from .memory import _normal, _terms, query_terms
from .text_guard import sensitive

SMALL_TALK = re.compile(
    r"(?:你们?好|嗨|哈[啰喽]|谢谢你?|多谢|明白了?|收到|好[的吧]?|嗯+|早[上安]好?|晚安|再见|hi|hello|ok|thanks)[！!。,.，~～\s]*",
    re.IGNORECASE,
)
_WEATHER = re.compile(
    r"(?:请问)?(?:今天|明天|现在|后天)?(?:的)?天气(?:怎么样|如何|怎样|预报|好吗)?[啊呀呢？?。！! ]*"
)
QUESTION_SOURCE = "问答提问"
RELATIONS = ("supports", "contradicts", "uncertain")
TYPES = {
    "fact": "事实记录",
    "hypothesis": "待验证的假设",
    "decision": "之前的决定",
    "plan": "已有计划",
    "note": "个人笔记",
    "outcome": "反馈",
}
SPEAKERS = {"agent": "助手建议", "other": "他人说法"}


_GENERIC = frozenset(
    [
        "记录",
        "时间",
        "小时",
        "分钟",
        "昨天",
        "以前",
        "曾经",
        "最近",
        "计划",
        "原来",
        "目前",
        "一小",
        "个小",
        "周末",
        "晚上",
        "现在",
        "准备",
        "喜欢",
        "最喜",
        "打算",
        "事情",
        "情况",
        "决定",
        "自己",
        "一下",
        "想法",
    ]
)


def _sufficient(hit, terms) -> bool:
    """Treat pure vector neighbours and sparse keywords as tentative."""
    similarity = hit.get("semantic_score")
    lexical = hit.get("keyword_score", 0)
    # AI-generated abstracts help find candidates. A lexically matching
    # fabrication in the abstract is never evidence for a personal claim.
    origin = hit.get("conversation")
    if origin and hit["version"] == 1:
        overlap = terms.intersection(_terms(origin["quote"], index=True))
        if not overlap and terms.intersection(_terms(hit["excerpt"], index=True)):
            return False
    else:
        overlap = terms.intersection(_terms(hit["excerpt"], index=True))
    # An overlap such as “小时” alone must not connect a sleep question to a work log.
    if len(terms) > 1 and terms - _GENERIC and overlap and overlap <= _GENERIC:
        return similarity is not None and similarity >= 0.62
    if similarity is None:
        return lexical >= 0.37
    return similarity >= 0.56 or (similarity >= 0.42 and lexical >= 0.29) or lexical >= 0.72


def _roots(memory, query: str, *, grounded=False) -> list[dict]:
    hits = memory.search(query, limit=18, exclude_source=QUESTION_SOURCE)
    terms = set(query_terms(query))
    roots = {}
    for hit in hits:
        if hit["source"] == QUESTION_SOURCE or not _sufficient(hit, terms):
            continue
        rid = hit["target_id"] or hit["id"]
        if rid not in roots:
            roots[rid] = (
                hit
                if hit["target_id"] is None
                else {**memory.get(rid), "score": hit["score"], "matched_feedback": hit["id"]}
            )
    personal = not re.search(r"群友|朋友|别人|他人|助手|[Aa][Ii] ?建议", query)
    candidates = list(roots.values())
    if personal:
        own = [r for r in candidates if r["actor"] not in SPEAKERS or r.get("conversation")]
        if own:
            candidates = own
    if grounded:
        candidates = [
            r
            for r in candidates
            if r["source"] != QUESTION_SOURCE and (r["actor"] != "agent" or r.get("conversation"))
        ]
    if not candidates:
        return []
    # Don't turn a relevant plan into a second owned item, or an old reply into testimony.
    first = candidates[0]
    margin = max(0.30, first["score"] * (0.65 if grounded else 0.73))
    candidates = [first] + [r for r in candidates[1:] if r["score"] >= margin][: (4 if grounded else 2)]
    if re.search(r"现在|目前|现有|手头|拥有|在用|实际|几台", query):
        candidates.sort(key=lambda r: r["kind"] != "fact")
    elif re.search(r"打算|考虑|想买|计划|备选|准备|添置", query):
        candidates.sort(key=lambda r: r["kind"] != "plan")
    return candidates


_LOCAL = timezone(timedelta(hours=8))
# Broad personal overviews have no topic to match in FTS. Restrict recency
# expansion to overview questions, never a substring in an arbitrary prompt.
_OVERVIEW = re.compile(
    r"(?:(?>请|帮我|给我|你|能不能|能|可以|看看|说说|想想|查查|我|的|之前|以前|过去|"
    r"列出|整理|盘点|总结|回顾|概括|梳理|归纳|复盘|查看|一下|下|还有|都|这段时间|"
    r"最近|近期|这周|本周|近|一周|一个月|几天|[0-9一二三四五六七八九十两]+天|"
    r"做过|做了|说过|提过|记过|定过|做|有|些|哪些|哪几个|什么|还|需要|待|值得|"
    r"重新|考虑|计划|打算|安排|决定|决策|假设|猜想|想法|判断|核实|验证|确认|"
    r"事[情项]?|记录|记忆|笔记|近况|变化|进展|发生|了|吗|呢|吧|如何|怎样|怎么样|"
    r"[，,。？?！!、\s]){1,46})"
)
# Only direct, short continuations can bring in a neighbouring saved event.
# Never include arbitrary nearby messages, assistant text or an entire thread.
_CONTINUATION = re.compile(
    r"^(?:我)?(?>后来|最终|最后|结果|现在|其实|然后|但是|不过|刚刚|又|也|还是|已经|但|也就)*"
    r"(?:我)?(?:还是|已经|并|又|也)?(?:没(?:有)?|不|打消了|取消了|放弃了|改了|做到了|完成了|"
    r"买了|去了|办了|做了|成功了|失败了|延期了|决定了)"
)
_FOLLOW = re.compile(
    r"^(?:那件事|这个|那个|那次|那|所以|然后|后来|当时|这件事|它|结果|最后|现在|接着)"
    r"(?>我|呢|怎么样|怎样|还有|是什么|做了|进展|有结果|成功|完成|到底|买了|去了|了吗|吗|了|[，,？?。！!\s])*$"
)


class Versions(dict):
    """Referenced timestamps plus the set of current feedback at generation time."""

    def __init__(self):
        super().__init__()
        self.outcomes = {}
        self.focused = None


_DAY_NUM = r"(?:[1-9][0-9]{0,2}|[一二两三四五六七八九]?十[一二三四五六七八九]?|[一二两三四五六七八九])"
_DAY_AGO = re.compile(rf"({_DAY_NUM})天前|今天|昨天|前天|上周|本周|这周|上个月|上月")
_CHINESE_DIGIT = {ch: n for n, ch in enumerate("零一二三四五六七八九")} | {"两": 2}


def _days(text):
    if text.isdecimal():
        return int(text)
    if "十" in text:
        tens, ones = text.split("十")
        return _CHINESE_DIGIT.get(tens, 1) * 10 + _CHINESE_DIGIT.get(ones, 0)
    return _CHINESE_DIGIT[text]


def _asked_period(query):
    match = _DAY_AGO.search(query)
    if not match:
        return None
    today = datetime.now(_LOCAL).date()
    if "周" in match[0]:
        start = today - timedelta(days=today.weekday() + (7 if match[0] == "上周" else 0))
        return start, start + timedelta(days=6)
    if "月" in match[0]:
        last = today.replace(day=1) - timedelta(days=1)
        return last.replace(day=1), last
    days = _days(match[1]) if match[1] else {"今天": 0, "昨天": 1, "前天": 2}[match[0]]
    return (today - timedelta(days=days),) * 2


def overview_filter(query):
    """Return optional database filters. The language model still handles the conversation."""
    if len(query) > 90 or not _OVERVIEW.fullmatch(query):
        return None
    if not re.search(
        r"我|回顾|总结|盘点|复盘|梳理|列出|哪些|近况|进展|记忆|安排|计划|决定|发生|核实|验证", query
    ):
        return None
    params = {}
    if re.search(r"待核实|核实|验证|待确认", query):
        params["pending"] = True
    elif re.search(r"计划|打算|安排", query):
        params["kind"] = "plan"
    elif re.search(r"决定|决策", query):
        params["kind"] = "decision"
    elif re.search(r"假设|猜想", query):
        params["kind"] = "hypothesis"
    elif not re.search(
        r"回顾|总结|盘点|复盘|梳理|近况|进展|记录了什么|(?:最近|这周|本周|天|一周).{0,5}(发生|做了|说过)",
        query,
    ):
        return None
    now = datetime.now(_LOCAL)
    if re.search("这周|本周", query):
        since = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    else:
        match = re.search(rf"({_DAY_NUM})天", query)
        days = _days(match[1]) if match else 0
        if not days and re.search("一周|七天|几天", query):
            days = 7
        if not days and "一个月" in query:
            days = 30
        if not days and re.search("近期|最近|近况|这段时间", query):
            days = 30 if "kind" in params else 7
        if not days:
            return params
        since = now - timedelta(days=days)
    params["since"] = since.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
    return params


def overview(memory, params):
    def personal(db, row):
        if row["target_id"] is not None:
            row = memory._get(db, row["target_id"])
        origin = row.get("conversation")
        if (
            origin
            and row["version"] == 1
            and params.get("since")
            and datetime.fromisoformat(origin["created_at"]) < datetime.fromisoformat(params["since"])
        ):
            return None
        if row["id"] in seen or row["source"] == QUESTION_SOURCE:
            return None
        if row["actor"] not in {"owner", "tool"} and not row.get("conversation"):
            return None
        seen.add(row["id"])
        return row

    seen = set()
    rows = memory.recent(limit=18, exclude_source=QUESTION_SOURCE, project=personal, **params)
    rows.sort(key=lambda r: (_stamp(r), _sequence(r)), reverse=True)
    return rows[:6]


def _anchor(memory, history):
    """Resolve an elliptical follow-up against this thread only."""
    if not history or history[-1]["model"] == "本地收件":
        return []
    last = history[-1]
    with memory._db() as db:
        ids = [
            row[0]
            for row in db.execute(
                """SELECT r.id FROM chat_refs c JOIN records r ON c.record_id=r.id
               WHERE c.turn_id=? AND c.updated_at=r.updated_at AND r.target_id IS NULL
               ORDER BY r.updated_at DESC LIMIT 2""",
                (last["id"],),
            )
        ]
        if last["memory_id"]:
            ids.insert(0, last["memory_id"])
        return [
            memory._get(db, rid)
            for rid in ids
            if db.execute("SELECT 1 FROM records WHERE id=?", (rid,)).fetchone()
        ]


def _next_event(memory, row):
    """Return only an independently retained, adjacent first-person continuation."""
    origin = row.get("conversation")
    if not origin or row["version"] != 1:
        return None
    if _FAMILY.match(origin["quote"]) or re.match(
        r"^(?:他|她|他们|她们|朋友|同学|同事)", origin["quote"]
    ):
        return None
    with memory._db() as db:
        nxt = db.execute(
            """SELECT memory_id, created_at, quote FROM chat_turns
               WHERE thread_id=? AND id>? ORDER BY id LIMIT 1""",
            (origin["thread_id"], origin["turn_id"]),
        ).fetchone()
        if not nxt or not nxt["memory_id"] or not nxt["quote"]:
            return None
        gap = datetime.fromisoformat(nxt["created_at"]) - datetime.fromisoformat(origin["created_at"])
        raw = nxt["quote"].strip()
        if (
            not timedelta(0) <= gap <= timedelta(days=1)
            or len(raw) > 50
            or not _CONTINUATION.match(re.sub(r"[，,\s]", "", raw))
        ):
            return None
        if "?" in raw or "？" in raw or sensitive(raw):
            return None
        # A new object ("没买牛奶") must not be attached to an unrelated
        # purchase. Accept an omitted object only when the action is shared.
        clause = re.split(r"[，,。；;]", raw.replace("后来，", "后来"), maxsplit=1)[0]
        elliptical = _ELLIPSIS.fullmatch(clause)
        if not (elliptical and elliptical["action"] in origin["quote"]):
            shared = _topics(raw) & _topics(origin["quote"])
            if not shared or not (_actions(raw) & _actions(origin["quote"])):
                return None
        item = memory._get(db, nxt["memory_id"])
        if item.get("channel") != origin.get("channel"):
            return None
        return item if item["version"] == 1 and item.get("conversation") else None


# A change of circumstances is distinct from editing an erroneous record.
# Never overwrite an older assertion based on text similarity.
_CHANGE = re.compile(
    r"更正|纠正|说错|记错|改成|改用|改喝|换成|不再|改主意|取消|推迟|延期|"
    r"已(?:经|完成|改)|决定不|后来|最终|实际上|现在|不喜欢|不打算|又喜欢|重新|又开始"
)
_GENERAL = _GENERIC | {
    "原话",
    "用户",
    "聊天",
    "个人",
    "更正",
    "记录",
    "已经",
    "开始",
    "后来",
    "之前",
    "今天",
    "明天",
    "时候",
    "一个",
    "不再",
    "决定",
    "感觉",
    "一点",
    "确认",
    "可能",
    "好像",
    "还是",
    "认为",
    "没买",
    "不买",
    "没有",
    "要买",
    "不想",
    "我又",
    "改了",
    "最后",
    "其实",
    "希望",
    "想去",
}
_ACTIONS = "买卖去报换投租学考住办退签搬装订做跑停试选养"
_ELLIPSIS = re.compile(
    r"^(?:我|后来|最终|最后|结果|然后|其实|已经|还是|并|也|，|,|\s)*"
    rf"(?:没有|没|不|已)?(?P<action>[{_ACTIONS}])(?:成|完|了|到|上|好|过|啦|的|吧|[。！!，, .])*$"
)


def _actions(s):
    return set(s) & set(_ACTIONS)


def _topics(s):
    return {t for t in query_terms(s) if len(t) > 1 and t not in _GENERAL and not t.isdecimal()}


_FAMILY = re.compile(
    r"^(?:我(?:的)?)?(妹妹|弟弟|哥哥|姐姐|母亲|父亲|妈妈|爸爸|爱人|妻子|丈夫|女儿|儿子|"
    r"同事|室友|朋友|同学|女朋友|男朋友|爸|妈|哥|姐|弟|妹)(?!们?的)"
)
_TEMPORARY = re.compile(r"^(?:我)?(?:仅|只(?:有|是)?)?(今天|今晚|今早|这两天|这周|本周|这个月|本月)")
_HISTORY = re.compile(
    r"历史|以前|当时|那时|过去|之前|原来|曾经|上次|昨天|前天|上周|上个月|上月|去年|天前|记录|回忆|回顾|变化|还记得|那天"
)


def _original(row):
    if row.get("conversation") and row["version"] == 1:
        return row["conversation"]["quote"]
    return row["text"]


def _scope(row):
    # No inferred identity across QQ peers or between QQ and web. Use a
    # thread identifier in-process only, never pass it to a provider.
    if row.get("channel") == "qq":
        return ("qq", row["conversation"]["thread_id"])
    if row["actor"] == "owner" or row.get("conversation"):
        return ("personal", "")
    return None


def _change(memory, row):
    """Expand a topic hit by one hop to a later explicit update of the same speaker."""
    scope = _scope(row)
    if not scope:
        return None
    source = _original(row)
    if len(source) > 600:
        return None
    terms = sorted(_topics(source))
    if not terms:
        return None
    mask = " OR ".join(f'"{term}"' for term in terms[:32])
    with memory._db() as db:
        ids = db.execute(
            """WITH matches AS (SELECT rowid FROM memory_fts
                WHERE memory_fts MATCH ? ORDER BY rank LIMIT 80)
               SELECT DISTINCT r.id,
                    CASE WHEN r.version=1 AND t.created_at IS NOT NULL
                         THEN t.created_at ELSE r.updated_at END AS event_time,
                    coalesce(t.id,r.id) AS sequence
               FROM matches m JOIN chunks c ON c.id=m.rowid JOIN records r ON r.id=c.record_id
               LEFT JOIN chat_turns t ON t.memory_id=r.id
               WHERE r.target_id IS NULL AND r.source<>? AND r.id<>?
                 AND (event_time,sequence) > (?,?)
               ORDER BY event_time DESC, sequence DESC LIMIT 16""",
            (mask, QUESTION_SOURCE, row["id"], _stamp(row), _sequence(row)),
        )
        for rid, _, _ in ids:
            other = memory._get(db, rid)
            if _scope(other) != scope or _stamp(other) < _stamp(row):
                continue
            text = _original(other)
            if not _CHANGE.search(text) or sensitive(text) or len(text) > 600:
                continue
            overlap = set(terms).intersection(_terms(text, index=True))
            # A change explicitly about a different person is not a personal update.
            a, b = _FAMILY.match(source), _FAMILY.match(text)
            if (a and a[1]) != (b and b[1]):
                continue
            if overlap and not re.search("[?？]", text):
                return other
    return None


def _stamp(row):
    origin = row.get("conversation")
    return origin["created_at"] if origin and row["version"] == 1 else row["updated_at"]


def _sequence(row):
    origin = row.get("conversation")
    return origin["turn_id"] if origin and row["version"] == 1 else row["id"]


def _period(text, stamp):
    """Bound explicit relative time only, using the originating local date."""
    m = _TEMPORARY.match(text)
    if not m:
        return None
    begin = datetime.fromisoformat(stamp).astimezone(_LOCAL).date()
    phrase = m[1]
    if "周" in phrase:
        begin -= timedelta(days=begin.weekday())
        end = begin + timedelta(days=6)
    elif "月" in phrase:
        begin = begin.replace(day=1)
        end = (begin + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    else:
        end = begin + timedelta(days=int(phrase == "这两天"))
    return begin, end


def _active(row, query):
    # Episodic facts remain available in retrospective questions. Do not
    # promote expired, explicitly time-limited preferences into a profile.
    period = _period(_original(row), _stamp(row))
    if period and (asked := _asked_period(query)):
        return period[0] <= asked[1] and asked[0] <= period[1]
    if _HISTORY.search(query):
        return True
    return not expired(_original(row), _stamp(row))


def expired(text, stamp):
    """Apply the same temporary preference boundary to history and search."""
    span = _period(text, stamp)
    return bool(
        span
        and span[1] < datetime.now(_LOCAL).date()
        and re.search(r"不想|不喝|不吃|不去|暂时|心情|有点|不方便|没空|不喜欢|不考虑|不需要", text)
    )


def _clip(text, query, size):
    """Select a matching window in the actual source, including late negations."""
    if len(text) <= size:
        return text
    low = text.lower()
    hit = low.rfind(query.lower()) if query else -1
    if hit < 0:
        terms = query_terms(query)
        offsets = [pos for term in terms if len(term) > 1 and (pos := low.rfind(term)) >= 0]
        hit = max(offsets, key=lambda x: (sum(abs(p - x) < size // 3 for p in offsets), x), default=0)
    start = max(0, min(hit - size // 3, len(text) - size))
    end = start + size
    return ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")


def _source(row, thread, owner=None):
    origin = row.get("conversation")
    if origin and row["version"] == 1:
        if origin.get("channel") == "secondary":
            return "本人 QQ 小号原话"
        if origin.get("channel") == "qq":
            if origin["thread_id"] == owner:
                return "本人已确认的 QQ 私聊原话"
            return (
                "当前 QQ 私聊原话" if origin["thread_id"] == thread else "共享 QQ 私聊原话（身份未确认）"
            )
        return "对话原话"
    author = {"owner": "本人记录", "tool": "工具记录", "agent": "助手建议", "other": "他人陈述"}
    return "已更正记录" if origin else f"{author[row['actor']]} · {row['source']}"


def _time(stamp):
    return datetime.fromisoformat(stamp).astimezone(_LOCAL).isoformat(timespec="seconds")


def _entry(row, query, thread, size, owner=None):
    text = _original(row)
    entry = {
        "编号": row["id"],
        "版本": row["version"],
        "来源": _source(row, thread, owner),
        "记录时间": _time(_stamp(row)),
        "内容": _clip(text, query, size),
    }

    if match := _FAMILY.match(text):
        entry["原话提及的人"] = match[1]
    if span := _period(text, _stamp(row)):
        entry["原话时间范围"] = [d.isoformat() for d in span]
    return entry


# A Chinese one-character verb between question words is often lost by
# bigram segmentation. Only fall back for a narrow personal question.
_ACTIVITY = re.compile(
    r"^(?:你还记得)?我(?:最近|近期|平时|现在|以前|之前)?(?:都|爱|喜欢|在|常)?"
    r"([吃喝读买练学养看玩听种住])(?:了|过|的)?(?:什么|啥|哪本书|哪里)(?:来着|呢|吗)?[?？。！! ]*$"
)


_DRAFT = re.compile(
    r"^(?:请|可以|能不能|帮我|给我|麻烦|你)*(?:写|生成|创作|翻译|改写|画|编写|介绍|解释)"
)
_PERSONAL = re.compile(
    r"我的|我之前|我最近|我喜欢|我用|我说|记忆|根据我|结合我|按我|我们|上次|偏好|之前提到"
)
_SELF = re.compile(r"^(?:你还记得|你知道|你记得)?我(?:的|本人|自己|[\u3400-\u9fff])")


def _people(query, roots):
    """Prefer the requested subject. The speaker of a quote is not necessarily its subject."""
    family = _FAMILY.match(query)
    if family:
        return [r for r in roots if family[1] in _original(r)]
    if _SELF.match(query) and not re.search(
        "我们|提到|身边|谁|朋友|同学|同事|家人|家里|妹妹|弟弟|哥哥|姐姐|父母", query
    ):
        return [r for r in roots if not _FAMILY.match(_original(r))]
    return roots


_OBJECT_QUESTION = re.compile(
    r"^(?:你还记得)?我(?:之前|以前|上次|当时|原来)(?:说过|说)?(?:想|计划|打算|准备)?"
    r"(?:买|学|养|去|办|报|租|换|订)的([\u3400-\u9fffA-Za-z0-9]{2,16}?)"
    r"(?:有了么|怎么样了|后来呢|买了没|去了没|办成了没|有进展吗|有结果吗)[?？。 ]*$"
)


def _focus_rows(memory, query, roots, focus, *, grounded, owner):
    """Use the person's unique labels to search for facts, not for distant graph neighbours."""
    labels = {_normal(x) for x in focus["labels"]}
    others = {_normal(x) for x in focus["others"]} - labels
    words = sorted(labels | others, key=lambda item: (-len(item), item))
    if not words:
        return []

    def term(word):
        left = r"(?<![a-z0-9_])" if word[0].isascii() else ""
        right = r"(?![a-z0-9_])" if word[-1].isascii() else ""
        return left + re.escape(word) + right

    names = re.compile("|".join(map(term, words)))
    text = _normal(query)
    hits = [m for m in names.finditer(text) if m[0] in labels]
    if hits:
        match = hits[-1]
        reformulated = focus["name"] + text[match.end() :]
    else:
        reformulated = focus["name"] + re.sub(r"^(?:那|所以)?(?:他|她|ta)(?:的)?", "", text)
    pool = {row["id"]: row for row in roots}
    if _normal(reformulated) != text:
        for row in _roots(memory, reformulated, grounded=grounded):
            pool.setdefault(row["id"], row)
    result = []
    for row in pool.values():
        if row.get("channel") == "qq" and row["conversation"]["thread_id"] != owner:
            continue
        source = _normal(_original(row))[:4000]
        who = {m[0] for m in names.finditer(source)}
        if not who.intersection(labels) or who.intersection(others):
            continue
        if _active(row, query):
            result.append(row)
    result.sort(key=lambda row: (_stamp(row), _sequence(row)), reverse=True)
    return result[:5]


def select_records(memory, query, history=(), *, thread=None, grounded=True):
    """Select topical hits and updates without exposing a different thread's history."""
    if SMALL_TALK.fullmatch(query) or _WEATHER.fullmatch(query):
        return []
    if grounded and _DRAFT.match(query) and not _PERSONAL.search(query):
        return []
    follow = _FOLLOW.fullmatch(query)
    if follow:
        roots = _anchor(memory, history)
    else:
        roots = _people(query, _roots(memory, query, grounded=grounded))
        if not roots and (obj := _OBJECT_QUESTION.fullmatch(query)):
            roots = _people(query, _roots(memory, obj[1], grounded=grounded))
        if not roots and _DAY_AGO.search(query):
            topic = _DAY_AGO.sub("", query).strip()
            if len(topic) >= 2:
                roots = _people(query, _roots(memory, topic, grounded=grounded))
        if not roots and (activity := _ACTIVITY.fullmatch(query)):
            roots = [
                r
                for r in _roots(memory, activity[1], grounded=grounded)
                if activity[1] in _original(r) and not _FAMILY.match(_original(r))
            ]
            if "最近" in query or "近期" in query:
                since = datetime.now(UTC) - timedelta(days=30)
                roots = [r for r in roots if datetime.fromisoformat(_stamp(r)) >= since]
    if roots:
        # Additional evidence is explicitly labelled, never silently merged.
        # Prefer new statements among equally relevant hits.
        unique = {r["id"]: r for r in roots}
        for r in roots[:2]:
            if updated := _change(memory, r):
                unique.setdefault(updated["id"], updated)
        roots = list(unique.values())
        if grounded or any(r.get("conversation") for r in roots):
            roots.sort(
                key=lambda r: (
                    bool(thread and (r.get("conversation") or {}).get("thread_id") == thread),
                    _stamp(r),
                    _sequence(r),
                ),
                reverse=True,
            )
    return [r for r in _people(query, roots) if _active(r, query)]


def recall(memory, query, history=(), *, thread=None, roots=None, qq=False):
    """Return bounded source-grounded evidence. Never use a generated digest as a quotation."""
    query = query[:1024]
    versions = Versions()
    with memory._db() as db:
        versions.identity = identity.snapshot(db)
        versions.people = people.revision(db)
    owner = versions.identity[1]
    result = []
    focus = None
    grounded = roots is None
    personal = not qq or (owner and owner == thread)
    if personal and versions.people and not SMALL_TALK.fullmatch(query) and not _DRAFT.match(query):
        graph, refs = people.evidence(memory, query, history, thread=thread)
        if graph:
            result.extend(graph)
            versions.update(refs)
            if not refs or re.search("是谁|是什么关系|叫什么|和.{1,25}什么关系|什么人", query):
                return result, versions
        focus = people.focus(memory, query, history, thread=thread)
    if roots is None:
        scope = overview_filter(query)
        if scope is not None:
            roots = overview(memory, scope)
        else:
            roots = select_records(memory, query, history, thread=thread)
    if focus:
        roots = _focus_rows(memory, query, roots, focus, grounded=grounded, owner=owner)
        roots = [r for r in roots if r["id"] not in versions]
        versions.focused = roots
    if owner and personal and _SELF.match(query):
        # Shared memories remain searchable. Prefer first-party statements on personal questions.
        primary = [
            r for r in roots if r.get("channel") != "qq" or r["conversation"]["thread_id"] == owner
        ]
        if primary:
            roots = primary
    remaining = 2700 - sum(len(str(r)) for r in result)
    peers = {}
    for row in roots:
        if row["id"] in versions or row["source"] == QUESTION_SOURCE or not _active(row, query):
            continue
        origin = row.get("conversation")
        if row["actor"] == "agent" and not origin:
            continue
        detail = memory.review(row["id"])
        if detail["record"]["updated_at"] != row["updated_at"]:
            continue
        row = detail["record"]
        entry = _entry(row, query, thread, 600 if len(roots) < 4 else 260, owner)
        if row.get("channel") == "qq":
            entry["会话来源"] = "QQ " + str(peers.setdefault(origin["thread_id"], len(peers) + 1))
        elif row.get("channel") == "secondary":
            entry["会话来源"] = "QQ 小号"
        quoted = origin and row["version"] == 1
        entry["记忆层"] = "对话原话" if quoted else "更正记录" if row["version"] > 1 else "长期记录"
        entry["自动分类（待核实）" if quoted else "记录类型"] = TYPES[row["kind"]]
        refs = {row["id"]: row["updated_at"]}
        next_event = None if focus else _next_event(memory, row)
        if next_event and next_event["id"] not in versions and _active(next_event, query):
            entry["同一会话后续原话"] = _entry(next_event, query, thread, 160, owner)
            if "会话来源" in entry:
                entry["同一会话后续原话"]["会话来源"] = entry["会话来源"]
            refs[next_event["id"]] = next_event["updated_at"]
        for key, label in zip(RELATIONS, ("支持", "反例", "待定"), strict=True):
            rows = [item for item in detail[key] if item["source"] != QUESTION_SOURCE][:2]
            if rows:
                entry[label] = [_entry(item, query, thread, 120, owner) for item in rows]
                refs.update({item["id"]: item["updated_at"] for item in rows})
        size = len(str(entry))
        if result and size > remaining:
            continue
        remaining -= size
        versions.outcomes[row["id"]] = sorted(r["id"] for k in RELATIONS for r in detail[k])
        versions.update(refs)
        result.append(entry)
    return result, versions
