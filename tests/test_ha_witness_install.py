"""Exercise the installer against an in-memory Debian host, without keys or OS changes."""

from __future__ import annotations

import io
import re
import stat
import sys
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from subprocess import CalledProcessError
from types import SimpleNamespace

import pytest

from deploy import ha_lease, ha_vote
from deploy import ha_witness_install as installer

# Shape only. The simulated ssh-keygen below controls format acceptance.
PUBLIC = "ssh-ed25519 " + "A" * 68
USER = "everything-witness"
UID = 872
HOME = "/var/lib/everything-witness-login"
KEYS = HOME + "/.ssh/authorized_keys"
TMPFILES = "/etc/tmpfiles.d/everything-witness.conf"
RUNTIME = "/run/everything-witness"
ENDPOINT = "/opt/everything-ha/ha_vote.py"


@pytest.fixture
def machine(monkeypatch):
    """No path in install(), including its absolute unit paths, touches a real filesystem."""
    m = SimpleNamespace(
        uid=0,
        user=None,
        groups=[UID],
        nodes={},
        calls=[],
        created=[],
        synced=[],
        mask=None,
        reject_key=False,
    )

    def node(name, mode=stat.S_IFREG | 0o644, uid=0, links=1, text=""):
        m.nodes[str(name)] = SimpleNamespace(st_mode=mode, st_uid=uid, st_nlink=links, text=text)

    class VirtualPath(PurePosixPath):
        def lstat(self):
            if str(self) not in m.nodes:
                raise FileNotFoundError(str(self))
            return m.nodes[str(self)]

        def read_text(self, encoding):
            assert encoding == "ascii"
            return self.lstat().text

        def mkdir(self, mode, exist_ok):
            assert mode == 0o755 and exist_ok
            if str(self) not in m.nodes:
                node(self, stat.S_IFDIR | mode)

    def open_file(path, flags, mode):
        assert flags == 1 | 2 | 4 | 8 and mode == 0o644
        name = str(path)
        assert name in (TMPFILES, KEYS)
        if name in m.nodes:
            raise FileExistsError(name)
        node(name)
        m.created.append(name)
        return name

    @contextmanager
    def fdopen(name, mode, encoding):
        assert mode == "w" and encoding == "ascii"
        with io.StringIO() as output:
            yield output
            m.nodes[name].text = output.getvalue()

    def account():
        return SimpleNamespace(pw_dir=HOME, pw_shell="/bin/sh", pw_uid=UID, pw_gid=UID)

    def getpwnam(name):
        assert name == USER
        if m.user is None:
            raise KeyError(name)
        return m.user

    def run(args, **options):
        m.calls.append(args[0])
        if args[0] == "/usr/bin/ssh-keygen":
            assert args[1:] == ["-lf", "-"]
            assert set(options) == {"input", "capture_output", "check"}
            assert options["capture_output"] and options["check"]
            assert options["input"].startswith(b"ssh-ed25519 ")
            if m.reject_key:
                raise CalledProcessError(1, args)
        elif args[0] == "/usr/sbin/useradd":
            assert options == {"check": True} and m.user is None
            assert args[1:] == [
                "--system",
                "--user-group",
                "--no-create-home",
                "--home-dir",
                HOME,
                "--shell",
                "/bin/sh",
                USER,
            ]
            m.user = account()
        else:
            assert args == ["/usr/bin/systemd-tmpfiles", "--create", TMPFILES]
            assert options == {"check": True}
            if RUNTIME not in m.nodes:
                node(RUNTIME, stat.S_IFDIR | 0o755, uid=UID)

    m.account = account
    m.node = node
    node("/opt/everything-ha", stat.S_IFDIR | 0o755)
    node(ENDPOINT)
    for role in ("primary", "standby"):
        node(f"/etc/systemd/system/everything-ha-{role}.service")

    monkeypatch.setitem(sys.modules, "pwd", SimpleNamespace(getpwnam=getpwnam))
    monkeypatch.setattr(installer, "Path", VirtualPath)
    for name, path in (
        ("HOME", HOME),
        ("RUNTIME", RUNTIME),
        ("TMPFILES", TMPFILES),
        ("ENDPOINT", ENDPOINT),
    ):
        monkeypatch.setattr(installer, name, VirtualPath(path))
    monkeypatch.setattr(installer, "subprocess", SimpleNamespace(run=run))
    monkeypatch.setattr(
        installer,
        "os",
        SimpleNamespace(
            geteuid=lambda: m.uid,
            umask=lambda mask: setattr(m, "mask", mask),
            getgrouplist=lambda name, gid: m.groups,
            path=SimpleNamespace(lexists=lambda path: str(path) in m.nodes),
            O_CREAT=1,
            O_EXCL=2,
            O_WRONLY=4,
            O_NOFOLLOW=8,
            open=open_file,
            fdopen=fdopen,
            fsync=m.synced.append,
        ),
    )
    return m


