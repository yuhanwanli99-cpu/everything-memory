"""Durable deletion receipts. Never store text or a raw user/request identifier.

The live database carries the log for HA. A second copy, named by lineage, stays
outside database snapshots. Both participate in the deleting transaction. A WAL
crash can commit only one file, so startup verifies and unions both before reads.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from uuid import uuid4

_TABLES = {"record": "records", "style": "longterm_style", "topic": "group_topic"}
_KINDS = {*_TABLES, "chat", "summary", "group"}
_META = "erasure_meta(lineage TEXT PRIMARY KEY, checksum BLOB NOT NULL)"
_LOG = "erasure_log(kind TEXT NOT NULL, token BLOB NOT NULL, PRIMARY KEY(kind,token))"


def _require(ok):
    if not ok:
        raise sqlite3.DatabaseError("erasure_ledger_invalid")


def _checksum(lineage, events):
    digest = hashlib.sha256(lineage.encode("ascii"))
    for kind, token in sorted(events):
        _require(kind in _KINDS and isinstance(token, bytes) and len(token) == 32)
        digest.update(kind.encode("ascii") + b"\0" + token)
    return digest.digest()


def _read(db, schema="main"):
    meta = db.execute(f"SELECT lineage,checksum FROM {schema}.erasure_meta").fetchall()
    _require(len(meta) == 1)
    lineage, checksum = meta[0]
    _require(isinstance(lineage, str) and re.fullmatch("[a-f0-9]{32}", lineage))
    events = {tuple(row) for row in db.execute(f"SELECT kind,token FROM {schema}.erasure_log")}
    _require(checksum == _checksum(lineage, events))
    return lineage, events


def journal_path(database, lineage):
    _require(re.fullmatch("[a-f0-9]{32}", lineage))
    return Path(database).with_name(f".erasures-{lineage}.sqlite3")


def _initialize(db, schema, lineage, events):
    db.execute(f"CREATE TABLE {schema}.{_META}")
    db.execute(f"CREATE TABLE {schema}.{_LOG}")
    db.execute(f"INSERT INTO {schema}.erasure_meta VALUES(?,?)", (lineage, _checksum(lineage, events)))
    db.executemany(f"INSERT INTO {schema}.erasure_log VALUES(?,?)", events)


def _seed_copy(copy, *, drill):
    with closing(sqlite3.connect(Path(copy).resolve().as_uri() + "?mode=ro", uri=True)) as src:
        src.execute("PRAGMA trusted_schema=OFF")
        if not src.execute("SELECT 1 FROM sqlite_master WHERE name='erasure_meta'").fetchone():
            if drill:
                return  # Legacy archive
            raise sqlite3.DatabaseError("legacy_restore_requires_review")
        lineage, events = _read(src)
    path = journal_path(copy, lineage)
    if not drill and os.path.lexists(path):
        return  # Normal startup will verify the existing ledger and merge both logs.
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        staged = Path(folder) / "receipts"
        staged.touch(mode=0o600, exist_ok=False)
        with closing(sqlite3.connect(staged)) as dst, dst:
            _initialize(dst, "main", lineage, events)
        os.link(staged, path)


def seed_drill(copy):
    """Bootstrap only an isolated, disposable verification copy. Never publish it."""
    _seed_copy(copy, drill=True)


def _attach(db, path):
    if path.is_symlink() or not path.is_file():
        raise sqlite3.DatabaseError("erasure_ledger_missing")
    db.execute("ATTACH DATABASE ? AS receipts", (str(path),))
    _require(db.execute("PRAGMA receipts.quick_check").fetchone()[0] == "ok")


def register(db):
    def token(*parts):
        return hashlib.sha256("".join(parts).encode()).digest()

    db.create_function("erasure_digest", -1, token, deterministic=True)


def _triggers(db, *, initial):
    # Integer keys can be reused after rolling back to an older snapshot. Keep
    # random, immutable identities for records that have no stable upstream ID.
    db.execute("""CREATE TABLE IF NOT EXISTS erasure_keys(
                  kind TEXT, item INTEGER, token BLOB NOT NULL, PRIMARY KEY(kind,item)) WITHOUT ROWID""")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS erasure_token ON erasure_keys(kind,token)")
    for kind, table in _TABLES.items():
        if initial:
            db.execute(f"INSERT INTO erasure_keys SELECT ?,id,randomblob(32) FROM {table}", (kind,))
        _require(
            db.execute(
                f"""SELECT 1 FROM {table} t LEFT JOIN erasure_keys k
            ON k.item=t.id AND k.kind=? WHERE k.item IS NULL OR length(k.token)<>32 LIMIT 1""",
                (kind,),
            ).fetchone()
            is None
        )
        _require(
            db.execute(
                f"""SELECT 1 FROM erasure_keys k LEFT JOIN {table} t ON k.item=t.id
            WHERE k.kind=? AND t.id IS NULL LIMIT 1""",
                (kind,),
            ).fetchone()
            is None
        )
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS track_{kind} AFTER INSERT ON {table} BEGIN
            INSERT INTO erasure_keys VALUES('{kind}',NEW.id,randomblob(32));
        END""")
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS erase_{kind} AFTER DELETE ON {table} BEGIN
            SELECT RAISE(ABORT,'erasure_key_missing') WHERE NOT EXISTS (
                SELECT 1 FROM erasure_keys WHERE kind='{kind}' AND item=OLD.id);
            INSERT OR IGNORE INTO erasure_log SELECT kind,token FROM erasure_keys
                WHERE kind='{kind}' AND item=OLD.id;
            DELETE FROM erasure_keys WHERE kind='{kind}' AND item=OLD.id;
        END""")
    for kind, table in (("chat", "forgotten_chat_requests"), ("group", "forgotten_group_events")):
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS erase_{kind} AFTER INSERT ON {table} BEGIN
            INSERT OR IGNORE INTO erasure_log VALUES('{kind}',NEW.digest);
        END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS erase_quote AFTER DELETE ON longterm_group BEGIN
        INSERT OR IGNORE INTO erasure_log VALUES('group',
            erasure_digest(OLD.account,OLD.grp,OLD.speaker,OLD.event_id));
    END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS erase_summary AFTER UPDATE OF memory_id ON chat_turns
        WHEN OLD.memory_id IS NOT NULL AND NEW.memory_id IS NULL BEGIN
            INSERT OR IGNORE INTO erasure_log VALUES('summary',erasure_digest(OLD.request_id));
    END""")


