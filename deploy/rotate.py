"""Manual console-only rotation. Verify before replacing a single host-encrypted secret."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import warnings
from dataclasses import asdict
from getpass import GetPassWarning, getpass
from pathlib import Path

import httpx

from everything.go_credentials import GoError, usage
from everything.qq_config import Bot
from everything.qq_reply import QQReplyClient, QQReplyError

DIRECTORY = Path("/etc/everything")
NAMES = {"go": "go.key", "qq": "qq.json"}


def rotate(kind: str) -> None:
    name = NAMES[kind]
    destination = DIRECTORY / (kind + ".cred")
    if not destination.is_file() or destination.is_symlink():
        raise ValueError
    if kind == "qq":
        config = Bot(input("QQ AppID ").strip(), getpass("QQ AppSecret ").strip(), mode="open")
        with QQReplyClient(config.app_id, config.secret, None) as client:
            client.gateway()
        value = json.dumps(asdict(config)).encode()
    else:
        key = getpass("OpenCode Go API key ").strip()
        with httpx.Client(timeout=12, trust_env=False, follow_redirects=False) as client:
            usage(client, key)
        value = key.encode()
    with tempfile.TemporaryDirectory(dir=DIRECTORY) as folder:
        encrypted = Path(folder) / "encrypted"
        subprocess.run(
            [
                "/usr/bin/systemd-creds",
                "encrypt",
                "--with-key=host",
                "--name=" + name,
                "-",
                str(encrypted),
            ],
            input=value,
            capture_output=True,
            check=True,
            timeout=20,
        )
        if not encrypted.stat().st_size:
            raise ValueError
        encrypted.chmod(0o600)
        encrypted.replace(destination)


def main():
    if not sys.platform.startswith("linux") or os.geteuid() != 0 or not sys.stdin.isatty():
        print("需要在服务器的管理员交互终端中运行。", file=sys.stderr)
        return 2
    try:
        kind = input("输入 go 或 qq 更新其中一项，其他输入退出 ").strip()
        if kind not in NAMES:
            return 2
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            rotate(kind)
    except (
        EOFError,
        KeyboardInterrupt,
        GetPassWarning,
        GoError,
        QQReplyError,
        OSError,
        ValueError,
        subprocess.SubprocessError,
    ):
        print("更新未完成，请检查终端、凭据和服务器状态。", file=sys.stderr)
        return 1
    print("凭据已验证并加密保存，重启 everything.service 后生效。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
