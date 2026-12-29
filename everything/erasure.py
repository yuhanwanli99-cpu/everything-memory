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

HISTORICAL_CONSENT_VERSION = 1

_GRAPH = {"person": "people_person", "relation": "people_relation"}
_TABLES = {**_GRAPH, "record": "records", "style": "longterm_style", "topic": "group_topic"}
_REVOKE = {
    "unlink": (
        "UPDATE OF thread_id ON qq_identity",
        "OLD.thread_id IS NOT NULL AND OLD.thread_id IS NOT NEW.thread_id",
    ),
    "cancel_proof": (
        "UPDATE OF proof ON qq_identity",
        "OLD.proof IS NOT NULL AND OLD.proof IS NOT NEW.proof",
    ),
    "unpair": ("DELETE ON secondary_owner", "1"),
    "push_off": (
        "UPDATE OF push_for ON care_settings",
        "OLD.push_for IS NOT NULL AND NEW.push_for IS NULL",
    ),
    "care_off": ("UPDATE OF enabled ON care_settings", "OLD.enabled AND NOT NEW.enabled"),
    "history_off": ("UPDATE OF enabled ON history_control", "OLD.enabled AND NOT NEW.enabled"),
    "official_off": ("INSERT ON official_intake", "NOT NEW.enabled"),
}
_KINDS = {*_TABLES, *_REVOKE, "chat", "summary", "group", "query"}
_META = "erasure_meta(lineage TEXT PRIMARY KEY, checksum BLOB NOT NULL)"
_LOG = "erasure_log(kind TEXT NOT NULL, token BLOB NOT NULL, PRIMARY KEY(kind,token))"


def _require(ok):
    if not ok:
        raise sqlite3.DatabaseError("erasure_ledger_invalid")


def _checksum(lineage, events):
    digest = hashlib.sha256(lineage.encode("ascii"))
    for kind, token in sorted(events):
        _require(isinstance(kind, str) and (kind in _KINDS or re.fullmatch("pause:[0-9a-f]{64}", kind)))
        _require(isinstance(token, bytes) and len(token) == 32)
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


def register(db, *, live=True):
    def token(*parts):
        return hashlib.sha256("".join(parts).encode()).digest()

    db.create_function("erasure_digest", -1, token, deterministic=True)
    db.create_function("erasure_live", 0, lambda: live)


