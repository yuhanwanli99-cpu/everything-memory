"""Publish the signed app/config only after a consistent DB and a verified runtime exist."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from . import backup_send as db
from . import dr_common as fmt
from . import dr_runtime

ROOT = Path("/opt/everything")
STATE = Path("/var/lib/everything-dr")
CONFIG = Path("/etc/everything-backup")
ACCESS = Path("/var/lib/everything-link/.ssh/authorized_keys")
SYSTEMD = Path("/etc/systemd/system")
AGE = "/usr/bin/age"
SSH = ["/usr/bin/ssh", "-T", "-F", db.SSH_CONFIG, "everything-vault"]


def command(args, *, timeout=60, **kw):
    return subprocess.run(
        args,
        check=True,
        timeout=timeout,
        capture_output=True,
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
        **kw,
    ).stdout


def wrap(blob):
    return command([AGE, "-R", str(db.RECIPIENT)], input=blob)


def publish(path, kind):
    digest = fmt.digest(path)
    size = path.stat().st_size
    with path.open("rb") as data:
        raw = command([*SSH, "put-" + kind, digest, str(size)], stdin=data, timeout=3540)
    fmt.require(len(raw) < 1024)
    reply = json.loads(raw, object_pairs_hook=db._unique_fields)
    fmt.require(set(reply) == {"ok", "name", "bytes", "sha256"} and reply["ok"] is True)
    fmt.require(reply["bytes"] == size and reply["sha256"] == digest)
    fmt.check_ref(reply, kind)
    return reply


def runtime():
    cache = STATE / "runtime.json"
    recipient = db.RECIPIENT.read_text(encoding="ascii").strip()
    fmt.require(fmt.RECIPIENT.fullmatch(recipient))
    if cache.is_file():
        current = json.loads(cache.read_bytes())
        fmt.check_ref(current, "runtime")
        if current["recipient"] == recipient and current["id"] == dr_runtime.runtime_id(ROOT):
            reply = command(
                [*SSH, "has-runtime", current["sha256"], str(current["bytes"])],
                stdin=subprocess.DEVNULL,
                timeout=300,
            )
            fmt.require(len(reply) < 128)
            status = json.loads(reply, object_pairs_hook=db._unique_fields)
            fmt.require(
                isinstance(status, dict) and set(status) == {"ok"} and type(status["ok"]) is bool
            )
            if status["ok"]:
                return current, False
    # The one-use runtime identity is itself sealed to the Windows recipient.
    # No long-term recovery identity is copied to either machine.
    with tempfile.TemporaryDirectory(dir=STATE, prefix="build-") as folder:
        plain = Path(folder) / "runtime.tar"
        sealed = Path(folder) / "runtime.age"
        manifest = dr_runtime.write_runtime(ROOT, plain)
        identity = command(["/usr/bin/age-keygen"], stdin=subprocess.DEVNULL)
        public = command(["/usr/bin/age-keygen", "-y"], input=identity).decode("ascii").strip()
        command(
            [AGE, "-r", public, "-o", str(sealed), str(plain)], stdin=subprocess.DEVNULL, timeout=480
        )
        plain.unlink()
        meta = publish(sealed, "runtime")
        meta.pop("ok")
        meta.update(id=manifest, wrapped=fmt.encode(wrap(identity)), recipient=recipient)
        fresh = Path(folder) / "runtime.json"
        fresh.write_bytes(fmt.dump(meta))
        fresh.replace(cache)
        return meta, True


def access():
    found = {}
    for line in ACCESS.read_text(encoding="utf8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        prefix, _, tail = line.partition(" ssh-ed25519 ")
        if not tail or not prefix.startswith("restrict,"):
            continue
        if "stdio_bridge.py" in prefix:
            role = "mcp"
        elif "/run/everything-ui/web.sock" in prefix:
            role = "web"
        else:
            continue
        fmt.require(role not in found)
        found[role] = "ssh-ed25519 " + tail.split()[0]
    return found


def packaged_files():
    names = set(fmt.FILES)
    names.update(name for name in fmt.EXTRAS if (ROOT / name).exists())
    if (ROOT / "deploy/ha_host.py").exists():
        names.update(fmt.HA_FILES)
    for package in ("everything", "examples"):
        for path in (ROOT / package).glob("*.py"):
            names.add(path.relative_to(ROOT).as_posix())
    result = {}
    for name in sorted(names):
        path = ROOT / name
        fmt.require(path.is_file() and not path.is_symlink() and path.resolve() == path)
        result[name] = fmt.encode(path.read_bytes())
    if b'id="plugin-grid"' in fmt.decode(result["web/index.html"]):
        fmt.require(
            {
                "web/workspace.js",
                "web/workspace.css",
                "web/scene.svg",
                "everything/plugins.py",
                "everything/text_guard.py",
                "everything/operations.py",
            }
            <= result.keys()
        )
    if b"from .retrieval import" in fmt.decode(result.get("everything/chat.py", "")):
        fmt.require("everything/retrieval.py" in result)
    if b'id="companion"' in fmt.decode(result["web/index.html"]):
        fmt.require(
            {
                "everything/people.py",
                "everything/identity.py",
                "everything/care.py",
                "everything/companion.py",
            }
            <= result.keys()
        )
    if b"ha_vote" in fmt.decode(result.get("deploy/ha_host.py", "")):
        fmt.require("deploy/ha_vote.py" in result)
    return result


def secondary_snapshot():
    """The optional QQ exporter is installed separately from the application.

    Read its already sealed output *before* SQLite so a pagination checkpoint
    cannot run ahead of its records. Never give this process the bridge key.
    """
    try:
        if not (ROOT / "deploy/qq_archive.py").is_file():
            return None
        from . import qq_archive

        saved = qq_archive.read_fresh()
        if saved is not None:
            created, blob = saved
            fmt.require(type(created) is int and 0 < created <= datetime.now(UTC).timestamp())
            qq_archive.validate_ciphertext(blob)
            return {"format": 1, "created": created, "sealed": fmt.encode(blob)}
    except Exception:  # noqa: BLE001 - optional export cannot interrupt the core backup
        print(json.dumps({"warning": "secondary_export_invalid"}), file=sys.stderr)
        return None
    print(json.dumps({"warning": "secondary_export_unavailable"}), file=sys.stderr)
    return None


def package(snapshot, runtime_meta, *, secondary=None):
    cred = Path(os.environ["CREDENTIALS_DIRECTORY"])
    secrets = {k: (cred / k).read_bytes() for k in fmt.CREDENTIALS}
    fmt.check_secrets(secrets, (CONFIG / "sign.pub").read_bytes())
    inner = fmt.dump({k: fmt.encode(v) for k, v in secrets.items()})
    doc = {
        "format": 1,
        "platform": "debian13-x86_64-python3.13",
        "created_at": datetime.now(UTC).isoformat(),
        "runtime": runtime_meta,
        "database": snapshot,
        "access": access(),
        "files": packaged_files(),
        "units": {name: fmt.encode((SYSTEMD / name).read_bytes()) for name in fmt.UNITS},
        "secrets": fmt.encode(wrap(inner)),
    }
    if secondary is not None:
        doc["secondary"] = secondary
        # Never risk losing the core backup when the optional export grows.
        if len(fmt.dump(doc)) > fmt.APP_LIMIT:
            del doc["secondary"]
            print(json.dumps({"warning": "secondary_export_too_large"}), file=sys.stderr)
    return wrap(fmt.sign(doc, secrets["sign.key"]))


def main():
    stage = "database"
    os.umask(0o077)
    try:
        secondary = secondary_snapshot()
        with db._private_workspace() as folder:
            snapshot = db._send(folder)
        print(json.dumps(snapshot, separators=(",", ":")), flush=True)
        stage = "runtime"
        meta, changed = runtime()
        stage = "application"
        with tempfile.TemporaryDirectory(dir=db.RUNTIME, prefix="system-") as directory:
            sealed = Path(directory) / "system.age"
            sealed.write_bytes(package(snapshot, meta, secondary=secondary))
            stage = "publish"
            result = publish(sealed, "system")
        # Diagnostics never hold up a successful backup or trigger duplicate
        # uploads. The marker contains neither the archive name nor secrets.
        try:
            with tempfile.TemporaryDirectory(dir=STATE, prefix="marker-") as tmp:
                marker = Path(tmp) / "delivered"
                marker.touch(mode=0o600, exist_ok=False)
                marker.replace(STATE / "last-system-delivery")
        except OSError:
            print(json.dumps({"warning": "delivery_marker_unavailable"}), file=sys.stderr)
        print(
            json.dumps(
                {
                    "system": result["name"],
                    "runtime_uploaded": changed,
                    "bytes": result["bytes"],
                    "ok": True,
                },
                separators=(",", ":"),
            ),
            flush=True,
        )
        return 0
    except Exception:  # noqa: BLE001 - private inputs and provider diagnostics stay out of the journal
        print(json.dumps({"ok": False, "error": stage}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