def _replay(db, missing):
    # All normal deletion cascades (history, FTS, vectors, stale replies, QQ
    # sessions and related topic references) must also run on restored data.
    db.execute("CREATE TEMP TABLE pending_erasure(kind,token,PRIMARY KEY(kind,token)) WITHOUT ROWID")
    db.executemany("INSERT INTO pending_erasure VALUES(?,?)", missing)
    for kind, table in _TABLES.items():
        db.execute(
            f"""DELETE FROM {table} WHERE id IN (
            SELECT item FROM erasure_keys k JOIN pending_erasure p USING(kind,token)
            WHERE k.kind=?)""",
            (kind,),
        )
    if any(k in ("summary", "chat") for k, _ in missing):
        db.execute("""INSERT OR IGNORE INTO forgotten_chat_requests
                      SELECT token FROM pending_erasure WHERE kind='chat'""")
        # A snapshot may predate the summarizer finishing a now-deleted memory.
        match = """erasure_digest(request_id) IN (
                   SELECT token FROM pending_erasure WHERE kind IN ('summary','chat'))"""
        db.execute(f"DELETE FROM records WHERE id IN (SELECT memory_id FROM chat_turns WHERE {match})")
        db.execute(f"""UPDATE chat_turns SET summary_status='disabled',lease_token=NULL,lease_until=NULL,
                       summary=NULL,quote=NULL,error=NULL WHERE {match}""")
        db.execute("""DELETE FROM chat_turns WHERE erasure_digest(request_id) IN
                      (SELECT token FROM pending_erasure WHERE kind='chat')""")
    if any(k == "group" for k, _ in missing):
        events = "SELECT token FROM pending_erasure WHERE kind='group'"
        db.execute(f"INSERT OR IGNORE INTO forgotten_group_events {events}")
        db.execute(f"DELETE FROM group_summary_queue WHERE digest IN ({events})")
        db.execute(f"""DELETE FROM longterm_group WHERE
                       erasure_digest(account,grp,speaker,event_id) IN ({events})""")
    db.execute("INSERT OR IGNORE INTO erasure_log SELECT * FROM pending_erasure")
    _require(db.execute("PRAGMA foreign_key_check").fetchone() is None)
    for table in ("memory_fts", "longterm_group_fts", "group_topic_fts"):
        db.execute(f"INSERT INTO {table}({table}) VALUES('integrity-check')")


