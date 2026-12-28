"""Read models and explicit removal for local, evidence-backed group digests."""

from __future__ import annotations

import json
import re

from . import group_summary, longterm, topic_store
from .memory import _number, query_terms

_PAGE = 50
_KINDS = {"topic", "relation", "all"}
_COLS = """t.id,t.kind,t.title,t.summary,t.grp AS 'group',t.account,t.created_at,
           t.started_at AS first_at,t.ended_at AS last_at,
           EXISTS(SELECT 1 FROM official_intake i WHERE i.account=t.account) AS official,
           (SELECT count(*) FROM group_topic_ref r WHERE r.topic_id=t.id) AS source_count,
           (SELECT count(DISTINCT member) FROM group_topic_ref r WHERE r.topic_id=t.id) AS member_count"""


def _cursor(before):
    if before is None:
        return 2**63 - 1
    if not isinstance(before, str) or not re.fullmatch(r"[1-9]\d{0,18}", before):
        raise ValueError("分页位置无效。")
    return _number(int(before))


def _item(row):
    return {**row, "official": bool(row["official"])}


def _rows(db, query, kind, limit, *, before=None, ranked=False, dialogue=False, question=None):
    if kind not in _KINDS:
        raise ValueError("未知的归纳类型。")
    where, args = ["t.id < ?"], [_cursor(before)]
    if question:
        query = question.subject
        kind = question.kind
        if question.bounds:
            where.append("t.ended_at>=? AND t.ended_at<?")
            args.extend(question.bounds)
        if query:
            # The event may appear only in the cited text. A generic word such as
            # "开始" must never promote a newer, unrelated activity above this one.
            where.append("""EXISTS(SELECT 1 FROM group_topic_ref r
                         JOIN group_topic_source s ON s.id=r.source_id
                         WHERE r.topic_id=t.id AND instr(lower(s.text),?)>0)""")
            args.append(query)
    if kind != "all":
        where.append("t.kind=?")
        args.append(kind)
    sql = f"SELECT {_COLS} FROM group_topic t"
    # A late historical pull gets new IDs for old events. Only the management
    # screen paginates by arrival ID. Conversational recall needs source time.
    order = "t.ended_at DESC,t.id DESC" if ranked else "t.id DESC"
    if query:
        terms = [t for t in query_terms(query) if t.isalnum()]
        if dialogue:
            terms = [t for t in terms if len(t) >= 2 and t not in longterm._GENERIC]
        if not terms:
            return []
        sql += " JOIN group_topic_fts f ON f.rowid=t.id"
        where.append("group_topic_fts MATCH ?")
        args.append(" OR ".join('"' + t + '"' for t in terms))
        if ranked and not question:
            order = "f.rank,t.ended_at DESC,t.id DESC"
    sql += " WHERE " + " AND ".join(where) + " ORDER BY " + order + " LIMIT ?"
    return [_item(row) for row in db.execute(sql, (*args, limit))]


def _page(rows):
    return {"items": rows[:_PAGE], "has_more": len(rows) > _PAGE}


def overview(memory, model, *, query="", kind="all", before=None):
    with memory._db() as db:
        rows = _rows(db, longterm._filter_query(query), kind, _PAGE + 1, before=before)
    stats = topic_store.stats(memory)
    stats["waiting"] = stats.pop("pending")
    stats["originals"] = sum(stats[k] for k in ("waiting", "processing", "failed", "skipped", "done"))
    info = model.status()
    ready = (
        getattr(model, "local", False) is True
        and info.get("local") is True
        and info.get("ready") is True
    )
    return {**_page(rows), "stats": stats, "ready": ready}


def _source(row, member):
    return {
        "id": row["id"],
        "text": row["text"],
        "created_at": row["created_at"],
        "member": member,
        "full": not row["is_excerpt"],
        "history": row["original_at"] is not None,
        "original_at": row["original_at"],
    }


def _refs(db, rid):
    return db.execute(
        """SELECT s.id,s.speaker,s.text,s.created_at,s.is_excerpt,r.member,h.original_at
           FROM group_topic_ref r JOIN group_topic_source s ON s.id=r.source_id
           LEFT JOIN group_history_source h ON h.source_id=s.id
           WHERE r.topic_id=? ORDER BY r.position""",
        (rid,),
    ).fetchall()


def detail(memory, rid):
    with memory._db() as db:
        row = db.execute(f"SELECT {_COLS} FROM group_topic t WHERE t.id=?", (_number(rid),)).fetchone()
        if row is None:
            raise KeyError(rid)
        return {"item": _item(row), "sources": [_source(s, s["member"]) for s in _refs(db, rid)]}


def original(memory, rid):
    """Resolve a single-message social record. Its ID is not a source ID."""
    with memory._db() as db:
        row = db.execute(
            """SELECT s.*,h.original_at FROM longterm_group g JOIN group_topic_source s
               USING(account,grp,speaker,event_id) LEFT JOIN group_history_source h ON h.source_id=s.id
               WHERE g.id=?""",
            (_number(rid),),
        ).fetchone()
        if row is None:
            raise KeyError(rid)
        return {"source": _source(row, 1)}


