"""Fenced service ownership for Everything. Invoked only by local systemd."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

if __package__:
    from . import ha_sender, ha_vote, ha_wire
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import ha_sender
    import ha_vote
    import ha_wire

now, write, require = ha_wire.now, ha_wire.write, ha_wire.require
ROOT = Path("/opt/everything-ha")
RECOVERY = Path("/var/lib/everything-recovery")
LIVE = ha_sender.DB
PERMIT = Path("/run/everything-ha/permit.json")
ACTIVE = RECOVERY / "ha-active"
ARMED = RECOVERY / "ha-arm"
WATCH = RECOVERY / "ha-monitor.json"
SERVICES = ["everything.service", "everything-mcp.socket", "everything-backup.timer"]


def watchdog():
    address = os.getenv("NOTIFY_SOCKET")
    if address:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.settimeout(1)
            sock.sendto(b"WATCHDOG=1", ("\0" + address[1:]) if address.startswith("@") else address)


def call(args, timeout=5, **options):
    return subprocess.run(
        args,
        check=True,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=timeout,
        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C.UTF-8"},
        **options,
    ).stdout


def available():
    try:
        data = json.loads(
            call(
                [
                    "/usr/bin/curl",
                    "-fsS",
                    "--max-time",
                    "2",
                    "--unix-socket",
                    "/run/everything-ui/web.sock",
                    "http://127.0.0.1:18428/api/status",
                ],
                timeout=3,
            )
        )
        return (
            data["app"] == "everything-memory"
            and not data["demo"]
            and data["chat"]["ready"]
            and data["qq"]["state"] == "connected"
        )
    except (ValueError, TypeError, OSError, KeyError, subprocess.SubprocessError):
        return False


def service(command, *names):
    call(["/usr/bin/systemctl", "--no-block", command, *names])


def fence():
    PERMIT.unlink(missing_ok=True)
    # Revoke writer, socket, read-only workers and backup schedule together.
    service("stop", *SERVICES, "everything-backup.service")
    try:
        call(
            ["/usr/bin/systemctl", "kill", "--kill-whom=all", "--signal=SIGKILL", "everything.service"],
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def local_allowed():
    try:
        until = json.loads(PERMIT.read_bytes())["until"]
        return type(until) in (float, int) and 3 < until - now() <= 40
    except (OSError, KeyError, TypeError, ValueError):
        return False


def accepted(request_start, response):
    return (
        response.get("mode") == "standby"
        and response.get("granted") is True
        and response.get("ttl") == 40
        and 0 <= now() - request_start < 8
    )


class Authority:
    """One primary daemon, no persisted PC authority. Reboot always requires the standby."""

    def __init__(self):
        self.revision = ""
        self.assist = ""
        self.direct = self.until = 0.0
        self.via = "standby"
        self.suspend = False
        self.seen = False

    def clear(self):
        self.assist = ""
        self.direct = self.until = 0.0
        self.via = "standby"
        self.suspend = self.seen = False

    def prepare(self, healthy, pulse):
        # Retire in memory BEFORE acknowledging two-host operation to the standby.
        # If this exchange is lost, continuing the old vote would be unsafe.
        # A brief health/read timeout may recover during a partition. Do not
        # surrender an admitted token just to probe a possibly absent standby.
        # No extension is possible without a healthy service and a fresh pulse.
        self.seen = bool(pulse)
        desired = self.assist
        if self.suspend:
            desired = ""
        elif pulse and healthy:
            desired = pulse["session"]
        if self.assist != desired:
            self.assist = ""
        return {"op": "negotiate", "revision": self.revision, "healthy": healthy, "assist": desired}

    def accept(self, started, command, reply):
        revision = reply.get("revision")
        if not isinstance(revision, str) or not ha_vote.IDENTIFIER.fullmatch(revision):
            return "invalid"
        self.revision = revision
        if reply.get("retry") is True:
            return "retry"
        if not accepted(started, reply):
            self.clear()
            return "denied"
        self.until = self.direct = started + 40
        self.via = "standby"
        self.assist = (
            command["assist"]
            if (command["assist"] and reply["assist"] == command["assist"] and reply["visible"] is True)
            else ""
        )
        self.suspend = bool(command["assist"] and (not reply.get("visible") or not self.seen))
        return "granted"

    def extend(self, healthy, pulse):
        current = now()
        if (
            not healthy
            or not self.assist
            or not pulse
            or self.assist != pulse["session"]
            or current >= self.until
            or not 0 <= current - pulse["start"] < ha_vote.FRESH
        ):
            return False
        # An assistant may extend a running, directly admitted writer only. Its
        # deadline starts at the challenge on this host, never at receipt.
        end = pulse["start"] + ha_vote.AUX_TTL
        if end <= self.until:
            return False
        self.until = end
        self.via = "pc"
        return True

    def permit(self, healthy):
        return {"until": self.until, "healthy": healthy, "via": self.via, "assisted": bool(self.assist)}


def primary():
    client = ha_sender.Transport("lease")
    owner = Authority()
    renew_at = ensure_at = 0
    running = False
    published_healthy = False
    while True:
        watchdog()
        if running and now() >= owner.until - 2:
            fence()
            owner.clear()
            print("primary fenced", flush=True)
            running = False
        if now() >= renew_at:
            ok = available()
            started = now()
            pulse = ha_vote.pulse("primary")
            command = owner.prepare(ok, pulse)
            if running and owner.assist and ok and not published_healthy and started + 8 < owner.until:
                # A transient failed health probe may have been the last
                # successful direct renewal. Tell the PC about recovery even
                # during a partition, without extending any deadline.
                write(PERMIT, owner.permit(True), 0o644)
                published_healthy = True
            if running and owner.until - started < 18 and owner.extend(ok, pulse):
                write(PERMIT, owner.permit(ok), 0o644)
            # If there is little time left, fence before a potentially blocking operation.
            if running and started + 8 >= owner.until:
                fence()
                owner.clear()
                running = False
            try:
                answer = client.call(command)
            except (ValueError, TimeoutError, OSError, subprocess.SubprocessError):
                if running and owner.extend(ok, ha_vote.pulse("primary")):
                    write(PERMIT, owner.permit(ok), 0o644)
                renew_at = now() + 1
            else:
                decision = owner.accept(started, command, answer)
                if decision == "retry":
                    renew_at = now() + 0.1
                    continue
                if decision == "granted":
                    write(PERMIT, owner.permit(ok), 0o644)
                    published_healthy = ok
                    if not running:
                        print("primary lease acquired", flush=True)
                        ensure_at = 0
                    running = True
                    if now() >= ensure_at:
                        service("start", *SERVICES)
                        ensure_at = now() + 15
                elif running:
                    owner.clear()
                    fence()
                    running = False
                    print("primary permission withdrawn", flush=True)
                if answer.get("mode") == "promoted":
                    print("standby owns the live database; primary remains fenced", flush=True)
                    client.close()
                    while True:
                        watchdog()
                        time.sleep(4)
                renew_at = started + (0.2 if owner.suspend else 5)
        time.sleep(0.35)


def witness(action):
    # Execute all parsing and integrity checks on incoming SQLite files unprivileged.
    import pwd

    require(os.geteuid() == pwd.getpwnam("everything-ha").pw_uid)
    receiver = ha_wire.Receiver()
    if action == "status":
        state = receiver.lease.status()
    elif action == "arm":
        require(receiver.inspect(force=True))
        state = receiver.lease.standby()
    elif action == "restart":
        state = receiver.lease.restart()
    else:
        require(action in ("tick", "blocked"))
        state = receiver.tick(action == "tick")
    info = receiver.inspect()
    if info:
        state["sha"] = info["sha256"]
    return state


def request(action):
    reply = json.loads(
        call(
            [
                "/usr/bin/python3",
                "-IB",
                str(ROOT / "ha_host.py"),
                "witness",
                action,
            ],
            timeout=17,
            user="everything-ha",
            group="everything-ha",
            extra_groups=[],
            cwd=ROOT,
        )
    )
    require(reply["mode"] in ("standby", "promoted", "disabled"))
    return reply


def digest(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(fd)
        require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1)
        return hashlib.file_digest(stream, "sha256").hexdigest()


def target_ready():
    required = [
        Path("/opt/everything/.venv/bin/python"),
        Path("/opt/everything/run.py"),
        Path("/opt/everything/models/Qwen3-1.7B-Q8_0.gguf"),
        Path("/opt/everything/models/llama/llama-server"),
        Path("/etc/everything/qq.cred"),
        Path("/etc/everything/go.cred"),
        Path("/var/lib/everything-link/.ssh/authorized_keys"),
        RECOVERY / "ha-managed",
        RECOVERY / "state.json",
        *(Path("/etc/systemd/system") / name for name in SERVICES),
    ]
    return (
        all(p.is_file() and p.stat().st_size > 0 for p in required)
        and (Path("/opt/everything/data").resolve() == LIVE.parent)
        and shutil.disk_usage(LIVE.parent).free > 2**29
    )


def clean_target():
    require(not any(os.path.lexists(str(LIVE) + s) for s in ("-wal", "-shm", "-journal")))
    require(stat.S_ISDIR(LIVE.parent.lstat().st_mode))
    expected = json.loads((RECOVERY / "state.json").read_bytes())["snapshot_sha256"]
    return digest(LIVE) == expected


def materialize(sha):
    """One-way handoff. Never touch a database after the first authorization to start."""
    import pwd

    require(re.fullmatch("[a-f0-9]{64}", sha) and not os.path.lexists(ACTIVE))
    require(target_ready())
    if not clean_target():
        # Interrupted between fsync of the new image and publication of ha-active.
        require(digest(LIVE) == sha)
    else:
        owner = pwd.getpwnam("everything")
        src = ha_wire.HOME / "standby.sqlite3"
        fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream, tempfile.TemporaryDirectory(dir=LIVE.parent) as folder:
            st = os.fstat(fd)
            require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and 0 < st.st_size <= 1024**3)
            temp = Path(folder) / "new"
            with temp.open("xb") as dest:
                shutil.copyfileobj(stream, dest, 1024**2)
                dest.flush()
                os.fchmod(dest.fileno(), 0o600)
                os.fchown(dest.fileno(), owner.pw_uid, owner.pw_gid)
                os.fsync(dest.fileno())
            require(digest(temp) == sha and clean_target())
            temp.replace(LIVE)
    ha_wire.sync_dir(LIVE.parent)
    require(digest(LIVE) == sha)
    # The service can bootstrap a deletion ledger only from this verified replica.
    write(LIVE.with_name(".ha-erasure-seed"), {"sha": sha}, 0o644, durable=True)
    write(ACTIVE, {"sha": sha, "at": int(time.time())}, durable=True)


def start_promoted():
    require(ACTIVE.is_file())
    service("start", *SERVICES)
    first = RECOVERY / "ha-first-backup"
    if not first.is_file():
        service("start", "everything-backup.service")
        write(first, {"requested": int(time.time())}, durable=True)


def standby():
    if not ACTIVE.exists():
        request("restart")
    last_checked = -60
    clean = False
    while True:
        watchdog()
        if ACTIVE.is_file():
            write(ha_vote.VIEW, {"assist": "", "ready": False, "at": now()}, 0o644)
            start_promoted()
            time.sleep(12)
            continue
        ready = ARMED.is_file() and target_ready()
        if ready and now() - last_checked >= 60:
            clean = clean_target()
            last_checked = now()
        ready = ready and clean
        result = request("tick" if ready else "blocked")
        write(
            ha_vote.VIEW,
            {
                "assist": result["assist"],
                "ready": ready and result["snapshot_ok"] and result["mode"] == "standby",
                "at": now(),
            },
            0o644,
        )
        write(WATCH, dict(result, at=int(time.time())))
        if result["mode"] == "promoted":
            require(ARMED.is_file())
            materialize(result["sha"])
            print("promoted verified standby; no automatic failback", flush=True)
            continue
        time.sleep(3)


def main(argv):
    os.umask(0o077)
    if argv == ["permitted"]:
        return 0 if local_allowed() else 1
    if len(argv) == 2 and argv[0] == "witness":
        print(json.dumps(witness(argv[1])))
        return 0
    require(os.geteuid() == 0)
    if argv == ["primary"]:
        primary()
    elif argv == ["standby"]:
        standby()
    elif argv == ["arm"]:
        require(target_ready() and clean_target() and not ACTIVE.exists())
        require(request("arm")["mode"] == "standby")
    elif argv == ["enable-election"]:
        s = request("status")
        require(
            target_ready()
            and clean_target()
            and s["stage"] == "leased"
            and s["remaining"] >= 25
            and s.get("sha")
        )
        write(ARMED, {"at": int(time.time())}, durable=True)
    else:
        raise ValueError("mode")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except Exception as exc:  # noqa: BLE001 - no arguments, paths or private records in the journal
        print("HA operation failed:", type(exc).__name__, flush=True)
        raise SystemExit(1) from None
