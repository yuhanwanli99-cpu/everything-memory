"""Read the encrypted recovery set on Windows. Only explicit activation can redirect clients."""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import socket
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import datetime
from pathlib import Path

from . import dr_common as fmt
from . import restore_backup as backup

PRIMARY = "192.0.2.71"
STANDBY = "198.51.100.72"
HELPER = "/opt/everything-recovery/dr_target.py"
PRIVATE = backup.PRIVATE


class Failure(Exception):
    """Only fixed error codes and labels may be displayed."""


def _admin(host):
    return [
        str(Path(os.environ["SystemRoot"]) / "System32/OpenSSH/ssh.exe"),
        "-T",
        "-o",
        "ConnectTimeout=8",
        "-o",
        "BatchMode=yes",
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "ClearAllForwardings=yes",
        "-o",
        "ServerAliveInterval=20",
        "-o",
        "ServerAliveCountMax=5",
        "-i",
        str(Path.home() / ".ssh" / "id_ed25519_agenthub"),
        "root@" + host,
    ]


def primary_reachable():
    # A failed SSH login alone does not mean the production host is down.
    for _ in range(2):
        try:
            with socket.create_connection((PRIMARY, 22), timeout=6):
                return True
        except OSError:
            continue
    return False


def confirm(label):
    question = (
        "准备启用备机并把网页与 MCP 切换到备机。\n"
        + label
        + "\n\n仅当旧主机已关机或隔离、不能再登录 QQ 时继续。"
        "快照之后的新数据可能缺失。确认接管吗？"
    )
    return ctypes.windll.user32.MessageBoxW(None, question, "Everything 灾难恢复", 0x124) == 6


def catalog():
    response = json.loads(backup._download(["list-system"], output=subprocess.PIPE))
    fmt.require(response["ok"] is True and type(response["names"]) is list)
    for name in response["names"]:
        match = fmt.BLOB.fullmatch(name)
        fmt.require(match and match[3] == "system")
    return sorted(response["names"], reverse=True)


def unseal(blob):
    age = Path(os.environ["LOCALAPPDATA"]) / "EverythingMemory/age-v1.4.0/age.exe"
    return subprocess.run(
        [str(age), "-d", "-i", str(PRIVATE / "identity.txt")],
        input=blob,
        capture_output=True,
        check=True,
        timeout=120,
    ).stdout


def fetch(name, kind):
    match = fmt.BLOB.fullmatch(name)
    fmt.require(match and match[3] == kind)
    sealed = backup._download(["get", name], output=subprocess.PIPE)
    fmt.require(len(sealed) <= (fmt.APP_LIMIT + 4096 if kind == "system" else 1024**3))
    fmt.require(hashlib.sha256(sealed).hexdigest() == match[2])
    return unseal(sealed)


def _checkpoint(history, database):
    """A matching scan and account are necessary, not proof that QQ still has the anchor."""
    if not database or len(database) > 128 * 1024**2 or not hasattr(sqlite3.Connection, "deserialize"):
        return "unchecked"
    try:
        with closing(sqlite3.connect(":memory:")) as db:
            db.deserialize(database)
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA query_only=ON")
            batch = db.execute("SELECT run_id FROM history_control WHERE id=1").fetchone()
            if not batch or batch[0] != history["run_id"]:
                return "rescan"
            match = db.execute(
                "SELECT 1 FROM group_history_source WHERE account=? LIMIT 1", (history["account"],)
            ).fetchone()
            return "aligned" if match else "rescan"
    except (sqlite3.Error, ValueError, OverflowError):
        return "unchecked"


