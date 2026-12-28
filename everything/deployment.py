"""Only the systemd service owns live secrets. The Windows client just launches SSH."""

from __future__ import annotations

import os
from pathlib import Path

from .runtime import PERSONAL_DB

LINK_FLAG = PERSONAL_DB.with_name("server.json")
MCP_ARGS = (
    "-T",
    "-o",
    "BatchMode=yes",
    "-o",
    "ClearAllForwardings=yes",
    "-o",
    "StrictHostKeyChecking=yes",
    "everything-mcp",
)


def hosted():
    return os.getenv("EVERYTHING_VPS") == "1"


def linked(db: Path):
    return os.name == "nt" and LINK_FLAG.is_file() and db.expanduser().resolve() == PERSONAL_DB.resolve()


def credential(name: str):
    if not hosted() or name not in ("go.key", "qq.json"):
        return ""
    directory = os.getenv("CREDENTIALS_DIRECTORY")
    if not directory or not Path(directory).is_absolute():
        return ""
    try:
        return (Path(directory) / name).read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return ""