def _triggers(db, *, initial, lineage):
    # Integer keys can be reused after rolling back to an older snapshot. Keep
    # random, immutable identities for records that have no stable upstream ID.
    db.execute("""CREATE TABLE IF NOT EXISTS erasure_keys(
                  kind TEXT, item INTEGER, token BLOB NOT NULL, PRIMARY KEY(kind,item)) WITHOUT ROWID""")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS erasure_token ON erasure_keys(kind,token)")
    migrated = db.execute("SELECT 1 FROM sqlite_master WHERE name='erasure_profiles'").fetchone()
    db.execute(
        "CREATE TABLE IF NOT EXISTS erasure_profiles(version INTEGER PRIMARY KEY CHECK(version=1))"
    )
    if not migrated:
        db.execute("INSERT INTO erasure_profiles VALUES(1)")
    _require(db.execute("SELECT 1 FROM erasure_profiles WHERE version=1").fetchone() is not None)
    for kind, table in _TABLES.items():
        if initial:
            db.execute(f"INSERT INTO erasure_keys SELECT ?,id,randomblob(32) FROM {table}", (kind,))
        elif not migrated and kind in _GRAPH:
            # Two independently upgraded pre-migration snapshots must identify
            # the same existing row. New inserts always use fresh random tokens.
            db.execute(
                f"""INSERT INTO erasure_keys
                          SELECT ?,id,erasure_digest(?,?,CAST(id AS TEXT)) FROM {table}""",
                (kind, lineage, kind),
            )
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
    db.execute("""CREATE TRIGGER IF NOT EXISTS erase_query AFTER DELETE ON plugin_settings BEGIN
        INSERT OR IGNORE INTO erasure_log VALUES('query',erasure_digest('query:',OLD.id));
    END""")
    # Each withdrawal needs its own receipt, including after re-approval.
    # Only a one-way digest of the group scope is retained outside the snapshot.
    for kind, (event, condition) in _REVOKE.items():
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS revoke_{kind} AFTER {event}
            WHEN erasure_live() AND ({condition}) BEGIN
                INSERT INTO erasure_log VALUES('{kind}',randomblob(32));
            END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS revoke_scope AFTER INSERT ON group_controls
        WHEN erasure_live() AND NOT NEW.enabled AND NOT EXISTS(
            SELECT 1 FROM restored_group_pause WHERE digest=erasure_digest(NEW.account,NEW.grp)
        ) BEGIN
            INSERT INTO erasure_log VALUES('pause:' || lower(hex(erasure_digest(NEW.account,NEW.grp))),
                                          randomblob(32));
        END""")


def _withdraw(db, missing, *, historical_restore):
    """A verified HA handoff is a normal open. Only explicit historical
    restores invalidate even grants with no *known* subsequent withdrawal.
    """
    from . import identity

    kinds = {kind for kind, _ in missing}
    unlink = historical_restore or "unlink" in kinds
    if unlink:
        db.execute(f"""UPDATE qq_identity SET revision=revision+1,
            generation=generation+(thread_id IS NOT NULL),thread_id=NULL,confirmed_at=NULL,
            {identity._CANCEL} WHERE thread_id IS NOT NULL OR proof IS NOT NULL""")
    elif "cancel_proof" in kinds:
        db.execute(
            f"UPDATE qq_identity SET revision=revision+1,{identity._CANCEL} WHERE proof IS NOT NULL"
        )
    if unlink or "push_off" in kinds:
        db.execute("UPDATE care_settings SET push_for=NULL, rev=rev+1 WHERE push_for IS NOT NULL")
    if historical_restore or "care_off" in kinds:
        # An image predating the first preference edit has no row and defaults to on.
        db.execute("INSERT OR IGNORE INTO care_settings(id) VALUES(1)")
        db.execute("UPDATE care_settings SET enabled=0,rev=rev+1 WHERE enabled=1")
    if historical_restore or "unpair" in kinds:
        db.execute("DELETE FROM secondary_owner")
        db.execute("UPDATE secondary_dispatch SET expires=NULL WHERE guest=0 AND expires IS NOT NULL")
    if historical_restore or "history_off" in kinds:
        db.execute("UPDATE history_control SET enabled=0 WHERE enabled=1")
    if historical_restore or "official_off" in kinds:
        db.execute("UPDATE official_intake SET enabled=0 WHERE enabled=1")
    paused = [(bytes.fromhex(k[6:]),) for k in kinds if k.startswith("pause:")]
    if paused or historical_restore:
        db.executemany("INSERT OR IGNORE INTO restored_group_pause VALUES(?)", paused)
        # Materialize known scopes before replay erases their last source.
        db.execute(
            """INSERT OR REPLACE INTO group_controls(account,grp,enabled)
            SELECT account,grp,0 FROM (
              SELECT account,grp FROM group_controls UNION SELECT account,grp FROM group_summary_queue
              UNION SELECT account,grp FROM longterm_group)
            WHERE ? OR erasure_digest(account,grp) IN (SELECT digest FROM restored_group_pause)""",
            (historical_restore,),
        )


def _replay(db, missing):
    # All normal deletion cascades (history, FTS, vectors, stale replies, QQ
    # sessions and related topic references) must also run on restored data.
    db.execute("CREATE TEMP TABLE pending_erasure(kind,token,PRIMARY KEY(kind,token)) WITHOUT ROWID")
    db.executemany("INSERT INTO pending_erasure VALUES(?,?)", missing)
    from . import people

    affected = db.execute("""SELECT kind,item FROM erasure_keys JOIN pending_erasure USING(kind,token)
        WHERE kind IN ('person','relation')""").fetchall()
    for kind, item in affected:
        _require(item > 0)
        if kind == "person":
            people._invalidate(db, person=item)
        else:
            people._invalidate(db, edge=item)
    if affected:
        people._changed(db)
    if any(k == "query" for k, _ in missing):
        db.execute("""DELETE FROM plugin_settings WHERE erasure_digest('query:',id)
                      IN (SELECT token FROM pending_erasure WHERE kind='query')""")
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


def startup(db, database, *, historical_restore=False):
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='erasure_meta'").fetchone()
    if not exists:
        # Migrate old live databases once. Their existing QQ tombstones remain useful.
        _require(
            not db.execute(
                "SELECT 1 FROM sqlite_master WHERE name IN ('erasure_log','erasure_keys')"
            ).fetchone()
        )
        if historical_restore or os.environ.get("EVERYTHING_RECOVERED") == "1":
            raise sqlite3.DatabaseError("legacy_restore_requires_review")
        lineage = uuid4().hex
        events = {("chat", r[0]) for r in db.execute("SELECT digest FROM forgotten_chat_requests")}
        events.update(("group", r[0]) for r in db.execute("SELECT digest FROM forgotten_group_events"))
        _initialize(db, "main", lineage, events)
    else:
        lineage, events = _read(db)
    _triggers(db, initial=not exists, lineage=lineage)
    path = journal_path(database, lineage)
    create = not exists
    if create:
        path.touch(mode=0o600, exist_ok=False)
    _attach(db, path)
    if create:
        _initialize(db, "receipts", lineage, events)
    other, receipts = _read(db, "receipts")
    _require(other == lineage)
    missing = receipts - events
    if missing or historical_restore:
        # Replaying a withdrawal must never manufacture a new withdrawal
        # against another copy of this lineage. Cascading erasures still run.
        _withdraw(db, missing, historical_restore=historical_restore)
        if missing:
            _replay(db, missing)
    if events != receipts or historical_restore:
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

    verify_current = len(sys.argv) == 3 and sys.argv[1] == "--verify-current"
    if (not verify_current and len(sys.argv) != 2) or not Path(sys.argv[-1]).is_file():
        return 2
    try:
        Memory(sys.argv[-1], historical_restore=not verify_current)
    except (OSError, ValueError, sqlite3.Error):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