def secondary_status(doc, database=None):
    """Inspect the optional export only after verification of the system signature.

    Decrypted bridge data never enters the target header or the UI. Damage to
    this separate archive must not prevent restoration of the main database.
    """
    if "secondary" not in doc:
        return {"status": "absent"}
    try:
        from . import qq_archive

        item = doc["secondary"]
        fmt.require(type(item) is dict and item.keys() == {"format", "created", "sealed"})
        fmt.require(type(item["format"]) is int and item["format"] == 1)
        stamp = datetime.fromisoformat(doc["created_at"])
        fmt.require(stamp.tzinfo is not None)
        fmt.require(type(item["created"]) is int and 0 < item["created"] <= stamp.timestamp())
        sealed = fmt.decode(item["sealed"])
        qq_archive.validate_ciphertext(sealed)
        raw = unseal(sealed)
        result = qq_archive.validate_plaintext(raw, expected_created=item["created"])
        status = {"status": "verified", "files": result["files"], "history": result["history"]}
        if database is not None and result["history"]:
            saved = json.loads(raw)["files"][qq_archive._HISTORY]["text"]
            status["checkpoint"] = _checkpoint(json.loads(saved), database)
        return status
    except Exception:  # noqa: BLE001 - never include decryption errors or private values in diagnostics
        return {"status": "invalid"}


def prepare(name, activate, *, secondary_check=None):
    packet = fetch(name, "system")
    public = (PRIVATE / "sign.pub").read_bytes()
    doc = fmt.verify(packet, public)
    identity = unseal(fmt.decode(doc["runtime"]["wrapped"]))
    fmt.require(b"AGE-SECRET-KEY-1" in identity)
    secrets = json.loads(unseal(fmt.decode(doc["secrets"])))
    fmt.check_secrets({k: fmt.decode(v) for k, v in secrets.items()}, public)
    database = fetch(doc["database"]["name"], "sqlite3")
    fmt.require(hashlib.sha256(database).hexdigest() == doc["database"]["snapshot_sha256"])
    if secondary_check is not None:
        secondary_check.update(secondary_status(doc, database))
    header = {
        "name": name,
        "signed": fmt.encode(packet),
        "runtime_key": fmt.encode(identity),
        "db_bytes": len(database),
    }
    # A rehearsal verifies the real credentials in memory on the PC, but sends none to the vault.
    if activate:
        header["credentials"] = secrets
    line = fmt.dump(header)
    fmt.require(len(line) <= fmt.APP_LIMIT * 2)
    return line + b"\n" + database


def remote(action, data=b""):
    fmt.require(action in ("status", "drill", "activate", "resume", "stage-ha"))
    result = subprocess.run(
        [*_admin(STANDBY), f"/usr/bin/python3 -IB {HELPER} {action}"],
        input=data,
        capture_output=True,
        timeout=1000,
        check=False,
    )
    if not result.stdout or len(result.stdout) > 32000:
        raise Failure("standby")
    report = json.loads(result.stdout)
    if result.returncode or report.get("ok") is not True:
        step = report.get("step")
        if (
            not isinstance(step, str)
            or not step.isascii()
            or not step.replace("_", "").isalnum()
            or len(step) > 48
        ):
            step = "standby"
        raise Failure(step)
    return report


def recover(activate=False, name=None):
    if activate and primary_reachable():
        raise Failure("primary_online")
    status = remote("status")
    if activate and status.get("automatic"):
        raise Failure("automatic")
    if activate and status["phase"] in {"installed", "active"}:
        if not confirm("备机已安装，重试启动和客户端连接，保留现有数据库。"):
            raise Failure("cancelled")
        if primary_reachable():
            raise Failure("primary_online")
        report = remote("resume")
    else:
        names = catalog()
        if not names:
            raise Failure("empty_vault")
        if name is None:
            name = status.get("pending") if activate and status["phase"] == "installing" else names[0]
        if name not in names:
            raise Failure("unknown_backup")
        extra = {}
        data = prepare(name, activate, secondary_check=extra)
        if activate:
            if not confirm("恢复点为 " + name.split("-")[1] + "（UTC）"):
                raise Failure("cancelled")
            if primary_reachable():
                raise Failure("primary_online")
        report = remote("activate" if activate else "drill", data)
        report["secondary"] = extra
    if activate:
        partial = (
            report["phase"] == "installed"
            and type(report.get("qq_ready")) is bool
            and type(report.get("backup_ready")) is bool
            and not (report["qq_ready"] and report["backup_ready"])
        )
        fmt.require((report["phase"] == "active" or partial) and report.get("web_ready") is True)
        from .dr_switch import switch_clients

        try:
            switch_clients()
        except RuntimeError:
            raise Failure("clients") from None
    return report


