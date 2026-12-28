"""Switch Windows clients only after the recovered server is promoted."""

from __future__ import annotations

import http.client
import json
import os
import re
import subprocess
import sys
import time
from fnmatch import fnmatchcase
from pathlib import Path
from uuid import uuid4

from . import windows_link as link

ROOT = Path(__file__).resolve().parents[1]
TARGETS = {"everything-web", "everything-mcp"}
OLD, NEW = "192.0.2.71", "198.51.100.72"


def _require(condition):
    if not condition:
        raise ValueError()


def _rewrite(original: bytes) -> bytes:
    """Validate both independent stanzas before publishing either change."""
    lines = original.decode("ascii").splitlines(keepends=True)
    blocks = {}
    current = None
    for index, line in enumerate(lines):
        text = re.split(r"(?<!\S)#", line, maxsplit=1)[0].rstrip()
        if not text:
            continue
        option = re.fullmatch(r"\s*([a-zA-Z0-9]+)(?:\s*=\s*|\s+)(.+)", text)
        _require(option is not None)
        key, value = option[1].lower(), option[2]
        _require(key not in {"include", "match"})
        if key == "host":
            current = value.lower()
            # Shared aliases and wildcard overrides cannot safely be edited in isolation.
            for pattern in current.split():
                if any(fnmatchcase(name, pattern.strip('"').lstrip("!")) for name in TARGETS):
                    _require(current in TARGETS)
            if current in TARGETS:
                _require(current not in blocks)
                blocks[current] = set()
        elif key in {"hostname", "user"}:
            _require(current is not None)
            if current not in TARGETS:
                continue
            _require(key not in blocks[current])
            blocks[current].add(key)
            if key == "user":
                _require(value == "everything-link")
            else:
                _require(value in {OLD, NEW})
                start, end = option.span(2)
                lines[index] = line[:start] + NEW + line[end:]
    _require(blocks.keys() == TARGETS and all(b == {"hostname", "user"} for b in blocks.values()))
    return "".join(lines).encode("ascii")


def _write_private(path, data):
    """Create exclusively with a protected owner-only DACL before writing any bytes."""
    import pywintypes
    import win32api
    import win32con
    import win32file
    import win32security as security

    token = security.OpenProcessToken(win32api.GetCurrentProcess(), security.TOKEN_QUERY)
    try:
        sid = security.ConvertSidToStringSid(security.GetTokenInformation(token, security.TokenUser)[0])
    finally:
        token.Close()
    attributes = pywintypes.SECURITY_ATTRIBUTES()
    attributes.bInheritHandle = False
    attributes.SECURITY_DESCRIPTOR = security.ConvertStringSecurityDescriptorToSecurityDescriptor(
        f"D:P(A;;FA;;;{sid})", security.SDDL_REVISION_1
    )
    handle = win32file.CreateFile(
        str(path),
        win32con.GENERIC_WRITE,
        0,
        attributes,
        win32con.CREATE_NEW,
        win32con.FILE_ATTRIBUTE_NORMAL,
        None,
    )
    try:
        try:
            error, written = win32file.WriteFile(handle, data)
            _require(not error and written == len(data))
            win32file.FlushFileBuffers(handle)
        finally:
            handle.Close()
    except Exception:
        path.unlink(missing_ok=True)
        raise


def _replace(config, staged):
    # ReplaceFileW with flags=0 preserves the original DACL and rejects ACL merge errors.
    from ctypes.wintypes import BOOL, DWORD, LPCWSTR, LPVOID

    replace = link._api("ReplaceFileW", BOOL, LPCWSTR, LPCWSTR, LPCWSTR, DWORD, LPVOID, LPVOID)
    _require(replace(str(config), str(staged), None, 0, None, None))


def _regular(path):
    return path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1


def _publish(config):
    _require(_regular(config) and not config.parent.is_symlink() and not config.parent.is_junction())
    original = config.read_bytes()
    updated = _rewrite(original)
    if original == updated:
        return
    prefix = ".everything-switch-" + uuid4().hex
    backup = config.with_name(prefix + ".bak")
    staged = config.with_name(prefix + ".tmp")
    _write_private(backup, original)
    _require(backup.read_bytes() == original)
    _write_private(staged, updated)
    try:
        _require(_regular(config) and config.read_bytes() == original)
        _replace(config, staged)
    finally:
        staged.unlink(missing_ok=True)
    _require(config.read_bytes() == updated)


def _status():
    """A refused connect alone means the port is vacant. Never follow redirects."""
    conn = http.client.HTTPConnection(link.HOST, link.PORT, timeout=4)
    try:
        try:
            conn.connect()
        except ConnectionRefusedError:
            return "free"
        conn.request("GET", "/api/status")
        with conn.getresponse() as response:
            if response.status != 200:
                return "occupied"
            body = response.read(65537)
            if len(body) > 65536:
                return "occupied"
            info = json.loads(body)
        if (
            isinstance(info, dict)
            and info.get("app") == "everything-memory"
            and info.get("demo") is False
            and isinstance(info.get("deployment"), dict)
            and info["deployment"].get("kind") == "vps"
            and info["deployment"].get("role") == "recovered"
        ):
            return "recovered"
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        pass
    finally:
        conn.close()
    return "occupied"


def _marker(*, starting=False):
    if not os.path.lexists(link.MARKER):
        return None
    _require(_regular(link.MARKER))
    token = link.MARKER.read_bytes()
    if starting and not token:
        # windows_link creates the file exclusively before flushing the manager PID.
        return None
    _require(re.fullmatch(rb"[1-9][0-9]{0,9}", token))
    return token


def _connected(token):
    if token is None or _status() != "recovered":
        return False
    with link._manager() as idle:
        return not idle and _marker() == token


def _stop():
    token = _marker()
    if _connected(token):
        return False
    if token is not None:
        _require(_marker() == token and link.main(["--stop"]) == 0)
    # Removing the marker signals shutdown. The manager holds its mutex until the SSH job closes.
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        with link._manager() as idle:
            if idle and _marker() is None and _status() == "free":
                return True
        time.sleep(0.4)
    raise TimeoutError()


def _start(python):
    process = subprocess.Popen(
        [str(python), "-B", "-X", "utf8", "run.py", "--personal"],
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=0x08000000,  # CREATE_NO_WINDOW
    )
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if _connected(_marker(starting=True)):
            return
        _require(process.poll() is None)
        time.sleep(0.5)
    raise TimeoutError()


def switch_clients() -> None:
    """Leave a published switch in place on failure. A retry must never roll back."""
    stage = "environment"
    try:
        _require(sys.platform == "win32")
        config = Path(os.environ["USERPROFILE"]) / ".ssh" / "config"
        python = ROOT / ".venv" / "Scripts" / "python.exe"
        # Without this flag run.py --personal would create or open a local database.
        _require(_regular(ROOT / "data" / "server.json"))
        _require(config.is_absolute() and python.is_file() and (ROOT / "run.py").is_file())
        stage = "config"
        _publish(config)
        stage = "stop"
        if _stop():
            stage = "start"
            _start(python)
    except Exception:  # noqa: BLE001 - keep SSH settings, account information and URLs private
        raise RuntimeError("dr_switch_" + stage) from None