def _publish(db, lineage):
    events = {tuple(row) for row in db.execute("SELECT kind,token FROM erasure_log")}
    checksum = _checksum(lineage, events)
    db.execute("INSERT OR IGNORE INTO receipts.erasure_log SELECT * FROM main.erasure_log")
    for schema in ("main", "receipts"):
        db.execute(f"UPDATE {schema}.erasure_meta SET checksum=?", (checksum,))
    _require(_read(db, "receipts") == (lineage, events))


def prepare_promotion(database):
    """Allow one seed from the exact image authorized by the HA handoff."""
    if os.environ.get("EVERYTHING_HA_NODE") != "standby" or database.name != "personal.sqlite3":
        return
    marker = database.with_name(".ha-erasure-seed")
    if not marker.is_file():
        return
    with database.open("rb") as stream:
        expected = json.loads(marker.read_bytes())["sha"]
        _require(hashlib.file_digest(stream, "sha256").hexdigest() == expected)
    _require(not any(os.path.lexists(str(database) + ext) for ext in ("-wal", "-journal")))
    # Publish the independent file before switching to WAL (which changes the SHA).
    _seed_copy(database, drill=False)
    marker.unlink(missing_ok=True)


def startup(db, database):
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='erasure_meta'").fetchone()
    if not exists:
        # Migrate old live databases once. Their existing QQ tombstones remain useful.
        _require(
            not db.execute(
                "SELECT 1 FROM sqlite_master WHERE name IN ('erasure_log','erasure_keys')"
            ).fetchone()
        )
        if os.environ.get("EVERYTHING_RECOVERED") == "1":
            raise sqlite3.DatabaseError("legacy_restore_requires_review")
        lineage = uuid4().hex
        events = {("chat", r[0]) for r in db.execute("SELECT digest FROM forgotten_chat_requests")}
        events.update(("group", r[0]) for r in db.execute("SELECT digest FROM forgotten_group_events"))
        _initialize(db, "main", lineage, events)
    else:
        lineage, events = _read(db)
    _triggers(db, initial=not exists)
    path = journal_path(database, lineage)
    create = not exists
    if create:
        path.touch(mode=0o600, exist_ok=False)
    _attach(db, path)
    if create:
        _initialize(db, "receipts", lineage, events)
    other, receipts = _read(db, "receipts")
    _require(other == lineage)
    if missing := receipts - events:
        _replay(db, missing)
    if events != receipts:
        _publish(db, lineage)
    return path


def last_event(db):
    return db.execute("SELECT coalesce(max(rowid),0) FROM erasure_log").fetchone()[0]


def publish_changes(db, journal, previous):
    if previous == last_event(db):
        return
    _attach(db, journal)
    lineage, receipts = _read(db, "receipts")
    _require(db.execute("SELECT lineage FROM erasure_meta").fetchone()[0] == lineage)
    # A concurrently opened second copy must be reopened to apply newer receipts.
    events = {tuple(row) for row in db.execute("SELECT kind,token FROM erasure_log")}
    _require(receipts <= events)
    _publish(db, lineage)


def main():
    """Run offline on the installed image after verification and before serving."""
    import sys

    from .memory import Memory

    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_file():
        return 2
    try:
        Memory(sys.argv[1])
    except (OSError, ValueError, sqlite3.Error):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
