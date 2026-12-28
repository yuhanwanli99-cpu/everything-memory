"""Owner evidence, scoped social memory and operator-approved interaction styles.

Group summaries deliberately live outside the ordinary personal index. Neither
an unverified QQ private chat nor an agent's generic search can acquire them.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

from . import identity, people
from .memory import _normal, _now, _number, _string, _terms, query_terms
from .retrieval import QUESTION_SOURCE, _clip
from .text_guard import sensitive

_DDL = (
    """CREATE TABLE IF NOT EXISTS longterm_meta (
           id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS longterm_group (
           id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT NOT NULL, grp TEXT NOT NULL,
           speaker TEXT NOT NULL, event_id TEXT NOT NULL, summary TEXT NOT NULL, quote TEXT NOT NULL,
           created_at TEXT NOT NULL, UNIQUE(account,grp,speaker,event_id))""",
    """CREATE INDEX IF NOT EXISTS longterm_group_recent
           ON longterm_group(created_at DESC,id DESC)""",
    """CREATE INDEX IF NOT EXISTS longterm_group_scope
           ON longterm_group(account,grp,speaker,created_at DESC,id DESC)""",
    "CREATE VIRTUAL TABLE IF NOT EXISTS longterm_group_fts USING fts5(terms)",
    """CREATE TABLE IF NOT EXISTS longterm_style (
           id INTEGER PRIMARY KEY AUTOINCREMENT,
           scope TEXT NOT NULL CHECK(scope IN ('personal','group','speaker')),
           account TEXT NOT NULL, grp TEXT NOT NULL, speaker TEXT NOT NULL,
           text TEXT NOT NULL, created_at TEXT NOT NULL,
           record_id INTEGER UNIQUE REFERENCES records(id) ON DELETE CASCADE, version INTEGER,
           CHECK((record_id IS NULL)=(version IS NULL)),
           CHECK(scope='personal' OR record_id IS NULL),
           CHECK((scope='personal')=(account='' AND grp='' AND speaker='')),
           CHECK(scope='personal' OR (length(account)=64 AND length(grp)=64)),
           CHECK((scope='speaker')=(speaker<>'')),
           UNIQUE(scope,account,grp,speaker,text))""",
    """CREATE TABLE IF NOT EXISTS longterm_dismiss (
           record_id INTEGER PRIMARY KEY REFERENCES records(id) ON DELETE CASCADE,
           version INTEGER NOT NULL)""",
    """CREATE TRIGGER IF NOT EXISTS longterm_erase_group AFTER DELETE ON longterm_group BEGIN
           DELETE FROM longterm_group_fts WHERE rowid=OLD.id;
           UPDATE longterm_meta SET revision=revision+1 WHERE id=1;
       END""",
    """CREATE TRIGGER IF NOT EXISTS longterm_add_style AFTER INSERT ON longterm_style BEGIN
           UPDATE longterm_meta SET revision=revision+1 WHERE id=1;
       END""",
    """CREATE TRIGGER IF NOT EXISTS longterm_erase_style AFTER DELETE ON longterm_style BEGIN
           UPDATE longterm_meta SET revision=revision+1 WHERE id=1;
       END""",
    """CREATE TRIGGER IF NOT EXISTS longterm_revise AFTER UPDATE OF version ON records
       WHEN NEW.version<>OLD.version BEGIN
           DELETE FROM longterm_style WHERE record_id=OLD.id;
           DELETE FROM longterm_dismiss WHERE record_id=OLD.id;
       END""",
    """CREATE TRIGGER IF NOT EXISTS longterm_dispute AFTER INSERT ON records
       WHEN NEW.relation IN ('contradicts','uncertain') BEGIN
           DELETE FROM longterm_style WHERE record_id=NEW.target_id AND version=NEW.target_version;
       END""",
    """CREATE TRIGGER IF NOT EXISTS longterm_revoke AFTER UPDATE OF thread_id ON qq_identity
       WHEN OLD.thread_id IS NOT NEW.thread_id AND OLD.thread_id IS NOT NULL BEGIN
           DELETE FROM longterm_style WHERE record_id IN
               (SELECT memory_id FROM chat_turns WHERE thread_id=OLD.thread_id);
       END""",
)


def schema(db):
    """Called in Memory's single schema transaction, including during upgrades."""
    for statement in _DDL:
        db.execute(statement)
    if not db.execute("SELECT 1 FROM longterm_meta WHERE id=1").fetchone():
        db.execute("INSERT INTO longterm_meta(id) VALUES(1)")


def revision(db):
    return db.execute("SELECT revision FROM longterm_meta WHERE id=1").fetchone()[0]


def _digest(value):
    if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{64}", value):
        raise ValueError("账号、群、发言者或消息标识无效。")
    return value


def _safe(text, name, length):
    text = _string(text, name, length)
    if sensitive(text) or re.search(
        r"[\ud800-\udfff\u202a-\u202e\u2066-\u2069\x00-\x08\x0b\x0c\x0e-\x1f\x7f]|<\||\|>", text
    ):
        raise ValueError(f"{name}含敏感信息或无效字符。")
    return text


def add_group(db, *, account, group, speaker, event_id, summary, quote, created_at):
    """Commit inside the queue lease transaction. Only the source contributes search tokens."""
    key = tuple(_digest(part) for part in (account, group, speaker, event_id))
    summary = _safe(summary, "群摘要", 500)
    quote = _safe(quote, "群原话", 4000)
    timestamp = datetime.fromisoformat(_string(created_at, "消息时间", 48))
    if timestamp.utcoffset() != timedelta(0):
        raise ValueError("请使用 UTC 消息时间。")
    stamp = timestamp.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
    prior = db.execute(
        """SELECT id,quote FROM longterm_group
           WHERE account=? AND grp=? AND speaker=? AND event_id=?""",
        key,
    ).fetchone()
    if prior:
        if prior["quote"] != quote:
            raise ValueError("群消息编号冲突。")
        return prior["id"]
    rid = db.execute(
        """INSERT INTO longterm_group(account,grp,speaker,event_id,summary,quote,created_at)
           VALUES(?,?,?,?,?,?,?)""",
        (*key, summary, quote, stamp),
    ).lastrowid
    terms = " ".join(dict.fromkeys(_terms(quote, index=True)))
    db.execute("INSERT INTO longterm_group_fts(rowid,terms) VALUES(?,?)", (rid, terms))
    return rid


def forget_scope(db, account, group):
    """Forget the queue and derivatives atomically, including in-flight leases."""
    from . import group_summary

    pair = (_digest(account), _digest(group))
    events = group_summary.forget(db, *pair)
    social = db.execute("DELETE FROM longterm_group WHERE account=? AND grp=?", pair).rowcount
    persona = db.execute("DELETE FROM longterm_style WHERE account=? AND grp=?", pair).rowcount
    return {"social": social, "persona": persona, "events": events}


# Explicit preferences for how to communicate. Never classify a person's character
# or diagnose feelings from another speaker, an assistant reply, or inferred tone.
_REQUEST = re.compile(
    r"^(?:以后|今后|下次|平时|跟我聊天时|和我说话时|回答时|回复时|默认|请|希望|记得|你|"
    r"别|不要|不用|少|多|直接|叫我|称呼我|我(?:想|希望|需要|不?喜欢|更喜欢|偏好|习惯|讨厌))"
)
_STYLE = re.compile(
    r"叫我|喊我|称呼|语气|语调|说话方式|交流方式|聊天风格|先.{0,3}(?:结论|步骤|结果|要点)|"
    r"(?:回答|回复|答复|交流|沟通).{0,8}(?:中文|英文|分点|分条|举例|详细|直接|幽默|温柔|客观|理性|风格|方式)|"
    r"(?:用|以).{0,6}(?:中文|英文|短句|条目|列表|表格).{0,4}(?:回答|回复|答复|交流|聊天)|"
    r"言简意赅|简(?:短|明|洁)|开门见山|直说|直接说|少说废话|少废话|长篇大论|"
    r"谄媚|奉承|夸我|迎合|附和|反驳|表情包|表情符号|emoji",
    re.IGNORECASE,
)


def _preference(text):
    for sentence in re.split(r"[。！!\n]+", text):
        sentence = sentence.strip()
        if (
            2 <= len(sentence) <= 240
            and _REQUEST.match(sentence)
            and _STYLE.search(sentence)
            and not re.search(r"[?？]|如果|假如|举例来说|转述|他说|她说|据说|[“”「」]", sentence)
        ):
            return sentence
    return None


def _filter_query(query):
    if (
        not isinstance(query, str)
        or len(query) > 1024
        or re.search(r"[\x00\ud800-\udfff]", query)
        or sensitive(query)
    ):
        raise ValueError("检索内容无效或含敏感信息。")
    return _normal(query.strip())


def _match(query, text):
    normalized = _normal(text)
    return query in normalized or any(term in normalized for term in query_terms(query))


def _personal_rows(db, *, rid=None):
    # Apply exactly the same verified-owner policy as the people graph. Only
    # turn quotes and current corrections are first-party, never generated digests.
    sql = f"""SELECT r.id,r.kind,r.source,r.version,{people._TEXT} AS text,
                     CASE WHEN r.version=1 THEN COALESCE(t.created_at,r.created_at)
                          ELSE r.updated_at END AS stamp,
                     t.id AS turn_id,(SELECT channel FROM chat_channels WHERE id=t.id) AS channel,
                     EXISTS(SELECT 1 FROM longterm_dismiss d
                            WHERE d.record_id=r.id AND d.version=r.version) AS handled,
                     EXISTS(SELECT 1 FROM records o WHERE o.target_id=r.id AND o.target_version=r.version
                            AND o.relation IN ('uncertain','contradicts')) AS disputed
              {people._SOURCES}"""
    params = [identity.snapshot(db)[1]]
    if rid is not None:
        sql += " AND r.id=?"
        params.append(rid)
    for row in db.execute(sql + " ORDER BY r.updated_at DESC,r.id DESC", params):
        if not row["text"] or sensitive(row["text"]):
            continue
        source = row["source"]
        if row["turn_id"]:
            source = {"qq": "本人 QQ 原话", "secondary": "本人 QQ 小号原话"}.get(
                row["channel"], "网页对话原话"
            )
        if row["version"] > 1:
            source = "QQ 小号 · 已更正记录" if row["channel"] == "secondary" else "已更正记录"
        if sensitive(source):
            continue
        data = {
            "id": row["id"],
            "version": row["version"],
            "kind": row["kind"],
            "text": row["text"],
            "source": source,
            "created_at": row["stamp"],
        }
        suggestion = None
        if not row["handled"] and not row["disputed"] and row["kind"] in {"note", "fact", "decision"}:
            suggestion = _preference(row["text"])
        yield data, suggestion


def _styles(db, scope=None):
    sql = """SELECT id,scope,account,grp,speaker,text,record_id,version,created_at FROM longterm_style"""
    params = ()
    order = "id DESC"
    if scope is not None:
        # A speaker-specific style wins ties against a group-wide default.
        sql += " WHERE account=? AND grp=? AND speaker IN ('',?)"
        params = scope
        order = "(speaker<>'') DESC,id DESC"
    rows = db.execute(sql + " ORDER BY " + order, params)
    for row in rows:
        yield {
            "id": row["id"],
            "scope": row["scope"],
            "account": row["account"] or None,
            "group": row["grp"] or None,
            "speaker": row["speaker"] or None,
            "text": row["text"],
            "source": "已确认偏好" if row["record_id"] else "手动设定",
            "created_at": row["created_at"],
            "kind": "style",
            "record_id": row["record_id"],
            "version": row["version"],
        }


class GroupQuestion(NamedTuple):
    subject: str
    kind: str
    bounds: tuple[str, str] | None


_GROUP_WHEN = r"(?:最近|刚才|刚刚?|今天|昨天|前天|这几天|这周|本周|上周|上个月|上月)"
_GROUP_OVERVIEW = re.compile(
    rf"(?P<before>{_GROUP_WHEN})?群(?:里|聊|内)(?P<after>{_GROUP_WHEN})?"
    r"(?:都|在|有|都在|都有)?(?:聊了?什么|说了?什么|发生了什么|什么话题|哪些话题|什么关系|"
    r"人物关系|互动线索|话题|动态)[？?。 ]*"
)
_GROUP_SCHEDULE = re.compile(
    r"群(?:里|聊|内)(?:说的|提到的)?(?P<subject>[\w·-]{2,32}?)"
    r"(?:最终|现在|最新|最后|到底|目前|的)?(?:改到|改成|定在|是)?"
    r"(?:几点|哪天|什么时候|时间)(?:开始|集合|举行|出发|结束|截止|有变动|改了|确定了)?[了呢吗？?。 ]*"
)


def group_question(query):
    """Only explicit group questions may replace keyword search with a time window."""
    from . import retrieval

    def utc(stamp):
        return stamp.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")

    def midnight(day):
        return utc(datetime.combine(day, datetime.min.time(), tzinfo=retrieval._LOCAL))

    match = _GROUP_OVERVIEW.fullmatch(query)
    if match and not (match["before"] and match["after"]):
        when = match["before"] or match["after"] or ""
        period = retrieval._asked_period(when)
        bounds = None
        if period:
            bounds = midnight(period[0]), midnight(period[1] + timedelta(days=1))
        elif when == "这几天":
            day = retrieval.datetime.now(retrieval._LOCAL).date()
            bounds = midnight(day - timedelta(days=2)), midnight(day + timedelta(days=1))
        elif when.startswith("刚"):
            now = retrieval.datetime.now(retrieval._LOCAL)
            bounds = utc(now - timedelta(minutes=30)), utc(now + timedelta(microseconds=1))
        relation = "关系" in query or "互动线索" in query
        return GroupQuestion("", "relation" if relation else "all", bounds)
    match = _GROUP_SCHEDULE.fullmatch(query)
    if match and match["subject"] not in _GENERIC:
        return GroupQuestion(match["subject"], "all", None)
    return None


def group_stamp(value):
    from .retrieval import _LOCAL

    return datetime.fromisoformat(value).astimezone(_LOCAL).strftime("%Y-%m-%d %H:%M")


def _groups(db, query, limit, *, scope=None, dialogue=False, question=None):
    sql = "SELECT g.* FROM longterm_group g"
    params = []
    where = []
    if scope:
        where.append("g.account=? AND g.grp=? AND g.speaker=?")
        params.extend(scope)
    if question:
        if question.kind == "relation":
            return []
        query = question.subject
        if question.bounds:
            where.append("g.created_at>=? AND g.created_at<?")
            params.extend(question.bounds)
        if query:
            where.append("instr(lower(g.quote),?)>0")
            params.append(query)
    if query:
        terms = query_terms(query) or [query]
        if dialogue:
            # Do not pull in someone's background just because they share a greeting
            # or time expression with the current question.
            terms = [t for t in terms if len(t) >= 2 and t not in _GENERIC]
            if not terms:
                return []
        terms = [t for t in terms if t.isalnum()]
        if not terms:
            return []
        sql += " JOIN longterm_group_fts f ON f.rowid=g.id"
        where.append("longterm_group_fts MATCH ?")
        params.append(" OR ".join('"' + t + '"' for t in terms))
    if where:
        sql += " WHERE " + " AND ".join(where)
    order = "f.rank," if query and not question else ""
    rows = db.execute(sql + f" ORDER BY {order}g.created_at DESC,g.id DESC LIMIT ?", (*params, limit))
    return [
        {
            "id": row["id"],
            "text": row["summary"],
            "source": "群聊 · 本地小模型摘录",
            "kind": "group",
            "created_at": row["created_at"],
            "account": row["account"],
            "group": row["grp"],
            "speaker": row["speaker"],
            "event_id": row["event_id"],
            "quote": row["quote"],
        }
        for row in rows
    ]


def _social(db, query, limit):
    question = group_question(query)
    if question:
        return _groups(db, query, limit, question=question)
    result = _groups(db, query, limit)
    names = people._people(db)
    for row in people._relations(db):
        if not row["active"]:
            continue
        a, b = names[row["subject_id"]]["name"], names[row["object_id"]]["name"]
        text = f"{a}的{row['relation']}是{b}"
        if _match(query, text):
            result.append(
                {
                    "id": row["id"],
                    "text": text,
                    "source": "已确认人物关系",
                    "kind": "relation",
                    "record_id": row["record_id"],
                    "version": row["version"],
                    "created_at": row["stamp"],
                }
            )
    count = 0
    for row in db.execute(
        """SELECT id,text,source,updated_at,version FROM records
           WHERE target_id IS NULL AND actor='other' AND source<>?
           ORDER BY updated_at DESC,id DESC""",
        (QUESTION_SOURCE,),
    ):
        if sensitive(row["text"]) or sensitive(row["source"]) or not _match(query, row["text"]):
            continue
        result.append(
            {
                "id": row["id"],
                "text": _clip(row["text"], query, 600),
                "source": row["source"],
                "kind": "other",
                "created_at": row["updated_at"],
                "version": row["version"],
            }
        )
        count += 1
        if count >= limit:
            break
    return sorted(result, key=lambda x: (x["created_at"], x["id"]), reverse=True)[:limit]


def overview(memory, query="", limit=30):
    """Trusted management view. Never pass it directly to a group model."""
    query = _filter_query(query)
    _number(limit, "条数", maximum=100)
    with memory._db() as db:
        personal, persona = [], []
        for style in _styles(db):
            if _match(query, style["text"]):
                persona.append(style)
                if len(persona) >= limit:
                    break
        for position, (item, preference) in enumerate(_personal_rows(db), 1):
            if len(personal) < limit and _match(query, item["text"]):
                personal.append({**item, "text": _clip(item["text"], query, 600)})
            if len(persona) < limit and preference and _match(query, preference):
                persona.append(
                    {
                        **item,
                        "kind": "candidate",
                        "text": preference,
                        "scope": "personal",
                        "account": None,
                        "group": None,
                        "speaker": None,
                    }
                )
            # A passive refresh need not classify years of personal history on
            # every page load. Explicit searches still reach older preferences.
            if len(personal) >= limit and (len(persona) >= limit or (not query and position >= 500)):
                break
        return {"personal": personal, "social": _social(db, query, limit), "persona": persona}


def _keys(payload, *fields):
    if set(payload) != {"action", *fields}:
        raise ValueError("记忆操作参数无效。")


def _save(db, scope, account, group, speaker, text, record_id=None, version=None):
    text = _safe(text, "交流偏好", 240)
    prior = db.execute(
        """SELECT id FROM longterm_style WHERE scope=? AND account=? AND grp=? AND speaker=? AND text=?""",
        (scope, account, group, speaker, text),
    ).fetchone()
    if prior:
        return prior["id"]
    return db.execute(
        """INSERT INTO longterm_style(scope,account,grp,speaker,text,record_id,version,created_at)
           VALUES(?,?,?,?,?,?,?,?)""",
        (scope, account, group, speaker, text, record_id, version, _now()),
    ).lastrowid


def _add(db, payload):
    scope = payload.get("scope")
    if scope == "personal":
        _keys(payload, "scope", "text")
        return _save(db, scope, "", "", "", payload["text"])
    if scope not in ("group", "speaker"):
        raise ValueError("交流偏好范围无效。")
    extra = ["speaker"] if scope == "speaker" else []
    _keys(payload, "scope", "text", "account", "group", *extra)
    account, group = _digest(payload["account"]), _digest(payload["group"])
    speaker = _digest(payload["speaker"]) if extra else ""
    if not db.execute(
        """SELECT 1 FROM longterm_group WHERE account=? AND grp=? AND (?='' OR speaker=?) LIMIT 1""",
        (account, group, speaker, speaker),
    ).fetchone():
        raise ValueError("没有对应的群聊来源。")
    return _save(db, scope, account, group, speaker, payload["text"])


def change(memory, payload):
    """Trusted UI writes only. Every operation is a single guarded transaction."""
    if not isinstance(payload, dict) or "action" not in payload:
        raise ValueError("记忆操作无效。")
    action = payload.get("action")
    with memory._db(write=True) as db:
        if action == "add":
            rid = _add(db, payload)
        elif action in ("confirm", "dismiss"):
            _keys(payload, "id", "version")
            rid = _number(payload["id"])
            version = _number(payload["version"], "版本")
            item, suggestion = next(_personal_rows(db, rid=rid), (None, None))
            if not suggestion or item["version"] != version:
                raise ValueError("原始记忆或身份已变化，请刷新后重试。")
            db.execute("INSERT INTO longterm_dismiss(record_id,version) VALUES(?,?)", (rid, version))
            if action == "confirm":
                rid = _save(db, "personal", "", "", "", suggestion, rid, version)
        elif action == "delete":
            _keys(payload, "id")
            rid = _number(payload["id"])
            if not db.execute("DELETE FROM longterm_style WHERE id=?", (rid,)).rowcount:
                raise KeyError(rid)
        elif action == "forget_group":
            from . import group_summary

            _keys(payload, "id")
            rid = _number(payload["id"])
            row = db.execute(
                "SELECT account,grp,speaker,event_id FROM longterm_group WHERE id=?", (rid,)
            ).fetchone()
            if not row:
                raise KeyError(rid)
            group_summary.forget_event(db, *row)
            db.execute("DELETE FROM longterm_group WHERE id=?", (rid,))
        elif action == "forget_scope":
            _keys(payload, "account", "group")
            return {"ok": True, **forget_scope(db, payload["account"], payload["group"])}
        else:
            raise ValueError("未知的记忆操作。")
    return {"ok": True, "id": rid}


_GENERIC = frozenset(
    [
        "最近",
        "时间",
        "计划",
        "准备",
        "事情",
        "今天",
        "明天",
        "昨天",
        "周末",
        "以前",
        "时候",
        "朋友",
        "群里",
        "群聊",
        "群友",
        "喜欢",
        "记得",
        "知道",
        "一下",
        "目前",
        "还有",
        "不是",
        "可以",
        "一直",
        "之前",
        "关于",
        "什么",
        "说过",
        "提到",
    ]
)


def context(memory, query, *, account=None, group=None, speaker=None):
    """Only the trusted owner or an exact group speaker may receive a projection."""
    query = _filter_query(query)
    scoped = any(x is not None for x in (account, group, speaker))
    scope = tuple(_digest(x) for x in (account, group, speaker)) if scoped else ("", "", "")
    with memory._db() as db:
        lines = []
        for item in _styles(db, scope):
            label = {"personal": "本人", "speaker": "该发言者", "group": "本群"}[item["scope"]]
            line = f"{label}交流偏好 " + json.dumps(item["text"], ensure_ascii=False)
            if len(lines) >= 4 or sum(map(len, lines)) + len(line) > 720:
                break
            lines.append(line)
        self_query = re.search(r"我|本人|自己|\b(?:my|me|myself)\b", query)
        if query and (scoped or not self_query or re.search(r"群|朋友|同事", query)):
            groups, members, evidence = {}, {}, []
            question = None if scoped else group_question(query)
            if not scoped:
                from . import topics

                evidence.extend(topics.context_lines(db, query, groups, members, question=question))
            for item in _groups(
                db, query, 3, scope=scope if scoped else None, dialogue=True, question=question
            ):
                label = "该群友"
                if not scoped:
                    # Keep people distinct in this retrieval, with no stable
                    # external identifiers or implicit links between groups.
                    pair = (item["account"], item["group"])
                    group_no = groups.setdefault(pair, len(groups) + 1)
                    member_no = members.setdefault((*pair, item["speaker"]), len(members) + 1)
                    label = f"群聊{group_no} 群友{member_no}（非本人）"
                day, clock = group_stamp(item["created_at"]).split()
                line = f"{day} {label}摘录（待核实，{clock} 北京时间） " + json.dumps(
                    item["text"], ensure_ascii=False
                )
                evidence.append((item["created_at"], line))
            if question:
                evidence.sort(key=lambda pair: pair[0], reverse=True)
            for _, line in evidence:
                if len("\n".join([*lines, line])) <= 1200:
                    lines.append(line)
        return "\n".join(lines)
