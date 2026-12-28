"""Windows MCP launcher. Run .venv/Scripts/python.exe -B -m deploy.ha_client in the project.

Without data/ha.json this starts the original everything-mcp alias directly.
With it, both SSH bridges must support the fixed ha-probe command. Only a fresh
client connection can choose a different node. Never replay a session after EOF.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

if __package__:
    from . import windows_link as link
else:  # Clients without a cwd option can use the absolute path to this script.
    import windows_link as link

ALIASES = ("everything-mcp", "everything-mcp-ha")
NO_WINDOW = 0x08000000


def _args(alias):
    if alias not in ALIASES:
        raise ValueError("Unexpected MCP alias")
    executable = Path(os.environ["SystemRoot"]) / "System32" / "OpenSSH" / "ssh.exe"
    return [
        str(executable),
        "-T",
        "-o",
        "BatchMode=yes",
        "-o",
        "ClearAllForwardings=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "ConnectTimeout=5",
        "-o",
        "ServerAliveInterval=10",
        "-o",
        "ServerAliveCountMax=2",
        alias,
    ]


def _ready(alias):
    # The probe must never consume an initialize request already waiting on fd 0.
    try:
        probe = subprocess.run(
            [*_args(alias), "ha-probe"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=NO_WINDOW,
            timeout=8,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return probe.returncode == 0 and probe.stdout.splitlines() == [b"everything-mcp-ready"]


def select_alias():
    if not link.ha_enabled():
        return ALIASES[0]
    # The browser may be closed or reconnecting. Local status is only an ordering
    # hint, never authority to run a command or a host supplied by an HTTP peer.
    status = link.deployment(timeout=0.6)
    standby = isinstance(status, dict) and status.get("role") == "recovered"
    order = reversed(ALIASES) if standby else ALIASES
    return next((alias for alias in order if _ready(alias)), None)


def main():
    if sys.platform != "win32":
        return 1
    try:
        alias = select_alias()
        if not alias:
            print("Everything MCP is not ready. Reconnect after recovery.", file=sys.stderr)
            return 1
        # Duplicate the original OS handles into exactly one SSH session. Python
        # never decodes, buffers, translates newlines, or resends protocol bytes.
        return subprocess.run(
            _args(alias),
            stdin=0,
            stdout=1,
            stderr=2,
            creationflags=NO_WINDOW,
            check=False,
        ).returncode
    except (OSError, KeyError, subprocess.SubprocessError):
        print("Everything MCP could not start SSH.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
