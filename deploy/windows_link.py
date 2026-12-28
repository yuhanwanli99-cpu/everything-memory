"""Keep a single Windows SSH forward to the Everything VPS, without a local database."""

from __future__ import annotations

import argparse
import ctypes
import http.client
import json
import os
import subprocess
import sys
import time
import webbrowser
from contextlib import contextmanager
from pathlib import Path

HOST, PORT = "127.0.0.1", 18428
URL = f"http://{HOST}:{PORT}/"
MARKER = Path(__file__).resolve().parents[1] / "data" / ".link-18428.running"
WEB_ALIASES = ("everything-web", "everything-web-ha")


def ha_enabled():
    # This is only an opt-in flag. Do not accept hosts or command lines from it.
    return MARKER.with_name("ha.json").is_file()


def _command(alias=None):
    if alias is not None and alias not in WEB_ALIASES:
        raise ValueError("Unexpected web alias")
    return (
        "ssh.exe",
        "-NT",
        "-o",
        "BatchMode=yes",
        "-o",
        "ExitOnForwardFailure=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        *(("-o", "ConnectTimeout=5") if alias else ()),
        "-o",
        "ServerAliveInterval=5" if alias else "ServerAliveInterval=20",
        "-o",
        "ServerAliveCountMax=2" if alias else "ServerAliveCountMax=3",
        "-L",
        "127.0.0.1:18428:/run/everything-ui/web.sock",
        alias or WEB_ALIASES[0],
    )


SSH = _command()


def deployment(timeout=4.0):
    """Return None only for a refused TCP connection. Never follow redirects or use a proxy."""
    # On Windows a refused loopback connect can take just over two seconds.
    conn = http.client.HTTPConnection(HOST, PORT, timeout=timeout)
    try:
        try:
            conn.connect()
        except ConnectionRefusedError:
            return None
        conn.request("GET", "/api/status")
        with conn.getresponse() as response:
            if response.status != 200:
                return False
            body = response.read(65537)
            if len(body) > 65536:
                return False
            info = json.loads(body)
        if (
            isinstance(info, dict)
            and info.get("app") == "everything-memory"
            and info.get("demo") is False
            and isinstance(info.get("deployment"), dict)
            and info["deployment"].get("kind") == "vps"
        ):
            return info["deployment"]
        return False
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        return False
    finally:
        conn.close()


def _probe():
    result = deployment()
    return None if result is None else bool(result)


def _api(name, result, *args):
    func = getattr(ctypes.WinDLL("kernel32", use_last_error=True), name)
    func.argtypes, func.restype = args, result
    return func


@contextmanager
def _manager():
    # A named object disappears automatically on process death. Only its creator
    # may replace a stale marker, and the marker remains deletable by --stop.
    from ctypes.wintypes import BOOL, HANDLE, LPCWSTR, LPVOID

    create = _api("CreateMutexW", HANDLE, LPVOID, BOOL, LPCWSTR)
    close = _api("CloseHandle", BOOL, HANDLE)
    ctypes.set_last_error(0)
    handle = create(None, False, r"Global\Everything.WebLink.18428")
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        close(handle)
        yield False
        return
    try:
        yield True
    finally:
        close(handle)


@contextmanager
def _ssh(alias=None):
    """Assign SSH to a kill-on-close job *at creation*, before it can run."""
    from ctypes import POINTER, Structure, byref, c_size_t, c_uint64, sizeof
    from ctypes.wintypes import BOOL, DWORD, HANDLE, LPCWSTR, LPVOID, LPWSTR, WORD

    class Limits(Structure):  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
        _fields_ = [
            ("time_limits", c_uint64 * 2),
            ("flags", DWORD),
            ("working_set", c_size_t * 2),
            ("active_limit", DWORD),
            ("affinity", c_size_t),
            ("classes", DWORD * 2),
            ("io_counters", c_uint64 * 6),
            ("memory_limits", c_size_t * 4),
        ]

    class Startup(Structure):  # STARTUPINFOEXW
        _fields_ = [
            ("cb", DWORD),
            ("strings", LPWSTR * 3),
            ("display", DWORD * 8),
            ("show", WORD),
            ("reserved_size", WORD),
            ("reserved", LPVOID),
            ("streams", HANDLE * 3),
            ("attributes", LPVOID),
        ]

    class Process(Structure):
        _fields_ = [("process", HANDLE), ("thread", HANDLE), ("pid", DWORD), ("tid", DWORD)]

    def require(ok):
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())

    create = _api("CreateJobObjectW", HANDLE, LPVOID, LPCWSTR)
    configure = _api("SetInformationJobObject", BOOL, HANDLE, DWORD, LPVOID, DWORD)
    init = _api("InitializeProcThreadAttributeList", BOOL, LPVOID, DWORD, DWORD, POINTER(c_size_t))
    update = _api(
        "UpdateProcThreadAttribute", BOOL, LPVOID, DWORD, c_size_t, LPVOID, c_size_t, LPVOID, LPVOID
    )
    delete = _api("DeleteProcThreadAttributeList", None, LPVOID)
    launch = _api(
        "CreateProcessW",
        BOOL,
        LPCWSTR,
        LPWSTR,
        LPVOID,
        LPVOID,
        BOOL,
        DWORD,
        LPVOID,
        LPCWSTR,
        POINTER(Startup),
        POINTER(Process),
    )
    close = _api("CloseHandle", BOOL, HANDLE)
    wait = _api("WaitForSingleObject", DWORD, HANDLE, DWORD)
    process = Process()
    job = HANDLE(create(None, None))
    require(job)
    try:
        limits = Limits(flags=0x2000)  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        require(configure(job, 9, byref(limits), sizeof(limits)))
        size = c_size_t()
        init(None, 1, 0, byref(size))
        attributes = ctypes.create_string_buffer(size.value)
        require(init(attributes, 1, 0, byref(size)))
        try:
            # PROC_THREAD_ATTRIBUTE_JOB_LIST. Only this SSH process joins our job.
            require(update(attributes, 0, 0x2000D, byref(job), sizeof(job), None, None))
            startup = Startup(cb=sizeof(Startup), attributes=ctypes.addressof(attributes))
            exe = Path(os.environ["SystemRoot"]) / "System32" / "OpenSSH" / "ssh.exe"
            line = ctypes.create_unicode_buffer(subprocess.list2cmdline(_command(alias)))
            flags = 0x08000000 | 0x00080000  # CREATE_NO_WINDOW | EXTENDED_STARTUPINFO_PRESENT
            require(
                launch(
                    str(exe), line, None, None, False, flags, None, None, byref(startup), byref(process)
                )
            )
            close(process.thread)
        finally:
            delete(attributes)
        yield lambda: wait(process.process, 0) == 258  # WAIT_TIMEOUT
    finally:
        close(job)
        if process.process:
            wait(process.process, 3000)
            close(process.process)


