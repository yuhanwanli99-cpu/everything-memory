"""Resolve only the personal OpenCode Go key and return redacted allowance data."""

from __future__ import annotations

import json
import sys
from os import getenv
from pathlib import Path

import httpx
import yaml

from .deployment import credential, hosted

USAGE_URL = "https://opencode.ai/inference/go/v1/usage"
KEY_NAME = "OPENCODE_GO_API_KEY"


class GoError(Exception):
    """Only pass fixed, user-facing messages here. Never include upstream response text."""

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code

    @classmethod
    def http(cls, status_code: int) -> GoError:
        message = {
            401: "Go 密钥认证失败，无法判断订阅是否有效。请核对当前密钥。",
            403: "当前密钥没有所需的 Go 权限，请核对工作区和订阅。",
            429: "Go 请求受限，请稍后再试。",
        }.get(status_code, "未能完成 Go 请求。")
        return cls(f"HTTP {status_code}  {message}", status_code)


def _key(value: object) -> str:
    if not isinstance(value, str):
        return ""
    key = value.strip()
    return key if key and all("!" <= char <= "~" for char in key) else ""


def _local_root(variable: str, default: str) -> Path | None:
    configured = getenv(variable)
    root = Path(configured) if configured else Path.home() / default
    if not root.is_absolute() or root.anchor.replace("\\", "/").startswith("//"):
        return None
    if sys.platform == "win32":
        # Exclude mapped network drives in addition to UNC and device paths.
        import ctypes

        if ctypes.windll.kernel32.GetDriveTypeW(root.anchor) not in (2, 3, 5, 6):
            return None
    return root


def _dsh_key() -> str:
    try:
        root = _local_root("DSH_HOME", ".dsh")
        if root is None:
            return ""
        saved = yaml.safe_load((root / ".credentials.yaml").read_text(encoding="utf-8-sig"))
        refs = saved.get("refs") if isinstance(saved, dict) else None
        return _key(refs.get(KEY_NAME)) if isinstance(refs, dict) else ""
    except (OSError, ValueError, TypeError, RuntimeError, OverflowError, yaml.YAMLError):
        return ""


def _legacy_key() -> str:
    # OpenCode v2 no longer updates auth.json. Do not inspect its database or OAuth tokens.
    try:
        root = _local_root("XDG_DATA_HOME", ".local/share")
        if root is None:
            return ""
        saved = json.loads((root / "opencode" / "auth.json").read_text(encoding="utf-8-sig"))
        entry = saved.get("opencode-go") if isinstance(saved, dict) else None
        if isinstance(entry, dict) and entry.get("type") == "api":
            return _key(entry.get("key"))
    except (OSError, ValueError, RuntimeError):
        pass
    return ""


def load_key() -> tuple[str, str]:
    """Read lazily, without caching, logging, expanding references, or touching other providers."""
    if hosted():
        key = _key(credential("go.key"))
        return (key, "systemd") if key else ("", "")
    if key := _key(getenv(KEY_NAME)):
        return key, "env"
    if key := _dsh_key():
        return key, "DSH"
    if key := _legacy_key():
        return key, "OpenCode"
    return "", ""


def usage(client: httpx.Client, key: str) -> dict[str, dict[str, str | int]]:
    """Return the three numeric meters and allowlisted statuses from a trusted HTTP client."""
    if not _key(key):
        raise GoError("缺少可用的 Go API 密钥。")
    try:
        response = client.get(
            USAGE_URL,
            headers={"Authorization": f"Bearer {key.strip()}"},
            auth=None,
            follow_redirects=False,
        )
    except (OSError, httpx.HTTPError, httpx.InvalidURL, ValueError, RuntimeError):
        raise GoError("无法查询 Go 用量，请检查网络。") from None
    if response.status_code != 200:
        raise GoError.http(response.status_code)
    try:
        meters = response.json()["usage"]
        result = {}
        for field in ("rolling", "weekly", "monthly"):
            status = meters[field]["status"]
            used = meters[field]["percent"]
            if status not in ("ok", "rate-limited") or type(used) is not int or not 0 <= used <= 100:
                raise ValueError
            result[field] = {"status": status, "percent": used}
        return result
    except (KeyError, TypeError, ValueError, OverflowError, RuntimeError):
        raise GoError("未能验证 Go 用量数据。") from None
