"""Pinned recovery helper for the Debian standby. Run with python3 -IB, never via the app."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import pwd
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

if __package__:
    from . import dr_common as fmt
    from .dr_local_backup import setup_local_backup
    from .dr_runtime import restore_runtime, runtime_id
else:
    # Only import from the administrator-installed toolkit. No code from an archive
    # is imported into the privileged controller.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import dr_common as fmt
    from dr_local_backup import setup_local_backup
    from dr_runtime import restore_runtime, runtime_id

TRUST = Path("/opt/everything-recovery/sign.pub")
STATE = Path("/var/lib/everything-recovery")
VAULT = Path("/var/lib/everything-vault/incoming")
APP = Path("/opt/everything")
DATA = Path("/var/lib/everything")
SECRETS = Path("/etc/everything")
BACKUP = Path("/etc/everything-backup")
CACHE = Path("/var/lib/everything-dr")
UNITS = Path("/etc/systemd/system")
ACCESS = Path("/var/lib/everything-link/.ssh/authorized_keys")
STEP = "init"
ERASURE_MODULE = "everything/erasure.py"
CONSENT_MARKER = b"HISTORICAL_CONSENT_VERSION = 1"
SERVICE_LIMITS = b"""
[Service]
Environment=EVERYTHING_RECOVERED=1 EVERYTHING_COMPACT=1 EVERYTHING_CPU_THREADS=2 OMP_NUM_THREADS=2
CPUQuota=150%
MemoryHigh=2350M
MemoryMax=2550M
MemorySwapMax=384M
"""
WEB_OPTIONS = (
    'restrict,port-forwarding,permitopen="[/run/everything-ui/web.sock]:*",'
    'permitlisten="127.0.0.1:1",command="/usr/bin/false"'
)
MCP_OPTIONS = 'restrict,command="/usr/bin/python3 -I /opt/everything/deploy/stdio_bridge.py"'


def stage(label):
    global STEP
    STEP = label


def run(args, *, data=b"", timeout=45, check=True, **options):
    return subprocess.run(
        args,
        input=data,
        timeout=timeout,
        check=check,
        capture_output=True,
        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"},
        **options,
    )


def owner():
    account = pwd.getpwnam("everything")
    return account.pw_uid, account.pw_gid


def state():
    path = STATE / "state.json"
    if not path.exists():
        return {"phase": "empty"}
    current = json.loads(path.read_bytes())
    fmt.require(current.get("phase") in ("installing", "installed", "active"))
    return current


def commit(doc):
    temp = STATE / "new-state"
    temp.write_bytes(fmt.dump(doc))
    with temp.open("rb") as f:
        os.fsync(f.fileno())
    temp.replace(STATE / "state.json")
    fd = os.open(STATE, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def checked_write(path, content, mode=0o644, ownership=(0, 0)):
    """Never replace another file. A recovery interrupted before startup can resume."""
    if os.path.lexists(path):
        st = path.lstat()
        fmt.require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1)
        fmt.require((st.st_uid, st.st_gid) == ownership and stat.S_IMODE(st.st_mode) == mode)
        fmt.require(path.read_bytes() == content)
        return
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        out = Path(tmp) / "file"
        out.write_bytes(content)
        os.chown(out, *ownership)
        out.chmod(mode)
        os.link(out, path)


def units(doc):
    result = {key: fmt.decode(v) for key, v in doc["units"].items()}
    result["everything.service"] += SERVICE_LIMITS
    result["everything-mcp.socket"] += b"\n[Socket]\nMaxConnections=2\n"
    result["everything-mcp@.service"] += (
        b"\n[Service]\nEnvironment=EVERYTHING_RECOVERED=1\nMemoryMax=640M\nCPUQuota=75%\n"
    )
    return result


def access(doc):
    keys = doc["access"]
    return (
        WEB_OPTIONS
        + " "
        + keys["web"]
        + " everything-web\n"
        + MCP_OPTIONS
        + " "
        + keys["mcp"]
        + " everything-mcp\n"
    ).encode("ascii")


def seal(name, clear, destination):
    if not destination.exists():
        with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
            new = Path(tmp) / "sealed"
            run(
                [
                    "/usr/bin/systemd-creds",
                    "encrypt",
                    "--with-key=host",
                    "--name=" + name,
                    "-",
                    str(new),
                ],
                data=clear,
            )
            checked_write(destination, new.read_bytes(), 0o600)
    fmt.require(not destination.is_symlink())
    reopened = run(["/usr/bin/systemd-creds", "decrypt", "--name=" + name, str(destination), "-"])
    fmt.require(reopened.stdout == clear)


def receive(header, activating):
    fmt.require(
        set(header)
        == {"signed", "runtime_key", "db_bytes", "name"} | ({"credentials"} if activating else set())
    )
    match = fmt.BLOB.fullmatch(header["name"])
    fmt.require(match and match[3] == "system")
    public = TRUST.read_bytes()
    doc = fmt.verify(fmt.decode(header["signed"]), public)
    fmt.require(type(header["db_bytes"]) is int and 0 < header["db_bytes"] < 1024**3)
    fmt.require(header["db_bytes"] < doc["database"]["bytes"])
    runtime_key = fmt.decode(header["runtime_key"])
    fmt.require(len(runtime_key) < 8192 and b"AGE-SECRET-KEY-1" in runtime_key)
    clear = {}
    if activating:
        clear = {key: fmt.decode(value) for key, value in header["credentials"].items()}
        fmt.check_secrets(clear, public)
    return doc, runtime_key, clear


def extract(doc, runtime_key, folder, app):
    stage("runtime_integrity")
    ref = doc["runtime"]
    path = VAULT / ref["name"]
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    tar = folder / "runtime.tar"
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(fd)
        fmt.require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size == ref["bytes"])
        fmt.require(hashlib.file_digest(source, "sha256").hexdigest() == ref["sha256"])
        source.seek(0)
        stage("runtime_unseal")
        run(
            ["/usr/bin/age", "-d", "-i", "-", "-o", str(tar), f"/proc/self/fd/{fd}"],
            data=runtime_key,
            timeout=240,
            pass_fds=(fd,),
        )
    stage("runtime_files")
    restore_runtime(tar, app, ref["id"])
    tar.unlink()
    stage("application_files")
    for name, encoded in doc["files"].items():
        path = app / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.parent.chmod(0o755)
        with path.open("xb") as output:
            output.write(fmt.decode(encoded))
        path.chmod(0o644)


def get_db(stream, folder, size, doc):
    stage("database")
    dest = folder / "restored.sqlite3"
    with dest.open("xb") as f:
        remaining = size
        while remaining:
            block = stream.read(min(1024**2, remaining))
            fmt.require(block)
            f.write(block)
            remaining -= len(block)
        fmt.require(not stream.read(1))
    fmt.require(fmt.digest(dest) == doc["database"]["snapshot_sha256"])
    return dest


def validate_units(app, folder, doc):
    stage("units")
    paths = []
    for name, raw in units(doc).items():
        dest = folder / name
        dest.write_bytes(raw.replace(b"/opt/everything/", os.fsencode(app) + b"/"))
        paths.append(str(dest))
    run(["/usr/bin/systemd-analyze", "verify", *paths])
    # The actual Go, QQ and signing secrets are withheld from the server during a drill.
    stage("credential_rewrap")
    with tempfile.TemporaryDirectory(dir="/run", prefix="everything-dr-test-") as tmp:
        for name in fmt.CREDENTIALS:
            seal(name, os.urandom(32), Path(tmp) / (name + ".cred"))


def probe(app, folder, doc):
    stage("probe")
    result = run(
        [
            "/usr/bin/systemd-run",
            "--quiet",
            "--collect",
            "--wait",
            "--pipe",
            "-p",
            "User=everything",
            "-p",
            "Group=everything",
            "-p",
            "PrivateNetwork=yes",
            "-p",
            "PrivateTmp=yes",
            "-p",
            "PrivateDevices=yes",
            "-p",
            "NoNewPrivileges=yes",
            "-p",
            "ProtectSystem=strict",
            "-p",
            "ProtectHome=yes",
            "-p",
            "UMask=0077",
            "-p",
            "LimitCORE=0",
            "-p",
            "RuntimeMaxSec=480",
            "-p",
            "CPUQuota=150%",
            "-p",
            "MemoryHigh=2350M",
            "-p",
            "MemoryMax=2550M",
            "-p",
            "MemorySwapMax=384M",
            "-p",
            "Nice=10",
            "-p",
            (
                "InaccessiblePaths=-/etc/everything -/var/lib/everything -/etc/everything-secondary"
                " -/var/lib/eqqbridge -/run/eqqbridge -/var/lib/eqqclient -/run/eqqclient"
            ),
            "--setenv=HF_HUB_OFFLINE=1",
            "--setenv=OPENBLAS_NUM_THREADS=1",
            "--setenv=TOKENIZERS_PARALLELISM=false",
            "--setenv=EVERYTHING_CPU_THREADS=2",
            "--setenv=EVERYTHING_COMPACT=1",
            "--setenv=EVERYTHING_VERIFY_RUNTIME_ID=" + doc["runtime"]["id"],
            "--working-directory=" + str(app),
            str(app / ".venv/bin/python"),
            "-B",
            "-s",
            "-X",
            "utf8",
            "-m",
            "deploy.dr_probe",
        ],
        timeout=510,
        check=False,
    )
    data = json.loads(result.stdout)
    if not data.get("ok"):
        label = data.get("step")
        if label in (
            "environment",
            "runtime",
            "imports",
            "restore",
            "bge_load",
            "qwen_load",
            "summary",
            "bge_search",
            "web",
        ):
            stage("probe_" + label)
        raise ValueError("probe")
    report = data["restored"]
    fmt.require(
        all(
            data.get(k) is True
            for k in ("qwen_ready", "summary_ready", "bge_ready", "web_ready", "qq_imports")
        )
    )
    fmt.require(all(report.get(k) is True for k in ("ok", "fts_ok", "mcp_read_only", "mcp_search")))
    fmt.require(not report["rows"]["records"] or report["mcp_get"] is True)
    fmt.require(result.returncode == 0 and report["sha256"] == doc["database"]["snapshot_sha256"])
    fmt.require(report["rows"] == doc["database"]["rows"])
    fmt.require(report["summary_status"] == doc["database"]["summary_status"])
    return {
        "created_at": doc["created_at"],
        "turns": report["rows"]["chat_turns"],
        "memories": report["rows"]["records"],
        "qq_turns": report["qq_turns"],
        "vectors": report["bge_vectors"],
        "mcp_search": report["mcp_search"],
        "mcp_get": report["mcp_get"],
        "mcp_read_only": report["mcp_read_only"],
        "web_ready": data["web_ready"],
        "summary_ready": data["summary_ready"],
        "qwen_ready": data["qwen_ready"],
        "bge_ready": data["bge_ready"],
        "credential_rewrap": True,
        "units_checked": len(doc["units"]),
        "file_count": len(doc["files"]),
        "database_identical": True,
        "network_isolated": True,
    }


def prepare_folder(folder, gid):
    os.chown(folder, 0, gid)
    folder.chmod(0o710)


def save_live(current, doc, recovery_name, app, database, clear):
    stage("install_guard")
    binding = {
        "manifest_sha256": hashlib.sha256(fmt.dump(doc)).hexdigest(),
        "snapshot_sha256": doc["database"]["snapshot_sha256"],
    }
    if current["phase"] == "empty":
        fmt.require(
            not any(
                os.path.lexists(p)
                for p in (APP, DATA, SECRETS, BACKUP, CACHE, ACCESS, *(UNITS / u for u in fmt.UNITS))
            )
        )
        current = {
            "phase": "installing",
            "pending": recovery_name,
            "created_at": doc["created_at"],
            **binding,
        }
        commit(current)
    fmt.require(current["phase"] == "installing" and current["pending"] == recovery_name)
    fmt.require(all(current.get(k) == v for k, v in binding.items()))
    uid, gid = owner()
    stage("install")
    for path, ownership in ((DATA, (uid, gid)), (SECRETS, (0, 0)), (CACHE, (uid, gid))):
        path.mkdir(mode=0o700, exist_ok=True)
        fmt.require(stat.S_ISDIR(path.lstat().st_mode))
        os.chown(path, *ownership)
        path.chmod(0o700)
    stage("credentials")
    seal("go.key", clear["go.key"], SECRETS / "go.cred")
    seal("qq.json", clear["qq.json"], SECRETS / "qq.cred")
    setup_local_backup(doc["runtime"]["recipient"].encode("ascii"))
    seal("sign.key", clear["sign.key"], BACKUP / "sign.cred")
    checked_write(BACKUP / "sign.pub", TRUST.read_bytes(), 0o640, (0, gid))
    checked_write(CACHE / "runtime.json", fmt.dump(doc["runtime"]), 0o600, (uid, gid))
    checked_write(ACCESS, access(doc))
    stage("install_database")
    target = DATA / "personal.sqlite3"
    fmt.require(not any(os.path.lexists(str(target) + ext) for ext in ("-wal", "-shm", "-journal")))
    if not os.path.lexists(target):
        with tempfile.TemporaryDirectory(dir=DATA) as scratch:
            staged = Path(scratch) / "snapshot"
            shutil.copyfile(database, staged)
            staged.chmod(0o600)
            os.chown(staged, uid, gid)
            os.link(staged, target)
    meta = target.lstat()
    fmt.require(
        stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1 and stat.S_IMODE(meta.st_mode) == 0o600
    )
    fmt.require((meta.st_uid, meta.st_gid) == (uid, gid))
    fmt.require(fmt.digest(target) == doc["database"]["snapshot_sha256"])
    database.unlink()
    (app / "data").rmdir()
    (app / "data").symlink_to(DATA, target_is_directory=True)
    stage("install_app")
    if not os.path.lexists(APP):
        app.rename(APP)
    else:
        fmt.require(not APP.is_symlink() and (APP / "data").resolve() == DATA)
        fmt.require(runtime_id(APP) == doc["runtime"]["id"])
        for name, contents in doc["files"].items():
            fmt.require((APP / name).read_bytes() == fmt.decode(contents))
    for name, raw in units(doc).items():
        checked_write(UNITS / name, raw)
    # Record this boundary before starting any writer. Subsequent invocations never
    # reimport a snapshot over a database that might already have new conversations.
    current["phase"] = "installed"
    current["consent_reset"] = False
    commit(current)
    return current


def online(current):
    stage("start")
    fmt.require(current["phase"] in ("installed", "active"))
    # Do not start either service with unchecked historical data. The restricted
    # application user replays the independent ledger after signature validation.
    stage("erasure")
    module = APP / ERASURE_MODULE
    fmt.require(stat.S_ISREG(module.lstat().st_mode))
    fmt.require(CONSENT_MARKER in module.read_bytes().splitlines())
    # A pre-upgrade installation has no durable record of the reset. Never guess
    # whether it has already accepted new grants, even if its code was upgraded.
    reset = current.get("consent_reset")
    fmt.require(type(reset) is bool and (reset or current["phase"] == "installed"))
    run(
        [
            "/usr/bin/systemd-run",
            "--quiet",
            "--collect",
            "--wait",
            "--pipe",
            "-p",
            "User=everything",
            "-p",
            "Group=everything",
            "-p",
            "PrivateNetwork=yes",
            "-p",
            "NoNewPrivileges=yes",
            "-p",
            "ProtectSystem=strict",
            "-p",
            "ProtectHome=yes",
            "-p",
            "UMask=0077",
            "-p",
            "ReadWritePaths=" + str(DATA),
            "--setenv=EVERYTHING_RECOVERED=1",
            "--working-directory=" + str(APP),
            str(APP / ".venv/bin/python"),
            "-B",
            "-s",
            "-X",
            "utf8",
            "-m",
            "everything.erasure",
            *(["--verify-current"] if reset else []),
            str(DATA / "personal.sqlite3"),
        ],
        timeout=150,
    )
    if not reset:
        # Commit before any writer can start. Even an incomplete startup can
        # accept new consent before the next resume.
        current["consent_reset"] = True
        commit(current)
    stage("start")
    run(["systemctl", "daemon-reload"])
    run(["systemctl", "enable", "--now", "everything-mcp.socket", "everything.service"], timeout=150)
    stage("web")
    qq_ready = web_ready = False
    for _ in range(24):
        try:
            response = run(
                [
                    "curl",
                    "--max-time",
                    "3",
                    "-fsS",
                    "--unix-socket",
                    "/run/everything-ui/web.sock",
                    "http://127.0.0.1:18428/api/status",
                ],
                timeout=6,
            )
            status = json.loads(response.stdout)
            web_ready = bool(
                status["app"] == "everything-memory"
                and status["deployment"].get("role") == "recovered"
                and status["deployment"].get("kind") == "vps"
                and status["chat"]["ready"]
                and status["chat"]["summary_ready"]
                and not status["demo"]
            )
            qq_ready = status["qq"]["state"] == "connected"
            if web_ready and qq_ready:
                break
        except (ValueError, OSError, subprocess.SubprocessError, KeyError):
            pass
        time.sleep(1)
    fmt.require(web_ready)
    stage("timer")
    try:
        ready = (
            run(["systemctl", "enable", "--now", "everything-backup.timer"], check=False).returncode == 0
        )
        if ready and current["phase"] != "active":
            # On takeover, prove the restricted loopback uploader and the rotated
            # credentials work before marking the new node fully operational.
            ready = (
                run(
                    ["systemctl", "start", "everything-backup.service"], timeout=220, check=False
                ).returncode
                == 0
            )
    except (OSError, subprocess.SubprocessError):
        ready = False
    current["phase"] = "active" if qq_ready and ready else "installed"
    commit(current)
    return {"phase": current["phase"], "web_ready": True, "qq_ready": qq_ready, "backup_ready": ready}


def execute(action, stream):
    current = state()
    if action == "status":
        if (STATE / "ha-managed").is_file():
            return dict(current, automatic=True)
        return current
    if action in ("resume", "activate") and (STATE / "ha-managed").is_file():
        stage("automatic")
        raise ValueError("automatic")
    if action == "resume":
        return online(current)
    staging = action == "stage-ha"
    activating = action == "activate" or staging
    fmt.require(activating or action == "drill")
    if activating:
        fmt.require(current["phase"] in ("empty", "installing"))
    stage("manifest")
    line = stream.readline(fmt.APP_LIMIT * 2 + 2)
    fmt.require(line.endswith(b"\n"))
    header = json.loads(line)
    doc, key, clear = receive(header, activating)
    if activating:
        # Check signed source as data. Older packages can still be drilled, but
        # cannot provision either a live installation or an HA standby.
        stage("erasure")
        fmt.require(ERASURE_MODULE in doc["files"])
        fmt.require(CONSENT_MARKER in fmt.decode(doc["files"][ERASURE_MODULE]).splitlines())
    stage("space")
    fmt.require(
        shutil.disk_usage(APP.parent).free > 2 * doc["runtime"]["bytes"] + header["db_bytes"] * 2 + 2**31
    )
    _, gid = owner()
    with tempfile.TemporaryDirectory(dir=APP.parent, prefix=".everything-dr-") as scratch:
        folder = Path(scratch)
        app = folder / "application"
        app.mkdir()
        app.chmod(0o755)
        database = get_db(stream, folder, header["db_bytes"], doc)
        extract(doc, key, folder, app)
        validate_units(app, folder, doc)
        data = app / "data"
        data.mkdir()
        prepare_folder(data, gid)
        database = database.rename(data / "restored.sqlite3")
        os.chown(database, 0, gid)
        database.chmod(0o640)
        prepare_folder(folder, gid)
        result = probe(app, folder, doc)
        if not activating:
            return dict(result, phase="drill")
        if staging:
            # Put a durable interlock in place before provisioning any credentials or units.
            checked_write(STATE / "ha-managed", b"v1\n", 0o600)
        current = save_live(current, doc, header["name"], app, database, clear)
        if staging:
            return dict(result, phase="installed", automatic=True)
    return online(current)


def main():
    os.umask(0o077)
    try:
        fmt.require(os.geteuid() == 0 and len(sys.argv) == 2)
        stage("lock")
        with (STATE / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = execute(sys.argv[1], sys.stdin.buffer)
        print(json.dumps(dict(result, ok=True)), flush=True)
        return 0
    except Exception:  # noqa: BLE001 - no pipe contents, private details, or stderr in SSH replies
        print(json.dumps({"ok": False, "step": STEP}), flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
