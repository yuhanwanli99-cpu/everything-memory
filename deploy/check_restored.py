"""Offline restore drill. Run python -m deploy.check_restored restored.sqlite3."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path

from tools.snapshot_db import SIDECARS, snapshot

ROOT = Path(__file__).resolve().parents[1]


def require(condition):
    if not condition:
        raise ValueError()


def standalone(source):
    path = Path(source).absolute()
    reserved = {"personal.sqlite3", "demo.sqlite3"}
    require(path.name.casefold() not in reserved)
    require(not any(p.is_symlink() or p.is_junction() for p in (path, *path.parents)))
    require(path.is_file() and path.stat().st_nlink == 1)
    path = path.resolve(strict=True)
    require(path.name.casefold() not in reserved)
    require(not any(os.path.lexists(str(path) + suffix) for suffix in SIDECARS))
    # SQLite mode=ro can create WAL sidecars. Only accept standalone rollback-mode exports.
    with path.open("rb") as stream:
        header = stream.read(20)
        require(header[:16] == b"SQLite format 3\0" and header[18:20] == b"\x01\x01")
    return path


def _group_documents(db, table):
    if table == "longterm_group":
        # A model-generated summary must never contribute to the quote index.
        yield from db.execute(
            """SELECT g.id,g.quote,f.terms FROM longterm_group g
               JOIN longterm_group_fts f ON f.rowid=g.id"""
        )
        return
    for key, title, summary, terms in db.execute(
        """SELECT t.id,t.title,t.summary,f.terms FROM group_topic t
           JOIN group_topic_fts f ON f.rowid=t.id"""
    ):
        refs = db.execute(
            """SELECT s.text FROM group_topic_ref r JOIN group_topic_source s ON s.id=r.source_id
               WHERE r.topic_id=? ORDER BY r.position""",
            (key,),
        )
        yield key, " ".join([title, summary, *(text for (text,) in refs)]), terms


def _check_group_indexes(db, group_rows):
    from everything.memory import _terms

    for table in ("longterm_group", "group_topic"):
        if table not in group_rows:
            continue
        index = table + "_fts"
        db.execute(f"INSERT INTO {index}({index}) VALUES('integrity-check')")
        checked = 0
        probed = False
        for key, text, terms in _group_documents(db, table):
            expected = dict.fromkeys(_terms(text, index=True))
            require(terms == " ".join(expected))
            # MATCH exercises the inverted index, not just the stored terms column.
            # Punctuation-only documents have no token to probe.
            if expected and not probed:
                term = next(iter(expected))
                require(
                    db.execute(
                        f"SELECT 1 FROM {index} WHERE {index} MATCH ? AND rowid=?",
                        (f'"{term}"', key),
                    ).fetchone()
                )
                probed = True
            checked += 1
        require(checked == group_rows[table])


def check_indexes(path, counts, group_rows):
    import numpy as np

    from everything.encoder import LocalEncoder
    from everything.memory import _split, _terms

    # Check the copy before Memory startup has a chance to fill missing embeddings.
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("INSERT INTO memory_fts(memory_fts) VALUES('integrity-check')")
        checked = 0
        for key, text in db.execute("SELECT id,text FROM records"):
            require(bool(text.strip()))
            chunks = db.execute(
                """SELECT c.excerpt,c.model,c.embedding,f.terms FROM chunks c
                   JOIN memory_fts f ON f.rowid=c.id WHERE c.record_id=? ORDER BY c.id""",
                (key,),
            )
            for expected, (excerpt, model, blob, terms) in zip(_split(text), chunks, strict=True):
                require(excerpt == expected and terms == " ".join(_terms(excerpt, index=True)))
                require(model == LocalEncoder.name and isinstance(blob, bytes) and len(blob) == 2048)
                vector = np.frombuffer(blob, dtype="<f4")
                require(np.isfinite(vector).all() and abs(float(np.linalg.norm(vector)) - 1) < 0.001)
                checked += 1
        require(checked == counts["chunks"])
        _check_group_indexes(db, group_rows)
    return checked


def check_records(path, counts, done):
    from everything.conversations import Conversations
    from everything.runtime import open_memory

    memory = open_memory(path)
    require(memory.encoder is not None and memory.count() == counts["records"])
    chats = Conversations(memory)
    threads = chats.threads()
    # The archive includes the entire SQLite file. Verify the additional
    # companion tables on the isolated copy without emitting any personal data.
    from everything import care, identity, people

    graph = people.snapshot(memory)
    state = identity.status(memory)
    queue = care.snapshot(memory)
    require(any(person["id"] == 0 for person in graph["people"]))
    recipients = {t["id"] for t in threads if t.get("channel") == "qq"}
    require(all(state[k] is None or state[k] in recipients for k in ("thread_id", "pending_thread_id")))
    require(not queue["qq_push"] or state["thread_id"] in recipients)
    with memory._db() as db:
        require(
            not db.execute("""SELECT 1 FROM people_relation g LEFT JOIN records r ON g.record_id=r.id
                WHERE r.id IS NULL OR g.version<>r.version OR r.target_id IS NOT NULL LIMIT 1""").fetchone()
        )
        require(
            not db.execute("""SELECT 1 FROM care_items c LEFT JOIN records r ON r.id=c.source_id
                WHERE r.id IS NULL OR r.target_id IS NOT NULL OR c.inbox_only NOT IN (0,1)
                OR c.delivery NOT IN ('sent','attempted','failed') LIMIT 1""").fetchone()
        )
    require(sum(t.get("channel") == "qq" for t in threads) == counts["qq_chat_sessions"])
    # Conversations.get intentionally shows corrections in place of the first summary.
    with closing(sqlite3.connect(path)) as db:
        summaries = dict(db.execute("SELECT id,summary FROM chat_turns WHERE summary_status='done'"))
    checked = qq_turns = turns = 0
    for thread in threads:
        group = chats.get(thread["id"])
        require(group.get("channel") == thread.get("channel"))
        require(len(group["turns"]) == thread["turn_count"])
        for turn in group["turns"]:
            turns += 1
            qq_turns += turn.get("channel") == "qq"
            secondary = turn["request_id"].startswith("secondary-v1:")
            require(secondary == (turn.get("channel") == "secondary"))
            # Earlier releases allowed web replies in secondary threads. Keep
            # their actual provenance without accepting a lost bridge mapping.
            legacy_web = (
                thread.get("channel") == "secondary" and turn.get("channel") is None and not secondary
            )
            require(legacy_web or turn.get("channel") == thread.get("channel"))
            if turn["summary_status"] != "done":
                continue
            record = memory.get(turn["memory_id"])
            origin = record["conversation"]
            require(origin["turn_id"] == turn["id"] and origin["thread_id"] == thread["id"])
            require(origin.get("channel") == turn.get("channel"))
            quote = turn["quote"]
            require(quote and quote == origin["quote"] and quote in turn["user"])
            original = record["history"][-1] if record["version"] > 1 else record
            require(original["version"] == 1 and quote in original["text"])
            summary = summaries[turn["id"]]
            require(summary and summary.strip() and summary in original["text"])
            require(turn["summary"] and turn["summary"] in record["text"])
            checked += 1
    require(checked == done and turns == counts["chat_turns"])
    with closing(sqlite3.connect(path)) as db:
        row = db.execute(
            """SELECT r.id FROM memory_state r LEFT JOIN chat_turns t ON t.memory_id=r.id
               LEFT JOIN qq_chat_sessions q ON q.thread_id=t.thread_id WHERE r.is_current
               ORDER BY (q.thread_id IS NOT NULL AND r.version=1) DESC,
                        (t.id IS NOT NULL AND r.version=1) DESC,t.id DESC,r.id DESC LIMIT 1"""
        ).fetchone()
    require(bool(row) == bool(counts["records"]))
    return qq_turns, memory.get(row[0]) if row else None


def _profile_rows(path):
    # Count user-defined content after additive schema migration on the copy.
    # Exclude the built-in owner, migration markers and deletion receipts.
    # These counts are separate from the signed backup manifest's rows.
    with closing(sqlite3.connect(path)) as db:
        rows = {
            "people_person": db.execute("SELECT count(*) FROM people_person WHERE id<>0").fetchone()[0]
        }
        for table in (
            "people_alias",
            "people_relation",
            "longterm_style",
            "plugin_settings",
            "care_items",
            "secondary_owner",
            "group_controls",
            "official_intake",
        ):
            rows[table] = db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
    return rows


def _check_search_page(path, query, hits):
    from everything.runtime import open_memory

    # The ID checked by memory_get need not rank in the first 100 results.
    # Compare the actual page with local retrieval, including the provenance
    # of each passage, without exposing the original text of revised records.
    expected = {r["id"]: r for r in open_memory(path).search(query, limit=100)}
    require(hits and len(hits) == len(expected) and {h["id"] for h in hits} == expected.keys())
    require(any(hit["semantic_score"] is not None for hit in hits))
    for hit in hits:
        row = expected[hit["id"]]
        require(hit["excerpt"] == row["excerpt"] and hit["excerpt"] in row["text"])
        require(hit["semantic_score"] == row["semantic_score"])
        require(hit.get("conversation") == row.get("conversation"))


async def check_mcp(path, record):
    from mcp import Client, StdioServerParameters

    transport = StdioServerParameters(
        command=sys.executable,
        args=["-B", "-X", "utf8", "-m", "everything.mcp_server", "--read-only", "--db", str(path)],
        cwd=ROOT,
    )
    async with Client(transport, read_timeout_seconds=45) as client:
        tools = (await client.list_tools()).tools
        require(
            {t.name for t in tools} == {"memory_get", "memory_search", "memory_review", "memory_answer"}
        )
        require(all(t.annotations.read_only_hint for t in tools))
        query = "恢复检查"
        if record:
            got = await client.call_tool("memory_get", {"id": record["id"]})
            require(not got.is_error and got.structured_content == record)
            query = record["text"][:300].strip()
        result = await client.call_tool(
            "memory_search", {"query": query, "include_questions": True, "limit": 100}
        )
        require(not result.is_error)
        hits = result.structured_content["results"]
        if not record:
            require(not hits)
            return
        _check_search_page(path, query, hits)


def check(source):
    stage = "source"
    try:
        path = standalone(source)
        stage = "snapshot"
        report = snapshot(path)
        counts = report["rows"]
        with tempfile.TemporaryDirectory(prefix="everything-restore-") as temp:
            copy = Path(temp) / "isolated.sqlite3"
            shutil.copyfile(path, copy)
            with copy.open("rb") as stream:
                require(hashlib.file_digest(stream, "sha256").hexdigest() == report["sha256"])
            stage = "indexes"
            vectors = check_indexes(copy, counts, report["group_rows"])
            stage = "records"
            from everything.erasure import seed_drill

            seed_drill(copy)
            qq_turns, record = check_records(copy, counts, report["summary_status"]["done"])
            profiles = _profile_rows(copy)
            stage = "mcp"
            asyncio.run(check_mcp(copy, record))
        return dict(
            report,
            bge_vectors=vectors,
            fts_ok=True,
            qq_turns=qq_turns,
            mcp_read_only=True,
            mcp_get=bool(record),
            mcp_search=True,
            mcp_qq=bool(record and record.get("channel") == "qq"),
            profile_rows=profiles,
            empty=not (
                record
                or counts["chat_turns"]
                or any(report["group_rows"].values())
                or any(profiles.values())
            ),
        )
    except Exception:  # noqa: BLE001 - never print a database row, user text, or a subprocess error
        return {"ok": False, "error": stage}


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    with open(os.devnull, "w") as sink, redirect_stderr(sink), redirect_stdout(sink):
        result = check(args[0]) if len(args) == 1 else {"ok": False, "error": "usage"}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
