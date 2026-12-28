"""Offline Everything replication for an authenticated, ordered binary transport.

Use one long-lived Source per private work directory. Its packet path stays valid
until the next prepare(). Retry failed deliveries independently of changed().
The receiver owns a private directory of *inactive* snapshots. Always inspect a
snapshot before copying it into a separate live database on promotion.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import sqlite3
import stat
import struct
import zlib
from contextlib import closing, contextmanager
from functools import wraps
from pathlib import Path

MAGIC = b"EVSQL01\n"
# magic, final bytes, page size, changed page count, base digest, final digest
HEADER = struct.Struct(">8sQII32s32s")
PAGE = struct.Struct(">II")  # zero-based page, stored length (raw if equal to the page size)
MAX_DB = 1 << 30
MAX_PACKET = MAX_DB + PAGE.size * (MAX_DB // 512) + HEADER.size
FULL = bytes(32)
SIDECARS = ("-wal", "-shm", "-journal")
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


class ReplicaError(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _require(ok, code="invalid_packet"):
    if not ok:
        raise ReplicaError(code)


def _guard(fn):
    @wraps(fn)
    def call(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except sqlite3.Error:
            raise ReplicaError("invalid_database") from None
        except zlib.error:
            raise ReplicaError("invalid_packet") from None
        except OSError:
            raise ReplicaError("io_error") from None

    return call


def previous(target):
    path = Path(target)
    return path.with_name(path.name + ".prev")


def _sync(folder):
    if os.name == "posix":
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


@contextmanager
def _lock(folder):
    _require(folder.is_dir() and not folder.is_symlink(), "unsafe_directory")
    if os.name == "posix":
        import fcntl

        _require(not folder.stat().st_mode & 0o077, "unsafe_directory")
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ReplicaError("busy") from None
            yield
        finally:
            os.close(fd)
    else:
        import msvcrt

        with (folder / ".replica.lock").open("a+b") as lock:
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise ReplicaError("busy") from None
            yield


def _regular(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "unsafe_file")
    return info


def _standalone(path):
    _require(not path.name.endswith(SIDECARS), "unsafe_file")
    _require(not any(os.path.lexists(str(path) + s) for s in SIDECARS), "sidecar")
    return _regular(path)


def _stamp(info):
    return (
        None
        if info is None
        else (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    )


@contextmanager
def _stage(path):
    # Stable names under the directory lock permit cleanup after a power loss.
    temp = path.with_name("." + path.name + ".replica-part")
    leftovers = [temp, *(Path(str(temp) + ext) for ext in SIDECARS)]
    for item in leftovers:
        if _regular(item):
            item.unlink()
    temp.touch(mode=0o600, exist_ok=False)
    try:
        yield temp
    finally:
        for item in leftovers:
            item.unlink(missing_ok=True)


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _check_indexes(db, names, rows):
    # The HA controller ships on its own, without the application or tools package.
    # Mirror the structural checks in snapshot_db while keeping the wire format stable.
    def count(table):
        if table in rows:
            return rows[table]
        return db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]

    for source, index, related in (
        ("chunks", "memory_fts", ()),
        ("longterm_group", "longterm_group_fts", ()),
        ("group_topic", "group_topic_fts", ("group_topic_ref", "group_topic_source")),
    ):
        family = {source, index, *related}
        if family.isdisjoint(names):
            continue  # Older images predate group storage.
        _require(family <= names, "unexpected_schema")
        _require(
            count(source) == count(index)
            and not db.execute(
                f"SELECT id FROM {source} EXCEPT SELECT rowid FROM {index} LIMIT 1"
            ).fetchone(),
            "fts_check",
        )
    if "group_topic" in names:
        _require(
            not db.execute(
                """SELECT 1 FROM group_topic t LEFT JOIN group_topic_ref r ON r.topic_id=t.id
                   LEFT JOIN group_topic_source s ON s.id=r.source_id
                   GROUP BY t.id HAVING count(s.id)<2 OR min(r.position)<>1
                   OR max(r.position)<>count(*) OR count(DISTINCT r.position)<>count(*)
                   OR max(s.account<>t.account OR s.grp<>t.grp)
                   OR count(DISTINCT s.speaker)<>count(DISTINCT r.member)
                   OR t.source_key IS NOT (SELECT group_concat(source_id) FROM (
                       SELECT source_id FROM group_topic_ref WHERE topic_id=t.id ORDER BY position))
                   OR (t.kind='relation' AND count(DISTINCT s.speaker)<2) LIMIT 1"""
            ).fetchone(),
            "group_reference_check",
        )


def _report(path, expected=None):
    info = _standalone(path)
    _require(info is not None, "missing")
    _require(0 < info.st_size <= MAX_DB, "size")
    with path.open("rb") as stream:
        head = stream.read(100)
    _require(
        len(head) == 100 and head[:16] == b"SQLite format 3\0" and head[18:20] == b"\1\1",
        "invalid_database",
    )
    page_size = 65536 if head[16:18] == b"\0\1" else int.from_bytes(head[16:18])
    _require(512 <= page_size <= 65536 and not page_size & (page_size - 1), "invalid_database")
    _require(info.st_size == int.from_bytes(head[28:32]) * page_size, "invalid_database")
    digest = _digest(path)
    _require(expected is None or digest == expected, "digest")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        _require(db.execute("PRAGMA integrity_check").fetchone() == ("ok",), "integrity_check")
        _require(not db.execute("PRAGMA foreign_key_check").fetchone(), "foreign_key_check")
        names = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        _require(names.issuperset(TABLES), "unexpected_schema")
        rows = {t: db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in TABLES}
        _check_indexes(db, names, rows)
        _require(
            not db.execute(
                """SELECT 1 FROM chat_turns WHERE (summary_status='done')<>(memory_id IS NOT NULL)
               OR (summary_status='processing')<>(lease_token IS NOT NULL)
               OR (summary_status='processing')<>(lease_until IS NOT NULL) LIMIT 1"""
            ).fetchone(),
            "summary_check",
        )
        _require(
            not db.execute(
                "SELECT 1 FROM qq_chat_sessions q JOIN chat_turns t ON t.id=q.first_turn "
                "WHERE t.thread_id<>q.thread_id LIMIT 1"
            ).fetchone(),
            "qq_session_check",
        )
        statuses = dict.fromkeys(STATUSES, 0)
        for status, count in db.execute(
            "SELECT summary_status,count(*) FROM chat_turns GROUP BY summary_status"
        ):
            _require(status in statuses, "summary_check")
            statuses[status] = count
    _require(_stamp(_standalone(path)) == _stamp(info), "target_changed")
    return {
        "ok": True,
        "sha256": digest,
        "db_bytes": info.st_size,
        "page_size": page_size,
        "rows": rows,
        "summary_status": statuses,
    }


@_guard
def inspect(target):
    return _report(Path(target).absolute())


def _packet(snapshot, prior, dest, meta, base):
    width = meta["page_size"]
    changed = 0
    with snapshot.open("rb") as source, dest.open("wb") as output:
        output.write(bytes(HEADER.size))
        for index in range(meta["db_bytes"] // width):
            data = source.read(width)
            _require(len(data) == width, "source_changed")
            if prior is not None and prior.read(width) == data:
                continue
            zipped = zlib.compress(data, level=1)
            stored = zipped if len(zipped) < width else data
            output.write(PAGE.pack(index, len(stored)))
            output.write(stored)
            changed += 1
        output.seek(0)
        output.write(
            HEADER.pack(
                MAGIC,
                meta["db_bytes"],
                width,
                changed,
                bytes.fromhex(base) if base else FULL,
                bytes.fromhex(meta["sha256"]),
            )
        )


class Source:
    """Keep data_version comparisons on the same read-only connection across polls."""

    @_guard
    def __init__(self, db_path, work_dir):
        self.path = Path(db_path).absolute()
        self.work = Path(work_dir).absolute()
        self.cache = self.work / "source.sqlite3"
        self.packet = self.work / "latest.packet"
        _require(self.path.parent.resolve() != self.work.resolve(), "unsafe_directory")
        self._db = None
        self._identity = self._version = None
        self._closed = False
        try:
            self._connect()
            self.work.mkdir(mode=0o700, parents=True, exist_ok=True)
        except BaseException:
            self.close()
            raise

    def _connect(self):
        _require(not self._closed, "closed")
        info = _regular(self.path)
        _require(info is not None and info.st_size > 0, "source_missing")
        identity = info.st_dev, info.st_ino
        if self._db is None or self._identity != identity:
            if self._db is not None:
                self._db.close()
                self._db = None
            self._db = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, isolation_level=None)
            self._db.execute("PRAGMA trusted_schema=OFF")
            self._db.execute("PRAGMA query_only=ON")
            self._identity, self._version = identity, None
        return self._db

    @_guard
    def changed(self):
        db = self._connect()
        return self._version != db.execute("PRAGMA data_version").fetchone()[0]

    def _snapshot(self, target):
        db = self._connect()
        # Read the version before copying so a commit during backup never goes unnoticed.
        version = db.execute("PRAGMA data_version").fetchone()[0]
        db.execute("BEGIN")
        try:
            db.execute("SELECT count(*) FROM sqlite_schema").fetchone()
            size = (
                db.execute("PRAGMA page_count").fetchone()[0]
                * db.execute("PRAGMA page_size").fetchone()[0]
            )
            _require(0 < size <= MAX_DB, "size")
            with closing(sqlite3.connect(target)) as dest:
                db.backup(dest, pages=512)
                _require(
                    dest.execute("PRAGMA journal_mode=DELETE").fetchone() == ("delete",), "journal_mode"
                )
        finally:
            db.rollback()
        return version, db

    @_guard
    def prepare(self, base_sha256=None):
        _require(
            base_sha256 is None
            or (isinstance(base_sha256, str) and re.fullmatch("[a-f0-9]{64}", base_sha256)),
            "invalid_base",
        )
        with _lock(self.work), _stage(self.cache) as fresh, _stage(self.packet) as packet:
            version, source = self._snapshot(fresh)
            meta = _report(fresh)
            cached = _standalone(self.cache)
            _regular(self.packet)
            if not cached or not base_sha256 or _digest(self.cache) != base_sha256:
                base_sha256 = None
            if base_sha256:
                with self.cache.open("rb") as prior:
                    _packet(fresh, prior, packet, meta, base_sha256)
            else:
                _packet(fresh, None, packet, meta, None)
            _require(self._connect() is source, "source_changed")
            fresh.replace(self.cache)
            packet.replace(self.packet)
            _sync(self.work)
            self._version = version
            return {
                **meta,
                "path": self.packet,
                "mode": "delta" if base_sha256 else "full",
                "base_sha256": base_sha256,
                "bytes": self.packet.stat().st_size,
            }

    def close(self):
        if self._db is not None:
            self._db.close()
        self._closed = True

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def _read_exact(stream, size):
    data = bytearray()
    while len(data) < size:
        block = stream.read(size - len(data))
        _require(block and len(block) <= size - len(data), "truncated")
        data.extend(block)
    return bytes(data)


def _unpack(stream, path, size, width, count):
    with path.open("r+b") as output:
        output.truncate(size)
        last = -1
        for _ in range(count):
            index, length = PAGE.unpack(_read_exact(stream, PAGE.size))
            _require(last < index < size // width and 0 < length <= width)
            last = index
            data = _read_exact(stream, length)
            if length < width:
                codec = zlib.decompressobj()
                data = codec.decompress(data, width + 1)
                _require(codec.eof and not codec.unused_data and len(data) == width)
            output.seek(index * width)
            output.write(data)
        _require(stream.read(1) == b"", "trailing_bytes")
        output.flush()
        os.fsync(output.fileno())


@_guard
def receive(stream, target):
    """Verify one complete packet and publish it atomically, preserving the previous good image."""
    path = Path(target).absolute()
    magic, size, width, count, base, expected = HEADER.unpack(_read_exact(stream, HEADER.size))
    _require(magic == MAGIC and 512 <= width <= 65536 and not width & (width - 1))
    _require(0 < size <= MAX_DB and size % width == 0 and count <= size // width)
    _require(base != FULL or count == size // width)
    old = previous(path)
    with _lock(path.parent), _stage(path) as staged:
        current = _standalone(path)
        _standalone(old)
        valid = None
        if current:
            try:
                valid = inspect(path)
            except ReplicaError:
                if base != FULL:
                    raise ReplicaError("base_mismatch") from None
        if base != FULL:
            # A lost ACK may replay the identical patch against the already published result.
            _require(valid and valid["sha256"] in (base.hex(), expected.hex()), "base_mismatch")
            shutil.copyfile(path, staged)
        _unpack(stream, staged, size, width, count)
        report = _report(staged, expected.hex())
        _require(report["page_size"] == width)
        if valid and valid["sha256"] == report["sha256"]:
            return report
        _require(_stamp(_standalone(path)) == _stamp(current), "target_changed")
        if valid:
            with _stage(old) as tmp:
                with path.open("rb") as reader, tmp.open("wb") as writer:
                    shutil.copyfileobj(reader, writer)
                    writer.flush()
                    os.fsync(writer.fileno())
                _require(_digest(tmp) == valid["sha256"], "target_changed")
                tmp.replace(old)
                _sync(path.parent)
        staged.replace(path)
        _sync(path.parent)
        return report
