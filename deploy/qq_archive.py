"""Optional QQ recovery material. This standalone exporter has no restore operation.

Only the root systemd job reads the fixed source list. The application may read
the resulting age envelope. Validation of decrypted bytes also works on Windows.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import NamedTuple

ARCHIVE = Path("/run/everything-qq-archive/secondary.age")
MAX_AGE = 900
MAX_BYTES = 6 * 1024 * 1024
_ROOT = Path("/")
_RECIPIENT = "etc/everything-backup/recipient.txt"
_STATE = "var/lib/eqqbridge"
_CONFIG = "etc/everything-secondary"
_KEY = _STATE + "/key"
_PIN = _STATE + "/account"
_HISTORY = _STATE + "/history.json"
_BRIDGE = _CONFIG + "/bridge.json"
_APP = _CONFIG + "/app.json"
_MANIFEST = "opt/everything-qq/profile/plugins/everything_inbox/manifest.json"
_PROGRAMS = frozenset(
    {
        "opt/everything-qq/bridge/" + name
        for name in ("bridge.py", "history_bridge.py", "qq_group_bridge.py")
    }
    | {"opt/everything-qq/window/" + name for name in ("window.py", "health.py")}
    | {
        "opt/everything-qq/profile/plugins/everything_inbox/" + name
        for name in (
            "manifest.json",
            "plugin.cjs",
            "receiver.cjs",
            "reply.cjs",
            "history.cjs",
            "history_runner.cjs",
        )
    }
    | {
        "etc/systemd/system/everything-qq-" + name
        for name in ("client.service", "bridge.service", "watch.service", "watch.timer")
    }
)
_REQUIRED = _PROGRAMS | {_KEY, _PIN, _BRIDGE, _APP}
_LIMITS = {name: 262144 for name in _PROGRAMS} | {
    _KEY: 32,
    _PIN: 64,
    _APP: 4096,
    _BRIDGE: 8192,
    _HISTORY: 4_000_000,
}
_COUNTS = {"pages", "scanned", "accepted", "duplicate", "filtered", "conflict", "forgotten"}
_HEX = re.compile("[a-f0-9]{64}")
_NUMBER = re.compile("[1-9][0-9]{4,13}")
_AGE = re.compile(
    rb"age-encryption\.org/v1\n-> X25519 [A-Za-z0-9+/]{43}\n[A-Za-z0-9+/]{43}\n--- [A-Za-z0-9+/]{43}\n"
)


class ArchiveError(ValueError):
    """Messages are fixed codes and never include source data or paths."""


def _require(value):
    if not value:
        raise ArchiveError("invalid_qq_archive")


def _json(data):
    return json.dumps(
        data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def _unique(pairs):
    _require(len(pairs) == len(dict(pairs)))
    return dict(pairs)


def _object(text):
    result = json.loads(text, object_pairs_hook=_unique)
    _require(type(result) is dict)
    return result


def _count(n):
    return type(n) is int and 0 <= n < 2**53


def _check_history(obj):
    _require(obj.keys() == {"account", "run_id", "jobs"} and _HEX.fullmatch(obj["account"]))
    _require(_count(obj["run_id"]) and obj["run_id"] > 0)
    jobs = obj["jobs"]
    _require(type(jobs) is dict and len(jobs) <= 3000)
    for scope, job in jobs.items():
        _require(
            _HEX.fullmatch(scope) and type(job) is dict and job.keys() == _COUNTS | {"cursor", "status"}
        )
        _require(job["status"] in ("running", "paused", "error", "complete"))
        _require(re.fullmatch(r"0|[1-9][0-9]{0,21}", job["cursor"]))
        _require(all(_count(job[k]) for k in _COUNTS))
        _require(job["scanned"] == sum(job[k] for k in _COUNTS - {"scanned", "pages"}))
        _require(job["pages"] <= job["scanned"])


def _check_files(files):
    _require(type(files) is dict and set(files) in (_REQUIRED, _REQUIRED | {_HISTORY}))
    texts = {}
    for name, item in files.items():
        _require(type(item) is dict and item.keys() == {"text", "sha256"})
        text = item["text"]
        _require(type(text) is str and bool(text.strip()) and "\x00" not in text)
        raw = text.encode()
        _require(len(raw) <= (64 if name == _KEY else _LIMITS[name]))
        _require(item["sha256"] == hashlib.sha256(raw).hexdigest())
        texts[name] = text
    _require(_HEX.fullmatch(texts[_KEY]) and _HEX.fullmatch(texts[_PIN]))
    bridge, app = _object(texts[_BRIDGE]), _object(texts[_APP])
    _require(
        bridge.keys() == {"key", "owner", "groups"} and app.keys() == {"key", "owner_tail", "groups"}
    )
    _require(_HEX.fullmatch(bridge["key"]) and bridge["key"] == app["key"] != texts[_KEY])
    _require(_NUMBER.fullmatch(bridge["owner"]) and bridge["owner"][-4:] == app["owner_tail"])
    groups = bridge["groups"]
    _require(type(groups) is list and len(groups) <= 100 and all(_NUMBER.fullmatch(g) for g in groups))
    _require(
        len(groups) == len(set(groups)) and type(app["groups"]) is int and app["groups"] == len(groups)
    )
    manifest = _object(texts[_MANIFEST])
    _require(
        manifest.keys()
        <= {"manifest_version", "type", "name", "slug", "description", "version", "platform", "injects"}
    )
    _require(manifest["slug"] == "everything_inbox" and manifest["injects"] == {"main": "./plugin.cjs"})
    if _HISTORY in files:
        _check_history(_object(texts[_HISTORY]))


def validate_plaintext(raw: bytes, *, expected_created=None) -> dict:
    """Strictly validate in memory. Neither raw files nor secrets are returned."""
    try:
        _require(type(raw) is bytes and 0 < len(raw) <= MAX_BYTES - 4096)
        doc = _object(raw.decode("utf-8"))
        _require(doc.keys() == {"format", "created", "files"} and doc["format"] == "everything-qq-1")
        created = doc["created"]
        _require(type(created) is int and 1_600_000_000 <= created <= 4_102_444_799)
        _require(
            expected_created is None or (type(expected_created) is int and expected_created == created)
        )
        _check_files(doc["files"])
        _require(_json(doc) == raw)
        return {"created": created, "history": _HISTORY in doc["files"], "files": len(doc["files"])}
    except (TypeError, ValueError, KeyError, OverflowError, RecursionError):
        raise ArchiveError("invalid_qq_archive") from None


def validate_ciphertext(blob: bytes) -> None:
    """Check only the single-recipient envelope shape. Authentication requires age decryption."""
    if type(blob) is not bytes or not 512 <= len(blob) <= MAX_BYTES or not _AGE.match(blob):
        raise ArchiveError("invalid_qq_ciphertext")


class _Ids(NamedTuple):
    bridge: int
    app: int
    receive_group: int
    app_group: int


def _ids():
    import grp
    import pwd

    ids = _Ids(
        pwd.getpwnam("eqqbridge").pw_uid,
        pwd.getpwnam("everything").pw_uid,
        grp.getgrnam("eqqreceive").gr_gid,
        grp.getgrnam("everything").gr_gid,
    )
    _require(all(ids) and ids.bridge != ids.app and ids.receive_group != ids.app_group)
    return ids


def _permissions(info):
    return info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)


def _parents(path, ids=None, *, app_group=None):
    # Every component up to the last parent must be root-controlled. The bridge
    # can replace files in its 0700 state directory but cannot replace that directory.
    _require(path.is_relative_to(_ROOT))
    relative = path.relative_to(_ROOT)
    _require(".." not in relative.parts)
    parent = _ROOT
    for part in relative.parts[:-1]:
        parent /= part
        info = parent.lstat()
        _require(stat.S_ISDIR(info.st_mode))
        uid, gid, mode = _permissions(info)
        if parent == _ROOT / _STATE:
            _require(ids and (uid, gid, mode) == (ids.bridge, ids.receive_group, 0o700))
        elif parent == _ROOT / _CONFIG:
            _require((uid, gid, mode) == (0, 0, 0o711))
        elif parent == ARCHIVE.parent:
            _require((uid, gid, mode) == (0, app_group, 0o750))
        else:
            _require(uid == 0 and not mode & 0o022)


def _check_regular(info, permissions, limit):
    _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    _require(_permissions(info) == permissions and 0 < info.st_size <= limit)


def _read(path, permissions, limit):
    # Refuse links and nonregular files before open. Recheck the opened object
    # and the directory entry to catch concurrent replacement or in-place edits.
    first = path.lstat()
    _check_regular(first, permissions, limit)
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), "rb") as stream:
        before = os.fstat(stream.fileno())
        _check_regular(before, permissions, limit)
        _require(os.path.samestat(first, before))
        data = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
        _check_regular(after, permissions, limit)
        _require(
            len(data) == after.st_size == before.st_size and after.st_ctime_ns == before.st_ctime_ns
        )
        final = path.lstat()
        _check_regular(final, permissions, limit)
        _require(os.path.samestat(after, final) and first.st_ctime_ns == final.st_ctime_ns)
    return data, final


def read_fresh() -> tuple[int, bytes] | None:
    """Unprivileged Linux backup reader. Call before taking the database snapshot."""
    try:
        import grp

        group = grp.getgrnam("everything").gr_gid
        _require(group > 0)
        _parents(ARCHIVE, app_group=group)
        blob, meta = _read(ARCHIVE, (0, group, 0o640), MAX_BYTES)
        created, remainder = divmod(meta.st_mtime_ns, 1_000_000_000)
        if remainder or not 0 <= int(time.time()) - created <= MAX_AGE:
            raise ArchiveError("stale_qq_archive")
        validate_ciphertext(blob)
        return created, blob
    except FileNotFoundError:
        return None
    except ArchiveError:
        raise
    except (OSError, ImportError, KeyError, AttributeError):
        raise ArchiveError("unavailable_qq_archive") from None


def _collect(ids, created):
    rules = dict.fromkeys(_PROGRAMS, (0, 0, 0o644))
    rules.update(dict.fromkeys((_KEY, _PIN, _HISTORY), (ids.bridge, ids.receive_group, 0o600)))
    rules[_BRIDGE] = (ids.bridge, 0, 0o400)
    rules[_APP] = (ids.app, 0, 0o400)
    files = {}
    fixed = {}
    for name, rule in sorted(rules.items()):
        path = _ROOT / name
        _parents(path, ids)
        try:
            data, meta = _read(path, rule, _LIMITS[name])
        except FileNotFoundError:
            if name == _HISTORY:
                continue
            raise
        text = data.hex() if name == _KEY else data.decode("utf-8")
        files[name] = {"text": text, "sha256": hashlib.sha256(text.encode()).hexdigest()}
        if name != _HISTORY:
            fixed[path] = meta
    # A cursor may legitimately move. Do not mix configuration or code from
    # different installations if a deployment overlaps this read.
    for path, first in fixed.items():
        last = path.lstat()
        _require(os.path.samestat(first, last) and first.st_ctime_ns == last.st_ctime_ns)
    raw = _json({"format": "everything-qq-1", "created": created, "files": files})
    validate_plaintext(raw, expected_created=created)
    return raw


def _encrypt(raw, ids):
    path = _ROOT / _RECIPIENT
    _parents(path, ids)
    pub, _ = _read(path, (0, ids.app_group, 0o640), 128)
    _require(re.fullmatch(rb"age1[ac-hj-np-z02-9]{58}(?:\r?\n)?", pub))
    result = subprocess.run(
        ["/usr/bin/age", "-R", str(path)],
        input=raw,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=45,
        check=False,
        cwd="/",
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
    )
    _require(result.returncode == 0 and len(raw) < len(result.stdout) <= len(raw) + 4096)
    _require(_read(path, (0, ids.app_group, 0o640), 128)[0] == pub)
    validate_ciphertext(result.stdout)
    return result.stdout


def _sync_parent():
    fd = os.open(ARCHIVE.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _publish(blob, created, group):
    validate_ciphertext(blob)
    pending = None
    try:
        with tempfile.NamedTemporaryFile(dir=ARCHIVE.parent, delete=False) as stream:
            pending = Path(stream.name)
            _require(_permissions(os.fstat(stream.fileno()))[:2] == (0, group))
            stream.write(blob)
            stream.flush()
            os.fchmod(stream.fileno(), 0o640)
            os.utime(stream.fileno(), times=(created, created))
            os.fsync(stream.fileno())
        os.replace(pending, ARCHIVE)
        _sync_parent()
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def _export():
    _require(sys.platform == "linux" and os.geteuid() == 0)
    os.umask(0o077)
    group = os.getegid()
    _require(group > 0)
    _parents(ARCHIVE, app_group=group)
    if os.path.lexists(ARCHIVE):
        _check_regular(ARCHIVE.lstat(), (0, group, 0o640), MAX_BYTES)
        ARCHIVE.unlink()
        _sync_parent()
    ids = _ids()
    _require(group == ids.app_group)
    created = int(time.time())
    blob = _encrypt(_collect(ids, created), ids)
    _require(0 <= int(time.time()) - created <= MAX_AGE)
    _publish(blob, created, ids.app_group)


def main():
    try:
        _require(len(sys.argv) == 1)
        _export()
        return 0
    except BaseException:  # noqa: BLE001 - never log paths, credentials, identifiers or provider output
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