def by_source(memory, source_id, *, query="", before=None):
    """Read the same speaker's evidence in one group from a single database snapshot."""
    source_id = _number(source_id)
    query, cutoff = longterm._filter_query(query), _cursor(before)
    with memory._db() as db:
        # Member numbers are local to a digest or a page. Resolve the actual scope
        # afresh on every request so erasing the anchor also invalidates pagination.
        scope = db.execute(
            "SELECT account,grp,speaker FROM group_topic_source WHERE id=?", (source_id,)
        ).fetchone()
        if scope is None:
            raise KeyError(source_id)
        rows = db.execute(
            """SELECT s.id,s.text,s.created_at,s.is_excerpt,h.original_at
               FROM group_topic_source s LEFT JOIN group_history_source h ON h.source_id=s.id
               WHERE s.account=? AND s.grp=? AND s.speaker=? AND s.id<?
                 AND (?='' OR instr(lower(s.text),?)>0)
               ORDER BY s.id DESC LIMIT ?""",
            (*scope, cutoff, query, query, _PAGE + 1),
        )
        return {"source_id": source_id, **_page([_source(row, 1) for row in rows])}


def originals(memory, *, query="", before=None):
    query = longterm._filter_query(query)
    with memory._db() as db:
        rows = db.execute(
            """SELECT s.*, h.original_at, EXISTS(SELECT 1 FROM official_intake i WHERE i.account=s.account) AS official
               FROM group_topic_source s LEFT JOIN group_history_source h ON h.source_id=s.id
               WHERE s.id<? AND (?='' OR instr(lower(s.text),?)>0)
               ORDER BY s.id DESC LIMIT ?""",
            (_cursor(before), query, query, _PAGE + 1),
        )
        items, members = [], {}
        for row in rows:
            pair = row["account"], row["grp"]
            mapping = members.setdefault(pair, {})
            number = mapping.setdefault(row["speaker"], len(mapping) + 1)
            items.append(
                {
                    **_source(row, number),
                    "group": pair[1],
                    "account": pair[0],
                    "official": bool(row["official"]),
                }
            )
    return _page(items)


def change(chat, body):
    if not isinstance(body, dict):
        raise ValueError("归纳操作无效。")  # noqa: TRY004 - mapped to a client error by the API
    memory = chat.memory
    action = body.get("action")
    if action in ("flush", "retry") and body.keys() == {"action"}:
        count = (
            topic_store.flush(memory)["queued"]
            if action == "flush"
            else topic_store.retry(memory)["retried"]
        )
        chat.wake.set()
    elif (
        action in ("delete", "forget_source")
        and body.keys() == {"action", "id", "confirm"}
        and body["confirm"] is True
    ):
        rid = _number(body["id"])
        with memory._db(write=True) as db:
            if action == "delete":
                count = db.execute("DELETE FROM group_topic WHERE id=?", (rid,)).rowcount
            else:
                row = db.execute(
                    "SELECT account,grp,speaker,event_id FROM group_topic_source WHERE id=?", (rid,)
                ).fetchone()
                if not row:
                    raise KeyError(rid)
                count = group_summary.forget_event(db, *row)
                db.execute(
                    "DELETE FROM longterm_group WHERE account=? AND grp=? AND speaker=? AND event_id=?",
                    tuple(row),
                )
            if not count:
                raise KeyError(rid)
    else:
        raise ValueError("请确认归纳操作和参数。")
    return {"ok": True, "count": count}


def _record(row):
    return {
        **{
            k: row[k]
            for k in (
                "id",
                "kind",
                "title",
                "created_at",
                "first_at",
                "last_at",
                "source_count",
                "member_count",
            )
        },
        "text": row["summary"],
        "source": "群聊 · 本地归纳（待核实）",
        "verified": False,
        "layer": "topics",
    }


def search(memory, query, limit=6):
    query = longterm._filter_query(query)
    with memory._db() as db:
        return [
            _record(row)
            for row in _rows(
                db, query, "all", limit, ranked=True, question=longterm.group_question(query)
            )
        ]


def evidence(memory, rid):
    result = detail(memory, rid)
    return {**_record(result["item"]), "sources": result["sources"]}


def context_lines(db, query, groups, members, *, question=None):
    """For the owner only. Group member numbers are local to a model window."""
    for row in _rows(db, query, "all", 2, ranked=True, dialogue=True, question=question):
        pair = row["account"], row["group"]
        number = groups.setdefault(pair, len(groups) + 1)
        labels = {
            s["member"]: members.setdefault((*pair, s["speaker"]), len(members) + 1)
            for s in _refs(db, row["id"])
        }
        text = row["title"] + " · " + row["summary"]

        def label(match, labels=labels):
            ident = labels.get(int(match.group(1)))
            return f"群友{ident}" if ident is not None else "群友"

        text = re.sub(r"群友\s*(\d+)", label, text)
        category = "互动线索" if row["kind"] == "relation" else "话题"
        stamp = longterm.group_stamp(row["last_at"])
        first = longterm.group_stamp(row["first_at"])
        if first[:10] != stamp[:10]:
            stamp = f"{first} 至 {stamp}"
        yield (
            row["last_at"],
            (
                f"{stamp} 北京时间 群聊{number} {category}（待核实，{row['source_count']}条出处） "
                + json.dumps(text, ensure_ascii=False)
            ),
        )