@pytest.mark.parametrize("role", ["primary", "standby"])
def test_provision_one_forced_command_and_repeat_without_overwriting(machine, role):
    installer.install(role, PUBLIC)
    installer.install(role, PUBLIC)
    assert machine.mask == 0o022
    assert machine.calls.count("/usr/sbin/useradd") == 1
    assert machine.calls.count("/usr/bin/ssh-keygen") == 2
    assert machine.created == machine.synced == [TMPFILES, KEYS]
    assert machine.nodes[TMPFILES].text == f"d {RUNTIME} 0755 {USER} {USER} -\n"
    assert machine.nodes[KEYS].text == (
        f'restrict,command="/usr/bin/python3 -IB {ENDPOINT} {role}" {PUBLIC}\n'
    )
    for name in (HOME, HOME + "/.ssh", KEYS, TMPFILES):
        info = machine.nodes[name]
        assert info.st_uid == 0 and not info.st_mode & 0o022
    assert machine.nodes[RUNTIME].st_uid == UID


@pytest.mark.parametrize(
    "role,key",
    [
        ("other", PUBLIC),
        ("primary extra", PUBLIC),
        ("standby\n", PUBLIC),
        ("primary", "ssh-rsa " + "A" * 68),
        ("standby", PUBLIC[:-1]),
        ("primary", PUBLIC + " comment"),
        ("primary", PUBLIC + "\n" + PUBLIC),
        ("standby", 'command="other" ' + PUBLIC),
        ("primary", PUBLIC[:-1] + '"'),
    ],
)
def test_unsupported_command_or_key_is_rejected_before_provisioning(machine, role, key):
    with pytest.raises(ValueError, match="unsafe_witness_setup"):
        installer.install(role, key)
    assert not machine.calls and not machine.created


def test_key_shape_alone_cannot_bypass_key_validation(machine):
    machine.reject_key = True
    with pytest.raises(CalledProcessError):
        installer.install("primary", PUBLIC)
    assert machine.calls == ["/usr/bin/ssh-keygen"] and machine.user is None


@pytest.mark.parametrize(
    "problem", ["nonroot", "wrong_home", "wrong_shell", "root_uid", "extra_group", "missing_unit"]
)
def test_wrong_caller_existing_account_or_node_role_is_refused(machine, problem):
    machine.user = machine.account()
    if problem == "nonroot":
        machine.uid = UID
    elif problem == "wrong_home":
        machine.user.pw_dir = "/other"
    elif problem == "wrong_shell":
        machine.user.pw_shell = "/other"
    elif problem == "root_uid":
        machine.user.pw_uid = 0
    elif problem == "extra_group":
        machine.groups.append(0)
    else:
        del machine.nodes["/etc/systemd/system/everything-ha-primary.service"]
    with pytest.raises((ValueError, FileNotFoundError)):
        installer.install("primary", PUBLIC)
    assert not machine.created and "/usr/sbin/useradd" not in machine.calls


