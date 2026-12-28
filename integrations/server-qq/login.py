"""Local manual sign-in over the existing host-key-checked administrator channel."""

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from deploy import dr_windows

SCRIPT = "/usr/bin/python3 -IB /opt/everything-qq/window/window.py"


def request(action: str) -> dict:
    if not re.fullmatch(r"(?:view|status|click:[0-9]{1,3}:[0-9]{1,3})", action):
        raise ValueError("无效的面板操作。")
    process = subprocess.run(
        [*dr_windows._admin(dr_windows.PRIMARY), SCRIPT],
        cwd=ROOT,
        input=(action + "\n").encode("ascii"),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
        check=True,
        timeout=12,
    )
    if not 1 <= len(process.stdout) <= 1_300_000:
        raise ValueError("登录面板暂时不可用。")
    info = json.loads(process.stdout)
    if not isinstance(info, dict):
        raise TypeError("登录面板暂时不可用。")
    return info


if __name__ == "__main__":
    if sys.argv[1:] == ["--status"]:
        info = request("status")
        print(json.dumps({k: v for k, v in info.items() if k != "image"}))
    else:
        from panel import run

        run(request)
