"""Windows companion for optional HA voting. No access to the memory store."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

NODES = {"primary": "192.0.2.71", "standby": "198.51.100.72"}
KEY = Path.home() / ".ssh/id_ed25519_everything_witness"
TOKEN = re.compile(r"[a-f0-9]{32}")
# A single stuck exchange (3s cadence, 8s timeout, backoff and SSH reconnect)
# should not strand the only surviving writer while its standby is offline.
FRESH = 18
NAME = r"Global\EverythingMemory.Witness.1"
ROOT = Path(__file__).resolve().parents[1]


def path():
    return Path(os.environ["LOCALAPPDATA"]) / "EverythingMemory/witness"


def require(condition):
    if not condition:
        raise ValueError("invalid_vote")


class Vote:
    """One session for both endpoints. Rotated sessions cannot be resurrected."""

    def __init__(self, clock=time.monotonic):
        self.lock = threading.Lock()
        self.clock = clock
        self.session = secrets.token_hex(16)
        self.deadline = clock() + FRESH
        self.last = {}
        self.ready = {}

    def _expire(self):
        if self.clock() >= self.deadline:
            self.session = secrets.token_hex(16)
            self.deadline = self.clock() + FRESH
            self.ready.clear()

    def answer(self, role, challenge):
        require(role in NODES and challenge["role"] == role)
        require(type(challenge["ready"]) is bool and TOKEN.fullmatch(challenge["nonce"]))
        term = challenge["assist"]
        require(term == "" or (role == "standby" and TOKEN.fullmatch(term)))
        with self.lock:
            self._expire()
            # The standby may retire only the exact previous session it saw.
            # A delayed response on the primary channel cannot extend that session.
            return {
                "nonce": challenge["nonce"],
                "session": self.session,
                "retired": term if term != self.session else "",
            }

    def acknowledge(self, role, session, ready):
        with self.lock:
            self._expire()
            if session != self.session:
                return
            self.last[role] = self.clock()
            self.ready[role] = ready
            if role == "primary" and ready:
                self.deadline = self.clock() + FRESH

    def status(self):
        with self.lock:
            self._expire()
            return {
                node: bool(self.ready.get(node) and 0 <= self.clock() - self.last[node] < FRESH)
                for node in NODES
            }


def ssh(role):
    executable = Path(os.environ["SystemRoot"]) / "System32/OpenSSH/ssh.exe"
    return [
        str(executable),
        "-F",
        "none",
        "-T",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "IdentityAgent=none",
        "-o",
        "ClearAllForwardings=yes",
        "-o",
        "PreferredAuthentications=publickey",
        "-o",
        "ConnectTimeout=4",
        "-o",
        "ServerAliveInterval=4",
        "-o",
        "ServerAliveCountMax=2",
        "-o",
        "UpdateHostKeys=no",
        "-i",
        str(KEY),
        "everything-witness@" + NODES[role],
        "vote",
    ]


def read(stream):
    data = stream.readline(1025)
    require(len(data) <= 1024 and data.endswith(b"\n"))
    result = json.loads(data)
    require(isinstance(result, dict))
    return result


def exchange(child, role, vote):
    child.stdin.write(b"poll\n")
    child.stdin.flush()
    challenge = read(child.stdout)
    reply = vote.answer(role, challenge)
    child.stdin.write(json.dumps(reply, separators=(",", ":")).encode() + b"\n")
    child.stdin.flush()
    require(read(child.stdout).get("ok") is True)
    vote.acknowledge(role, reply["session"], challenge["ready"])


def channel(role, vote, stop):
    delay = 1
    while not stop.is_set():
        child = None
        try:
            child = subprocess.Popen(
                ssh(role),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=0x08000000,
            )
            while not stop.is_set():
                timer = threading.Timer(8, child.kill)
                timer.daemon = True
                timer.start()
                try:
                    exchange(child, role, vote)
                finally:
                    timer.cancel()
                delay = 1
                if stop.wait(3):
                    break
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            pass
        finally:
            if child:
                for stream in (child.stdin, child.stdout):
                    try:
                        stream.close()
                    except OSError:
                        pass
                try:
                    if child.poll() is None:
                        child.kill()
                    child.wait(timeout=2)
                except (OSError, subprocess.SubprocessError):
                    pass
        if stop.wait(delay):
            return
        delay = min(5, delay * 2)


@contextmanager
def singleton():
    from ctypes.wintypes import BOOL, HANDLE, LPCWSTR, LPVOID

    dll = ctypes.WinDLL("kernel32", use_last_error=True)
    create = dll.CreateMutexW
    create.argtypes, create.restype = (LPVOID, BOOL, LPCWSTR), HANDLE
    dll.CloseHandle.argtypes = [HANDLE]
    ctypes.set_last_error(0)
    handle = create(None, False, NAME)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    fresh = ctypes.get_last_error() != 183
    try:
        yield fresh
    finally:
        dll.CloseHandle(handle)


def run():
    directory = path()
    directory.mkdir(parents=True, exist_ok=True)
    stop = threading.Event()
    with singleton() as fresh:
        if not fresh:
            return 0
        vote = Vote()
        workers = [
            threading.Thread(target=channel, args=(node, vote, stop), daemon=True) for node in NODES
        ]
        for thread in workers:
            thread.start()
        state = directory / "status.json"
        try:
            while (
                not (directory / "paused").exists()
                and KEY.is_file()
                and all(t.is_alive() for t in workers)
            ):
                tmp = directory / "status.tmp"
                try:
                    tmp.write_text(
                        json.dumps(dict(vote.status(), at=int(time.time()))), encoding="ascii"
                    )
                    tmp.replace(state)
                except OSError:
                    pass
                stop.wait(3)
        finally:
            stop.set()
            for worker in workers:
                worker.join()
            try:
                state.unlink(missing_ok=True)
            except OSError:
                pass
    return 0


def main():
    if sys.platform != "win32":
        return 1
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action", choices=["start", "stop", "run", "status"], default="status", nargs="?"
    )
    action = parser.parse_args().action
    directory = path()
    directory.mkdir(parents=True, exist_ok=True)
    paused = directory / "paused"
    if action == "stop":
        paused.touch()
        end = time.monotonic() + 16
        while time.monotonic() < end:
            with singleton() as idle:
                if idle:
                    print("已暂停电脑辅助仲裁。两台服务器正常互通时会退回双机模式。")
                    return 0
            time.sleep(0.2)
        print("暂停请求已提交，请重新检查状态。")
        return 1
    if action == "start":
        require(KEY.is_file())
        paused.unlink(missing_ok=True)
        subprocess.Popen(
            [str(ROOT / ".venv/Scripts/pythonw.exe"), "-IB", str(Path(__file__).resolve()), "run"],
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=0x08000000,
        )
        print("已请求启动电脑辅助仲裁。")
        return 0
    if action == "run":
        if not paused.exists() and KEY.is_file():
            return run()
        return 0
    with singleton() as idle:
        if idle:
            print("电脑辅助仲裁已暂停。" if paused.exists() else "电脑辅助仲裁未运行。")
            return 1
    try:
        info = json.loads((directory / "status.json").read_bytes())
        require(0 <= time.time() - info["at"] <= 15)
        print("主机心跳", "正常" if info["primary"] else "待确认")
        print("备机心跳", "正常" if info["standby"] else "待确认")
        return 0
    except (OSError, ValueError, TypeError, KeyError):
        print("正在等待连接。")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
