"""Windows recovery client. Default is an isolated, non-destructive restore drill."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from datetime import datetime
from pathlib import Path

from .check_restored import check

PRIVATE = Path.home() / ".ssh" / "everything-recovery"
NAME = re.compile(r"everything-([0-9]{8}T[0-9]{6}Z)-([a-f0-9]{64})\.sqlite3\.age")


class RestoreError(Exception):
    """A fixed label safe to report even on an untrusted or broken SSH connection."""


def parse_name(name):
    match = NAME.fullmatch(name) if isinstance(name, str) else None
    if not match:
        raise RestoreError("name")
    try:
        datetime.strptime(match[1], "%Y%m%dT%H%M%SZ")
    except ValueError:
        raise RestoreError("date") from None
    return match[2]


def _run(argv, *, output, timeout, stage):
    try:
        return subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=True,
        ).stdout
    except (subprocess.SubprocessError, OSError):
        raise RestoreError(stage) from None


def _download(command, *, output):
    ssh = Path(os.environ["SystemRoot"]) / "System32" / "OpenSSH" / "ssh.exe"
    return _run(
        [
            str(ssh),
            "-T",
            "-o",
            "BatchMode=yes",
            "-o",
            "ClearAllForwardings=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "everything-backups",
            *command,
        ],
        output=output,
        timeout=600 if command[0] == "get" else 30,
        stage="ssh",
    )


def list_names():
    raw = _download(["list"], output=subprocess.PIPE)
    if len(raw) > 500_000:
        raise RestoreError("list")
    response = json.loads(raw)
    if not isinstance(response, dict) or response.get("ok") is not True:
        raise RestoreError("list")
    names = response.get("names")
    if not isinstance(names, list) or len(names) > 3650:
        raise RestoreError("list")
    for name in names:
        parse_name(name)
    return sorted(names, reverse=True)


def _replay(path, journal):
    """Verify and replay in quarantine. The supplied ledger is never written to."""
    from everything import erasure
    from everything.memory import Memory

    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            lineage, previous = erasure._read(db)
        source = Path(journal).resolve(strict=True)
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("BEGIN")
            other, current = erasure._read(db)
            if other != lineage or not previous <= current:
                raise RestoreError("erasure")
            ledger = erasure.journal_path(path, lineage)
            ledger.touch(mode=0o600, exist_ok=False)
            with closing(sqlite3.connect(ledger)) as dst, dst:
                erasure._initialize(dst, "main", lineage, current)
        Memory(path, historical_restore=True)
        with closing(sqlite3.connect(path)) as db:
            if db.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
                raise RestoreError("erasure")
    except (OSError, sqlite3.Error, TypeError, ValueError):
        raise RestoreError("erasure") from None


def _restore(folder, name, expected, keep, journal=None):
    digest = parse_name(name)
    encrypted = folder / "snapshot.age"
    restored = folder / "restored.sqlite3"
    with encrypted.open("xb") as stream:
        _download(["get", name], output=stream)
    with encrypted.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise RestoreError("ciphertext")
    age = Path(os.environ["LOCALAPPDATA"]) / "EverythingMemory" / "age-v1.4.0" / "age.exe"
    _run(
        [
            str(age),
            "--decrypt",
            "-i",
            str(PRIVATE / "identity.txt"),
            "-o",
            str(restored),
            str(encrypted),
        ],
        output=subprocess.DEVNULL,
        timeout=300,
        stage="decrypt",
    )
    with restored.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if expected is not None and actual != expected:
        raise RestoreError("snapshot_digest")
    result = check(restored)
    if not result.get("ok") or result.get("sha256") != actual:
        raise RestoreError("validation")
    if journal is not None:
        _replay(restored, journal)
        result = check(restored)
        if not result.get("ok"):
            raise RestoreError("erasure_validation")
    result.update(
        name=name,
        ciphertext_verified=True,
        source_verified=expected is not None,
        kept=keep,
        archive_sha256=actual,
        erasure_replayed=journal is not None,
    )
    if keep:
        # The Windows rename is no-clobber. Never publish to an application database.
        destination = PRIVATE / ("restored-" + name.removeprefix("everything-").removesuffix(".age"))
        if destination.exists():
            raise RestoreError("already_restored")
        restored.rename(destination)
        result["saved_as"] = destination.name
    return result


def restore(name=None, expected=None, keep=False, journal=None):
    if name is None:
        names = list_names()
        if not names:
            raise RestoreError("empty_vault")
        name = names[0]
    if not PRIVATE.is_dir() or not (PRIVATE / "identity.txt").is_file():
        raise RestoreError("identity")
    # Both the decrypted file and the independent app test copy inherit this restricted ACL.
    previous = tempfile.tempdir
    try:
        with tempfile.TemporaryDirectory(prefix="drill-", dir=PRIVATE) as temp:
            tempfile.tempdir = temp
            return _restore(Path(temp), name, expected, keep, journal)
    finally:
        tempfile.tempdir = previous


def main(argv=None):
    parser = argparse.ArgumentParser(description="检查异地加密备份，默认仅隔离恢复，验证后清理。")
    parser.add_argument("--list", action="store_true", help="列出最近的密文文件名，时间为 UTC")
    parser.add_argument("--name", help="指定完整密文文件名，默认取最新一份")
    parser.add_argument("--expected-sha256", help="用发送端回执中的 snapshot_sha256 复核明文")
    parser.add_argument("--keep", action="store_true", help="验证后把独立副本保留到受保护目录")
    parser.add_argument("--erasures", type=Path, help="在隔离副本中重放最新的独立删除日志，再次验证索引")
    parser.add_argument("--summary", action="store_true", help="显示简短的恢复演练结果")
    opts = parser.parse_args(argv)
    if sys.platform != "win32" or (
        opts.list and (opts.keep or opts.name or opts.expected_sha256 or opts.erasures)
    ):
        parser.error("请在 Windows 上运行，--list 需单独使用。")
    try:
        report = (
            {"ok": True, "names": list_names()}
            if opts.list
            else restore(opts.name, opts.expected_sha256, opts.keep, opts.erasures)
        )
    except RestoreError as exc:
        report = {"ok": False, "error": str(exc)}
    except (ValueError, OSError, RecursionError, KeyError):
        report = {"ok": False, "error": "recovery"}
    if opts.summary and not opts.list and not opts.keep:
        if report["ok"]:
            stamp = datetime.strptime(report["name"].split("-")[1], "%Y%m%dT%H%M%SZ")
            print(f"异地恢复验证通过。备份时间为 {stamp} UTC。")
            print(
                f"已核对 {report['rows']['chat_turns']} 轮对话、{report['rows']['records']} 条记忆、"
                f"{report['bge_vectors']} 个向量，以及全文索引和只读 MCP 检索。"
            )
            print("临时副本已清理，在线库保持不变。")
        else:
            print(f"恢复检查失败（{report['error']}），请参阅 deploy/BACKUP.md。")
    else:
        print(json.dumps(report, ensure_ascii=True))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