MESSAGES = {
    "automatic": "已由双机自动接管服务管理。请运行 HAStatus.cmd 查看状态，禁止手工覆盖实时库。",
    "primary_online": "主机的 SSH 仍可连接，已阻止双机同时登录。请先确认旧主机已关机或隔离。",
    "cancelled": "已取消接管。",
    "empty_vault": "没有完整系统恢复点。",
    "clients": "备机已启动，客户端切换失败。排查本机 SSH 后再运行即可，不会覆盖备机数据库。",
    "standby": "备机连接失败。请检查 SSH、管理员密钥和备机状态。",
}


def main(argv=None):
    parser = argparse.ArgumentParser(description="默认演练，只有 --activate 会接管服务。")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--activate", action="store_true")
    action.add_argument("--list", action="store_true")
    parser.add_argument("--name")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if sys.platform != "win32":
        parser.error("需要已配置恢复钥匙的 Windows 电脑。")
    try:
        if args.list:
            print("\n".join(catalog()))
            return 0
        if not args.json:
            print("正在检查备份签名、程序、数据和模型。备机离线演练可能需要数分钟。", flush=True)
        report = recover(args.activate, args.name)
        if args.json:
            print(json.dumps(report, ensure_ascii=True))
        elif args.activate:
            print("备机已启动，网页与 MCP 已转向备机。请在 QQ 面板复核连接，重新打开已连接的 Agent。")
            print("主机恢复前，新备份暂存在同一台备机。请保持旧主机隔离。")
            if not report.get("qq_ready"):
                print("QQ 连接尚未确认，请检查机器人状态和平台网络设置。")
            if not report.get("backup_ready"):
                print("备机的本地加密备份没有通过验证，请检查定时任务和备份日志。")
        else:
            print(f"整套恢复演练通过。恢复点 {report['created_at']}。")
            print("已检查程序、配置、数据库、CPU 摘要、向量检索、网页和 MCP。")
            print("没有更改在线服务或登录第二个 QQ 机器人。")
        if not args.json and "secondary" in report:
            extra = report["secondary"]
            if extra["status"] == "verified":
                print("已在本机核验小号程序、来源密钥与设置。登录态未备份，未启动小号。")
                if not extra["history"]:
                    print("本次未含分页进度，恢复小号后需重新扫描。")
                elif extra.get("checkpoint") == "aligned":
                    print("分页进度与数据库中的扫描批次和账号一致。登录后还需确认 QQ 能定位旧消息。")
                elif extra.get("checkpoint") == "rescan":
                    print("分页进度与数据库批次或账号未能匹配，恢复时保留原来源密钥，重新扫描去重。")
                else:
                    print("无法核对分页进度，恢复后请先复查账号和扫描批次。")
            elif extra["status"] == "absent":
                print("本次恢复点不含小号附加包。")
            else:
                print("小号附加包未通过核验，主系统恢复不受影响。")
        return 2 if args.activate and report["phase"] == "installed" else 0
    except Exception as exc:  # noqa: BLE001 - no subcommand output or decrypted fields in errors
        reason = str(exc) if isinstance(exc, Failure) else "verification"
        if args.json:
            print(json.dumps({"ok": False, "step": reason}))
        else:
            print(MESSAGES.get(reason, f"恢复未完成，检查阶段 {reason}。请参阅 deploy/RECOVERY.md。"))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
