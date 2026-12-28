"""Provision a restricted pulse-only identity on an existing Everything HA host."""

from __future__ import annotations

import os
import re
import stat
import subprocess
import sys
from pathlib import Path

USER = "everything-witness"
HOME = Path("/var/lib/everything-witness-login")
RUNTIME = Path("/run/everything-witness")
ENDPOINT = Path("/opt/everything-ha/ha_vote.py")
TMPFILES = Path("/etc/tmpfiles.d/everything-witness.conf")


def require(condition):
    if not condition:
        raise ValueError("unsafe_witness_setup")


def command(role, public_key):
    require(role in ("primary", "standby"))
    require(re.fullmatch(r"ssh-ed25519 [a-zA-Z0-9+/]{68}", public_key))
    return f'restrict,command="/usr/bin/python3 -IB {ENDPOINT} {role}" {public_key}\n'


def check_path(path, folder=False):
    info = path.lstat()
    require(info.st_uid == 0 and not info.st_mode & 0o022)
    require(stat.S_ISDIR(info.st_mode) if folder else stat.S_ISREG(info.st_mode) and info.st_nlink == 1)


def fixed_file(path, content):
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o644)
    except FileExistsError:
        check_path(path)
        require(path.read_text(encoding="ascii") == content)
    else:
        with os.fdopen(fd, "w", encoding="ascii") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(fd)


def install(role, public_key):
    import pwd

    require(os.geteuid() == 0)
    os.umask(0o022)
    key = command(role, public_key)
    subprocess.run(
        ["/usr/bin/ssh-keygen", "-lf", "-"],
        check=True,
        capture_output=True,
        input=public_key.encode("ascii"),
    )
    check_path(ENDPOINT.parent, True)
    check_path(ENDPOINT)
    check_path(Path("/etc/systemd/system") / f"everything-ha-{role}.service")
    try:
        user = pwd.getpwnam(USER)
    except KeyError:
        require(not os.path.lexists(HOME) and not os.path.lexists(RUNTIME))
        subprocess.run(
            [
                "/usr/sbin/useradd",
                "--system",
                "--user-group",
                "--no-create-home",
                "--home-dir",
                str(HOME),
                "--shell",
                "/bin/sh",
                USER,
            ],
            check=True,
        )
        user = pwd.getpwnam(USER)
    require(user.pw_dir == str(HOME) and user.pw_shell == "/bin/sh" and user.pw_uid > 0)
    require(set(os.getgrouplist(USER, user.pw_gid)) == {user.pw_gid})
    for folder in (HOME, HOME / ".ssh"):
        folder.mkdir(mode=0o755, exist_ok=True)
        check_path(folder, True)
    fixed_file(TMPFILES, f"d {RUNTIME} 0755 {USER} {USER} -\n")
    subprocess.run(["/usr/bin/systemd-tmpfiles", "--create", str(TMPFILES)], check=True)
    info = RUNTIME.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == user.pw_uid and not info.st_mode & 0o022)
    fixed_file(HOME / ".ssh/authorized_keys", key)


if __name__ == "__main__":
    install(sys.argv[1], sys.stdin.readline(256).strip())
