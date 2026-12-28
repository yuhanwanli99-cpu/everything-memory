"""Send just the second account's login window to the local owner's SSH client.

No screen files, shell actions, free-form keystrokes, desktop streaming or other
windows. Image and coordinate handling are done under the isolated QQ user.
"""

import base64
import ctypes
import io
import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path

DISPLAY = ":117"
STATE = Path("/run/eqqbridge/status.json")
METRICS = Path("/run/eqqclient/counters.json")
LOGIN = re.compile(
    r'^\s*(0x[0-9a-f]+) "QQ": \("qq" "QQ"\)\s+320x460\+(\d+)\+(\d+)\s+\+\d+\+\d+\s*$',
    re.MULTILINE,
)
CLICK = re.compile(r"click:(\d{1,3}):(\d{1,3})", re.ASCII)


def _snapshot(path):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 8192:
            raise ValueError("Invalid state")
        data = json.loads(os.read(fd, 8193))
        if not isinstance(data, dict):
            raise TypeError("Invalid state")
        return data
    finally:
        os.close(fd)


def read_state():
    try:
        raw = _snapshot(STATE)
        age = time.time() - raw["seen_at"]
        kind = raw["state"]
        if not -2 < age < 35 or kind not in ("ready", "login", "loaded", "mismatch"):
            return {"state": "offline"}
        out = {"state": kind, "seconds": max(0, int(age))}
        for name in (
            "accepted",
            "pending",
            "failed",
            "duplicate",
            "rejected",
            "replica_pending",
            "chat_requests",
            "chat_group",
            "chat_answers",
            "chat_failed",
        ):
            if type(raw.get(name)) is int and 0 <= raw[name] < 2**63:
                out[name] = raw[name]
        if kind == "ready":
            try:
                client = _snapshot(METRICS)
                for name in ("sent", "unconfirmed", "no_route", "direct", "mention"):
                    if type(client.get(name)) is int and 0 <= client[name] < 2**63:
                        out[name] = client[name]
            except (OSError, ValueError, TypeError, RecursionError):
                pass
        return out
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return {"state": "starting"}


def find_login():
    query = subprocess.check_output(
        ["/usr/bin/xwininfo", "-root", "-tree"], stderr=subprocess.DEVNULL, timeout=1
    ).decode("utf-8", "replace")
    matches = LOGIN.findall(query)
    if len(matches) != 1:
        return None
    xid, x, y = matches[0]
    info = subprocess.check_output(
        ["/usr/bin/xwininfo", "-id", xid], stderr=subprocess.DEVNULL, timeout=1
    )
    if b"Map State: IsViewable" not in info or int(x) > 960 or int(y) > 440:
        return None
    return int(x), int(y)


def click_at(x, y):
    # A manual click selected by the person using the local login panel.
    xlib = ctypes.CDLL("libX11.so.6")
    xtest = ctypes.CDLL("libXtst.so.6")
    ptr = ctypes.c_void_p
    integer = ctypes.c_int
    delay = ctypes.c_ulong
    xlib.XOpenDisplay.argtypes = [ctypes.c_char_p]
    xlib.XOpenDisplay.restype = ptr
    xlib.XSync.argtypes = [ptr, integer]
    xlib.XCloseDisplay.argtypes = [ptr]
    xtest.XTestFakeMotionEvent.argtypes = [ptr, integer, integer, integer, delay]
    xtest.XTestFakeButtonEvent.argtypes = [ptr, ctypes.c_uint, integer, delay]
    display = xlib.XOpenDisplay(DISPLAY.encode())
    if not display:
        return
    try:
        xtest.XTestFakeMotionEvent(display, 0, x, y, 0)
        xtest.XTestFakeButtonEvent(display, 1, 1, 0)
        xtest.XTestFakeButtonEvent(display, 1, 0, 35)
        xlib.XSync(display, 0)
    finally:
        xlib.XCloseDisplay(display)


def window(action):
    from PIL import ImageGrab

    loc = find_login()
    if not loc:
        return
    x, y = loc
    if action == "view":
        image = ImageGrab.grab(bbox=(x, y, x + 320, y + 460), xdisplay=DISPLAY)
        if image.size == (320, 460) and loc == find_login():
            data = io.BytesIO()
            image.save(data, format="PNG")
            sys.stdout.buffer.write(data.getvalue())
        return
    match = CLICK.fullmatch(action)
    if match:
        dx, dy = map(int, match.groups())
        if dx < 320 and dy < 460 and loc == find_login():
            click_at(x + dx, y + dy)


def handle(action):
    import pwd

    result = read_state()
    if result["state"] != "login" or action == "status":
        return result
    if action != "view" and not CLICK.fullmatch(action):
        return result
    client = pwd.getpwnam("eqqclient")
    # The child receives no root filesystem access, superuser groups or SSH stdin.
    proc = subprocess.run(
        ["/usr/bin/python3", "-IB", __file__, "--login-window", action],
        check=False,
        input=b"",
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=5,
        user=client.pw_uid,
        group=client.pw_gid,
        extra_groups=[],
        cwd="/",
        env={"DISPLAY": DISPLAY, "XAUTHORITY": "/run/eqqclient/Xauthority", "LANG": "C.UTF-8"},
    )
    final = read_state()
    if final["state"] != "login":
        return final
    if action != "view":
        return {"clicked": proc.returncode == 0}
    if proc.returncode == 0 and proc.stdout.startswith(b"\x89PNG") and len(proc.stdout) < 900000:
        final["image"] = base64.b64encode(proc.stdout).decode("ascii")
    else:
        final["state"] = "loaded"
    return final


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--login-window":
        window(sys.argv[2])
        sys.exit(0)
    action = sys.stdin.buffer.readline(64).decode("ascii").strip()
    try:
        print(json.dumps(handle(action), separators=(",", ":")))
    except (OSError, KeyError, ValueError, subprocess.SubprocessError):
        print('{"state":"offline"}')