@pytest.mark.parametrize("name", [HOME, RUNTIME])
def test_existing_paths_are_not_adopted_for_a_new_account(machine, name):
    machine.node(name, stat.S_IFDIR | 0o755)
    with pytest.raises(ValueError):
        installer.install("standby", PUBLIC)
    assert machine.user is None and not machine.created


@pytest.mark.parametrize(
    "name,mode,uid,links",
    [
        (ENDPOINT, stat.S_IFREG | 0o664, 0, 1),
        (ENDPOINT, stat.S_IFREG | 0o644, UID, 1),
        (ENDPOINT, stat.S_IFREG | 0o644, 0, 2),
        ("/opt/everything-ha", stat.S_IFLNK | 0o755, 0, 1),
        (HOME + "/.ssh", stat.S_IFDIR | 0o777, 0, 1),
        (HOME, stat.S_IFDIR | 0o755, UID, 1),
        (RUNTIME, stat.S_IFDIR | 0o755, 0, 1),
        (RUNTIME, stat.S_IFDIR | 0o775, UID, 1),
        (RUNTIME, stat.S_IFLNK | 0o755, UID, 1),
        (KEYS, stat.S_IFLNK | 0o644, 0, 1),
        (KEYS, stat.S_IFREG | 0o644, 0, 2),
        (TMPFILES, stat.S_IFREG | 0o666, 0, 1),
    ],
)
def test_unsafe_paths_never_receive_a_new_authorization(machine, name, mode, uid, links):
    machine.user = machine.account()
    # A matching file body must not make an unsafe owner, link or mode acceptable.
    original = {
        KEYS: installer.command("standby", PUBLIC),
        TMPFILES: f"d {RUNTIME} 0755 {USER} {USER} -\n",
    }.get(name, "unchanged")
    machine.node(name, mode, uid=uid, links=links, text=original)
    with pytest.raises(ValueError):
        installer.install("standby", PUBLIC)
    assert machine.nodes[name].text == original and KEYS not in machine.created


@pytest.mark.parametrize("conflict", ["role", "key", "tmpfiles"])
def test_reinstall_never_silently_changes_a_trust_binding(machine, conflict):
    installer.install("primary", PUBLIC)
    if conflict == "tmpfiles":
        machine.nodes[TMPFILES].text = "different"
    before = {path: machine.nodes[path].text for path in (KEYS, TMPFILES)}
    with pytest.raises(ValueError):
        installer.install(
            "standby" if conflict == "role" else "primary",
            PUBLIC[:-1] + "B" if conflict == "key" else PUBLIC,
        )
    assert before == {path: machine.nodes[path].text for path in before}


def test_manual_covers_real_status_modes_recovery_controls_and_local_links():
    folder = Path(__file__).resolve().parents[1] / "deploy"
    manual = (folder / "HA.md").read_text(encoding="utf-8")
    # Read the duration without importing the platform-specific companion.
    source = (folder / "ha_companion.py").read_text(encoding="utf-8")
    grace = int(re.search(r"^FRESH = (\d+)$", source, re.MULTILINE)[1])
    for link in re.findall(r"\]\((\.\.?/[^)]+)\)", manual):
        assert (folder / link).is_file(), link
    for mode in ("dual", "online", "assisting", "transition", "unknown", "promoted"):
        assert f"| `{mode}` |" in manual
    for text in (
        "HAStatus.cmd",
        "Witness.cmd stop",
        "Witness.cmd start",
        "Everything Memory Witness.lnk",
        "shell:startup",
        r'pythonw.exe" -IB "C:\Dev\everything-memory\deploy\ha_companion.py" run',
        "ha_companion.py status",
        "ha_witness_install.py primary",
        "ha_witness_install.py standby",
        "standby.stage=assisted",
        USER,
        f"{grace} 秒",
        f"{grace + ha_lease.WINDOW} 秒",
        f"{ha_lease.WINDOW} 秒",
        f"{ha_vote.AUX_TTL} 秒",
        f"{ha_vote.FRESH} 秒",
    ):
        assert text in manual
