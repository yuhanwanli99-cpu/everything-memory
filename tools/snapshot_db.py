"""Create or check an Everything SQLite snapshot using only the standard library.

    python tools/snapshot_db.py SOURCE DEST
    python tools/snapshot_db.py --check SOURCE

Stop writers before the final cutover. A live backup includes committed WAL pages
as of the read transaction. The reported SHA-256 always covers the named main
file only, so compare hashes on the closed, standalone snapshot before startup.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path

TABLES = (
    "records",
    "history",
    "chunks",
    "memory_fts",
    "chat_turns",
    "chat_refs",
    "forgotten_chat_requests",
    "qq_chat_sessions",
    "qq_chat_attempts",
)
STATUSES = ("pending", "processing", "failed", "done", "skipped", "disabled")
SIDECARS = ("-wal", "-shm", "-journal")


class SnapshotError(Exception):
    """Only constant, non-sensitive diagnostic codes may be shown to the caller."""


def _group_rows(db, names):
    # Keep the signed DR manifest's rows field stable. Older databases can predate
    # either group feature, but an incomplete family must not pass as an empty one.
    counts = {}
    for source, index, related in (
        ("longterm_group", "longterm_group_fts", set()),
        ("group_topic", "group_topic_fts", {"group_topic_ref", "group_topic_source"}),
    ):
        family = {source, index, *related}
        if family.isdisjoint(names):
            continue
        if not family <= names:
            raise SnapshotError("group_schema")
        counts[source] = db.execute(f"SELECT count(*) FROM {source}").fetchone()[0]
        if (
            counts[source] != db.execute(f"SELECT count(*) FROM {index}").fetchone()[0]
            or db.execute(f"SELECT id FROM {source} EXCEPT SELECT rowid FROM {index} LIMIT 1").fetchone()
        ):
            raise SnapshotError("group_fts_check")
    # Foreign keys alone cannot catch a missing citation, a cross-group
    # reference, or an interaction that now has only one speaker.
    if (
        "group_topic" in counts
        and db.execute(
            """SELECT 1 FROM group_topic t LEFT JOIN group_topic_ref r ON r.topic_id=t.id
           LEFT JOIN group_topic_source s ON s.id=r.source_id
           GROUP BY t.id HAVING count(s.id)<2 OR min(r.position)<>1
           OR max(r.position)<>count(*) OR count(DISTINCT r.position)<>count(*)
           OR max(s.account<>t.account OR s.grp<>t.grp)
           OR count(DISTINCT s.speaker)<>count(DISTINCT r.member)
           OR t.source_key IS NOT (SELECT group_concat(source_id) FROM (
               SELECT source_id FROM group_topic_ref WHERE topic_id=t.id ORDER BY position))
           OR (t.kind='relation' AND count(DISTINCT s.speaker)<2) LIMIT 1"""
        ).fetchone()
    ):
        raise SnapshotError("group_reference_check")
    for table in ("group_topic_source", "group_summary_queue"):
        if table in names:
            counts[table] = db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
    return counts


def _check_secondary_routes(db, names):
    # A missing dispatch makes both chat_channels and its parent thread look
    # like web data. Check the reserved namespace against the raw tables first.
    if "secondary_dispatch" not in names:
        if db.execute(
            "SELECT 1 FROM chat_turns WHERE request_id GLOB 'secondary-v1:*' LIMIT 1"
        ).fetchone():
            raise SnapshotError("secondary_route_check")
        return  # Pre-bridge database.
    # Earlier releases allowed web continuations. Only bridge turns must
    # retain a nonempty owner scope, identical throughout their thread.
    if db.execute(
        """SELECT 1 FROM chat_turns t
           LEFT JOIN secondary_dispatch d ON d.request_id=t.request_id
           LEFT JOIN qq_chat_sessions q ON q.thread_id=t.thread_id
           WHERE t.request_id GLOB 'secondary-v1:*'
           GROUP BY t.thread_id
           HAVING count(DISTINCT d.scope)<>1 OR count(q.peer)>0
              OR max(d.guest IS NOT 0 OR typeof(d.scope)<>'blob' OR length(d.scope)=0)
           LIMIT 1"""
    ).fetchone():
        raise SnapshotError("secondary_route_check")


def _inspect(db):
    if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
        raise SnapshotError("integrity_check")
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise SnapshotError("foreign_key_check")
    names = {r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    if not names.issuperset(TABLES):
        raise SnapshotError("unexpected_schema")
    rows = {t: db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in TABLES}
    if (
        rows["chunks"] != rows["memory_fts"]
        or db.execute("SELECT id FROM chunks EXCEPT SELECT rowid FROM memory_fts LIMIT 1").fetchone()
    ):
        raise SnapshotError("fts_check")
    if db.execute(
        """SELECT 1 FROM qq_chat_sessions q JOIN chat_turns t ON t.id=q.first_turn
           WHERE t.thread_id<>q.thread_id LIMIT 1"""
    ).fetchone():
        raise SnapshotError("qq_session_check")
    _check_secondary_routes(db, names)
    # Check each queue invariant directly, including a partially cleared lease.
    if db.execute(
        """SELECT 1 FROM chat_turns WHERE (summary_status='done')<>(memory_id IS NOT NULL)
           OR (summary_status='processing')<>(lease_token IS NOT NULL)
           OR (summary_status='processing')<>(lease_until IS NOT NULL) LIMIT 1"""
    ).fetchone():
        raise SnapshotError("summary_check")
    statuses = dict.fromkeys(STATUSES, 0)
    for status, count in db.execute(
        "SELECT summary_status,count(*) FROM chat_turns GROUP BY summary_status"
    ):
        if status not in statuses:
            raise SnapshotError("unknown_summary_status")
        statuses[status] = count
    return {
        "ok": True,
        "integrity_check": "ok",
        "foreign_key_check": "ok",
        "rows": rows,
        "group_rows": _group_rows(db, names),
        "summary_status": statuses,
    }


def _reader(path):
    # mode=ro fails closed for a missing source and still includes a live WAL.
    return sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=15)


def _check(path):
    with closing(_reader(path)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN")
        result = _inspect(db)
        with path.open("rb") as stream:
            result["bytes"] = os.fstat(stream.fileno()).st_size
            digest = hashlib.sha256()
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
            result["sha256"] = digest.hexdigest()
        try:
            result["wal_bytes"] = Path(str(path) + "-wal").stat().st_size
        except FileNotFoundError:
            result["wal_bytes"] = 0
    return result


def _guard_destination(path):
    if not path.parent.is_dir() or path.name.lower().endswith(SIDECARS):
        raise SnapshotError("invalid_destination")
    # A dangling symlink or stale journal is also unsafe to reuse.
    if any(os.path.lexists(str(path) + suffix) for suffix in ("", *SIDECARS)):
        raise SnapshotError("destination_exists")


def snapshot(source: Path, destination: Path | None = None):
    if not source.is_file():
        raise SnapshotError("invalid_source")
    source = source.resolve(strict=True)
    if destination is None:
        return _check(source)
    destination = destination.absolute()
    _guard_destination(destination)
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".snapshot-") as folder:
        staged = Path(folder) / "snapshot.sqlite3"
        staged.touch(mode=0o600, exist_ok=False)
        with closing(_reader(source)) as src, closing(sqlite3.connect(staged)) as dst:
            # Pin a consistent snapshot even when other connections keep committing.
            src.execute("BEGIN")
            src.execute("SELECT count(*) FROM sqlite_schema").fetchone()
            src.backup(dst, pages=256)
            if dst.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
                raise SnapshotError("journal_mode")
        result = _check(staged)
        if any(Path(str(staged) + suffix).exists() for suffix in SIDECARS):
            raise SnapshotError("incomplete_snapshot")
        _guard_destination(destination)
        # Publish only after verification. Both operations fail if another caller won.
        if os.name == "nt":
            os.rename(staged, destination)
        else:
            os.link(staged, destination)
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(usage="%(prog)s SOURCE DEST | %(prog)s --check SOURCE")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path, nargs="?")
    args, extra = parser.parse_known_args(argv)
    if extra or args.check != (args.destination is None):
        parser.error("provide SOURCE DEST or --check SOURCE")
    try:
        result = snapshot(args.source, args.destination)
    except (SnapshotError, OSError, sqlite3.Error, UnicodeError) as exc:
        # SQLite diagnostics may include private paths, schema or record values.
        code = str(exc) if isinstance(exc, SnapshotError) else "sqlite_or_file_error"
        print(json.dumps({"ok": False, "error": code}), file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