def _show(url):
    print("Everything  " + URL, flush=True)
    if url:
        webbrowser.open(url)


def _follow(url):
    """A concurrent start only waits for the existing manager, never takes its marker."""
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if _probe():
            _show(url)
            return 0
        time.sleep(0.5)
    print("已有隧道正在连接，暂未确认远端个人库。", file=sys.stderr)
    return 1


def _serve_ha(url, running, occupied):
    """Keep the last healthy route until its transport or application has failed."""
    index = failed = 0
    delay = 1
    while running():
        ready = False
        misses = 0
        with _ssh(WEB_ALIASES[index]) as alive:
            deadline = time.monotonic() + 10
            next_check = 0
            while running() and alive():
                if time.monotonic() >= next_check:
                    healthy = _probe()
                    if not running() or not alive():
                        break
                    if healthy:
                        if not ready:
                            _show(url)
                            url = None
                        ready = True
                        failed = misses = 0
                        delay = 1
                    elif ready:
                        # A forward can stay bound when the remote Unix socket disappears.
                        misses += 1
                        if misses >= 3:
                            break
                    elif time.monotonic() >= deadline:
                        break
                    next_check = time.monotonic() + (5 if healthy else 1)
                time.sleep(0.5)
        if not running():
            break
        # The previous Job is closed before anything else binds 18428. A broken
        # transport gets one reconnect on its last healthy host before changing sides.
        if not ready or misses >= 3:
            index = 1 - index
            failed += 1
        if failed >= 2:
            for _ in range(delay * 2):
                if not running():
                    return 0
                time.sleep(0.5)
            delay = min(15, delay * 2)
            failed = 0
        state = _probe()
        if state is not None:
            return occupied(state)
    return 0


def _serve(url):
    token = str(os.getpid())
    delay = 1

    def occupied(state):
        if state:
            _show(url)
            return 0
        print("18428 端口已被其他服务占用，未打开网页。", file=sys.stderr)
        return 1

    def running():
        try:
            return MARKER.read_bytes() == token.encode("ascii")
        except FileNotFoundError:
            return False

    state = _probe()
    if state is not None:
        return occupied(state)
    MARKER.parent.mkdir(parents=True, exist_ok=True)
    MARKER.unlink(missing_ok=True)
    with MARKER.open("x", encoding="ascii") as marker:
        marker.write(token)
    try:
        if ha_enabled():
            return _serve_ha(url, running, occupied)
        while running():
            with _ssh() as alive:
                ready = False
                while running() and alive():
                    if not ready and _probe() and running() and alive():
                        ready, delay = True, 1
                        _show(url)
                        url = None  # Never reopen the browser on reconnect.
                    time.sleep(0.5)
            if running():
                print(f"SSH 连接中断，{delay} 秒后重试。", file=sys.stderr, flush=True)
                for _ in range(delay * 2):
                    if not running():
                        return 0
                    time.sleep(0.5)
                delay = min(30, delay * 2)
                state = _probe()
                if state is not None:
                    return occupied(state)
        return 0
    finally:
        if running():
            MARKER.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Everything 远端个人库本机隧道")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--open", action="store_true")
    action.add_argument("--open-qq", action="store_true")
    action.add_argument("--stop", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.stop:
            MARKER.unlink(missing_ok=True)
            return 0
        if sys.platform != "win32":
            parser.error("此启动器仅支持 Windows。")
        url = URL + "#qq" if args.open_qq else URL if args.open else None
        with _manager() as owner:
            return _serve(url) if owner else _follow(url)
    except KeyboardInterrupt:
        return 0
    except OSError:
        print("无法启动隧道，请检查 Windows OpenSSH 和本机目录权限。", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
