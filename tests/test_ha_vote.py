"""Exercise the two Linux roles and the optional Windows witness without SSH or sleeps."""

from __future__ import annotations

import io
import json
import os
import sqlite3
import sys
from contextlib import closing, contextmanager, nullcontext
from types import SimpleNamespace

import pytest

from deploy import ha_companion as companion
from deploy import ha_host as host
from deploy import ha_lease as lease
from deploy import ha_vote as endpoint
from deploy import ha_wire as wire
from everything.memory import Memory

NONCE = "1" * 32
OLD = "2" * 32
NEW = "3" * 32
READY = {"snapshot_ok": True, "app_ready": True}


class Cluster:
    """Only elapsed time is shared. Every machine has its own boot clock and files."""

    def __init__(self, folder, patch):
        self.patch = patch
        self.seconds = 0
        self.boot = {"primary": "boot-p", "standby": "boot-s"}
        self.folder = folder
        for name in self.boot:
            (folder / name).mkdir()
        patch.setattr(host, "now", lambda: 115 + self.seconds)
        patch.setattr(wire, "now", lambda: 13520 + self.seconds)
        patch.setattr(lease, "_now", lambda: int(wire.now() * lease.NS))
        patch.setattr(lease, "_boot_id", lambda: self.boot["standby"])
        patch.setattr(host, "PERMIT", folder / "permit.json")
        patch.setattr(endpoint, "PERMIT", host.PERMIT)
        patch.setattr(endpoint, "VIEW", folder / "term")
        patch.setattr(endpoint, "now", wire.now)
        patch.setattr(endpoint, "boot", lease._boot_id)
        patch.setattr(endpoint, "FOLDER", folder / "standby")
        if os.name == "nt":
            # Exercise real I/O and atomic replacements; only POSIX primitives are absent.
            shim = SimpleNamespace(
                **(
                    vars(os)
                    | {
                        "fchmod": lambda *_: None,
                        "O_NONBLOCK": 0,
                        "O_NOFOLLOW": 0,
                    }
                )
            )
            patch.setattr(endpoint, "sys", SimpleNamespace(platform="linux"))
            patch.setattr(endpoint, "os", shim)
            patch.setattr(wire, "os", shim)
            patch.setattr(wire, "exclusive", lambda _: nullcontext())
            patch.setattr(lease, "_exclusive", lambda _: nullcontext())
            patch.setattr(lease, "_sync_directory", lambda _: None)
        self.owner = host.Authority()
        self.receiver = wire.Receiver(folder / "replica")
        self.receiver.lease.standby()
        Memory(self.receiver.db)
        with closing(sqlite3.connect(self.receiver.db)) as db:
            db.execute("PRAGMA journal_mode=DELETE")
        self.pc = companion.Vote(self.pc_time)
        assert self.tick()["snapshot_ok"]

    def pc_time(self):
        return 88000 + self.seconds

    @contextmanager
    def server(self, role):
        with self.patch.context() as p:
            p.setattr(endpoint, "FOLDER", self.folder / role)
            p.setattr(endpoint, "boot", lambda: self.boot[role])
            p.setattr(endpoint, "now", host.now if role == "primary" else wire.now)
            yield

    def beat(self, role):
        with self.server(role):
            start = endpoint.now()
            view = endpoint.view(role)
            challenge = dict(view, role=role, nonce=NONCE)
            answer = self.pc.answer(role, challenge)
            session, retired = endpoint.validate(role, answer, NONCE, view["assist"], start)
            endpoint.publish(role, start, session, retired, ready=view["ready"])
            self.pc.acknowledge(role, session, view["ready"])
            return answer

    def pulse(self):
        with self.server("primary"):
            return endpoint.pulse("primary")

    def tick(self, ready=True):
        result = self.receiver.tick(ready)
        wire.write(
            endpoint.VIEW,
            {
                "assist": result["assist"],
                "ready": ready and result["snapshot_ok"] and result["mode"] == "standby",
                "at": wire.now(),
            },
        )
        if result["mode"] == "promoted":
            assert not host.local_allowed(), "two simultaneous write permits"
        return result

    def send(self, cmd):
        return self.receiver.request("lease", cmd, b"")

    def direct(self, healthy=True):
        for _ in range(2):
            start = host.now()
            cmd = self.owner.prepare(healthy, self.pulse())
            reply = self.send(cmd)
            result = self.owner.accept(start, cmd, reply)
            if result == "retry":
                continue
            if result == "granted":
                wire.write(host.PERMIT, self.owner.permit(healthy))
            else:
                host.PERMIT.unlink(missing_ok=True)
            return result
        pytest.fail("a matching revision must finish the direct negotiation")

    def pair(self):
        assert self.direct(False) == "granted"
        assert self.direct() == "granted"
        for role in ("primary", "standby"):
            self.beat(role)
        assert self.direct() == "granted"
        term = self.pc.session
        assert self.owner.assist == self.tick()["assist"] == term
        assert self.pc.status() == {"primary": True, "standby": True}
        return term


@pytest.fixture
def lab(tmp_path, monkeypatch):
    return Cluster(tmp_path, monkeypatch)


def test_legacy_lease_rollout_never_allows_unconditional_renewal_while_assisted(lab):
    local = lab.receiver.lease
    assert local.renew()["granted"]
    legacy = json.loads(local.path.read_bytes())
    legacy.pop("assist")
    legacy.pop("revision")
    legacy["version"] = 1
    local.path.write_text(json.dumps(legacy), encoding="ascii")
    lab.seconds = 2
    assert local.status()["remaining"] == lease.TTL - 2
    assert lab.send({"op": "renew", "healthy": True})["granted"]
    assert json.loads(local.path.read_bytes())["version"] == 2
    term = lab.pair()
    for attempt in (local.renew, local.disable):
        with pytest.raises(lease.LeaseError):
            attempt()
    assert local.status()["assist"] == term


@pytest.mark.parametrize("bad", [{"version": 1}, {"revision": ""}, {"assist": False}, {"assist": "!"}])
def test_damaged_term_never_reinitializes_as_two_host_mode(lab, bad):
    path = lab.receiver.lease.path
    doc = json.loads(path.read_bytes()) | bad
    path.write_text(json.dumps(doc), encoding="ascii")
    with pytest.raises(lease.LeaseError):
        lab.tick()
    assert json.loads(path.read_bytes()) == doc


def test_bootstrap_and_mismatched_sessions_require_both_hosts(lab):
    lab.beat("primary")
    assert lab.pulse() is None  # No usable primary permit yet.
    lab.beat("standby")
    assert lab.direct() == "granted"
    assert not lab.owner.assist
    lab.pc = companion.Vote(lab.pc_time)
    lab.beat("primary")
    assert lab.direct() == "granted"
    assert not lab.owner.assist and not lab.tick()["assist"]
    lab.beat("standby")
    for _ in range(2):
        assert lab.direct() == "granted"
    assert lab.owner.assist == lab.tick()["assist"] == lab.pc.session


@pytest.mark.parametrize("reachable", [(), ("primary",), ("standby",)])
def test_offline_pc_or_one_broken_pc_link_returns_to_two_hosts(lab, reachable):
    lab.pair()
    for t in range(5, 31, 5):
        lab.seconds = t
        for role in reachable:
            lab.beat(role)
        assert lab.direct() == "granted"
        assert host.local_allowed()
        assert lab.tick()["stage"] == "leased"
    assert not lab.owner.assist and not lab.receiver.lease.status()["assist"]
    assert lab.owner.via == "standby"
    lab.seconds += lease.WINDOW - 1
    assert lab.tick()["wait"] == 1
    lab.seconds += 1
    assert lab.tick()["promote"]
    assert lab.direct() == "denied"


@pytest.mark.parametrize("reachable", [False, True])
def test_isolated_standby_cannot_promote_while_live_primary_has_pc(lab, reachable):
    term = lab.pair()
    for elapsed in range(5, 2 * lease.WINDOW + 10, 5):
        lab.seconds = elapsed
        lab.beat("primary")
        if reachable:
            lab.beat("standby")
        cmd = lab.owner.prepare(True, lab.pulse())
        assert cmd["assist"] == term  # No direct packets reach the standby.
        if lab.owner.extend(True, lab.pulse()):
            wire.write(host.PERMIT, lab.owner.permit(True))
        assert host.local_allowed()
        if elapsed == lease.WINDOW:
            state = lab.tick()
            assert state["stage"] == "assisted" and not state["can_promote"]
            lab.boot["standby"] = "new-boot"
            lab.receiver = wire.Receiver(lab.receiver.folder)
            assert lab.receiver.lease.restart()["assist"] == term
        assert lab.tick()["mode"] == "standby"
    assert lab.owner.via == "pc" and lab.owner.until == host.now() + endpoint.AUX_TTL
    assert lab.direct() == "granted"
    assert lab.owner.via == "standby" and lab.owner.until == host.now() + lease.TTL


def test_primary_failure_requires_retirement_and_a_new_full_fence_window(lab):
    old = lab.pair()
    host.PERMIT.unlink()  # The primary is gone.
    lab.seconds = companion.FRESH - 1
    # Keep the standby's local view fresh even if PC grace exceeds pulse TTL.
    assert lab.tick()["assist"] == old
    assert not lab.beat("standby")["retired"]
    assert lab.tick()["assist"] == old
    lab.seconds += 1
    assert lab.beat("standby")["retired"] == old
    assert lab.pc.session != old
    lab.pc.acknowledge("primary", old, True)
    assert not lab.pc.status()["primary"]
    state = lab.tick()
    assert not state["assist"] and state["wait"] == lease.WINDOW
    lab.seconds += 1
    assert lab.tick()["wait"] == lease.WINDOW - 1  # Same pulse cannot move the window again.
    lab.seconds += lease.WINDOW - 2
    assert not lab.tick()["promote"]
    lab.seconds += 1
    assert lab.tick()["promote"]
    assert lab.direct() == "denied"
    assert lab.tick()["mode"] == "promoted"


def test_simultaneous_pc_and_primary_loss_waits_for_definitive_retirement(lab):
    old = lab.pair()
    lab.seconds += 10 * lease.WINDOW
    assert lab.tick()["stage"] == "assisted"
    assert not lab.receiver.lease.tick(**READY, retired=NEW)["can_promote"]
    lab.pc = companion.Vote(lab.pc_time)
    assert lab.beat("standby")["retired"] == old
    assert lab.tick()["wait"] == lease.WINDOW
    lab.seconds += lease.WINDOW
    lab.receiver.db.write_bytes(b"invalid")
    state = lab.tick()
    assert not state["promote"] and state["reason"] == "snapshot_unavailable"


def test_admitted_vote_survives_a_brief_health_or_io_glitch_but_cannot_revive_a_fence(lab):
    term = lab.pair()
    for elapsed in (5, 10, 15):
        lab.seconds = elapsed
        lab.beat("primary")
    assert lab.owner.prepare(False, None)["assist"] == term
    assert not lab.owner.extend(False, lab.pulse())
    assert not lab.owner.extend(True, None)
    assert lab.owner.extend(True, lab.pulse())
    assert not host.Authority().extend(True, lab.pulse())  # A new daemon has no delegated permit.
    lab.seconds += endpoint.AUX_TTL
    fresh = dict(lab.pulse() or {}, session=term, start=host.now())
    assert not lab.owner.extend(True, fresh)
    lab.owner.clear()
    assert not lab.owner.extend(True, fresh)


def test_lost_reply_and_late_request_cannot_disarm_a_newer_grant(lab):
    assert lab.direct() == "granted"
    stale = lab.owner.prepare(True, None)
    term = lab.pair()
    assert lab.send(stale)["retry"]
    assert lab.tick()["assist"] == term
    for elapsed in (5, 10, 15):
        lab.seconds = elapsed
        lab.beat("primary")  # The PC cannot see the standby.
    lost = lab.send(lab.owner.prepare(True, lab.pulse()))
    assert not lost["visible"] and lost["assist"] == term
    assert lab.owner.extend(True, lab.pulse())
    assert lab.direct() == "granted"
    revoke = lab.owner.prepare(True, lab.pulse())
    assert not revoke["assist"] and not lab.owner.assist
    assert not lab.send(revoke)["assist"]  # This reply is lost too.
    assert not lab.owner.extend(True, dict(lab.pulse(), start=host.now()))
    assert lab.send(revoke)["retry"]
    assert not lab.tick()["assist"]


def test_restarted_pc_retires_one_term_only_and_needs_both_nodes_to_reenroll(lab):
    old = lab.pair()
    old_request = lab.owner.prepare(True, lab.pulse())
    lab.pc = companion.Vote(lab.pc_time)
    lab.beat("primary")
    assert not lab.owner.extend(True, lab.pulse())
    new_request = lab.owner.prepare(True, lab.pulse())
    assert new_request["assist"] == lab.pc.session and not lab.owner.assist
    assert lab.beat("standby")["retired"] == old
    assert not lab.tick()["assist"]
    assert lab.send(old_request)["retry"] and lab.send(new_request)["retry"]
    assert lab.direct() == "granted"
    # The last pulse still retires "old". It must not retire this new admission.
    assert endpoint.pulse("standby")["retired"] == old
    assert lab.tick()["assist"] == lab.owner.assist == lab.pc.session
    assert lab.owner.assist != old


def test_disavowal_reserves_a_window_even_if_the_new_grant_is_denied(lab):
    lab.pair()
    local = lab.receiver.lease
    local.tick(**READY, sync_ok=False)
    lab.seconds = lease.SYNC_TIMEOUT
    revision = local.status()["revision"]
    reply = local.negotiate(True, revision, "", "")
    assert not reply["granted"] and not reply["assist"]
    assert reply["wait"] == lease.WINDOW
    assert not local.tick(**READY, sync_ok=False)["promote"]


def test_late_direct_reply_cannot_refresh_the_primary(lab):
    lab.pair()
    start = host.now()
    cmd = lab.owner.prepare(True, lab.pulse())
    reply = lab.send(cmd)
    lab.seconds += 8
    assert lab.owner.accept(start, cmd, reply) == "denied"
    assert not lab.owner.assist and lab.owner.until == 0


def test_endpoint_uses_challenge_start_not_receipt_or_the_pc_clock(lab):
    lab.pair()
    lab.seconds = 20
    with lab.server("primary"):
        start = host.now()
        reply = {"session": lab.pc.session, "retired": "", "nonce": NONCE}
        lab.seconds += 4
        args = endpoint.validate("primary", reply, NONCE, "", start)
        endpoint.publish("primary", start, *args)
        assert lab.owner.extend(True, endpoint.pulse("primary"))
        assert lab.owner.until == start + endpoint.AUX_TTL
        assert not endpoint.pulse("standby")
        lab.seconds += 1
        with pytest.raises(ValueError):
            endpoint.validate("primary", reply, NONCE, "", start)
        lab.seconds = 20 + endpoint.FRESH
        assert not endpoint.pulse("primary")
        endpoint.publish("primary", host.now(), lab.pc.session, "")
        lab.boot["primary"] = "rebuilt"
        assert not endpoint.pulse("primary")


def test_expired_readiness_and_unready_heartbeat_cannot_create_authority(lab):
    assert lab.direct() == "granted"
    lab.seconds = endpoint.FRESH
    assert endpoint.view("standby") == {"ready": False, "assist": ""}
    lab.beat("primary")
    lab.beat("standby")
    assert not endpoint.pulse("standby")
    assert lab.direct() == "granted" and not lab.owner.assist
    endpoint.publish("standby", wire.now(), lab.pc.session, OLD, ready=False)
    assert endpoint.pulse("standby")["retired"] == OLD
    assert not lab.send(lab.owner.prepare(True, lab.pulse()))["visible"]


@pytest.mark.parametrize(
    "role,change",
    [
        ("primary", {"retired": OLD}),
        ("standby", {"retired": NEW}),
        ("standby", {"retired": OLD, "session": OLD}),
        ("standby", {"session": "invalid"}),
        ("standby", {"nonce": OLD}),
        ("standby", {"extra": True}),
    ],
)
def test_replayed_or_malformed_heartbeat_is_rejected(monkeypatch, role, change):
    monkeypatch.setattr(endpoint, "now", lambda: 10)
    reply = {"session": NEW, "nonce": NONCE, "retired": ""} | change
    with pytest.raises(ValueError):
        endpoint.validate(role, reply, NONCE, OLD, 9)


def test_companion_waits_for_ack_and_retires_only_the_observed_previous_term():
    vote = companion.Vote(lambda: 0)
    challenge = {"role": "standby", "nonce": NONCE, "assist": OLD, "ready": True}
    for ack in (False, True):
        raw = json.dumps(challenge) + "\n" + json.dumps({"ok": ack}) + "\n"
        pipe = SimpleNamespace(stdin=io.BytesIO(), stdout=io.BytesIO(raw.encode()))
        if ack:
            companion.exchange(pipe, "standby", vote)
        else:
            with pytest.raises(ValueError):
                companion.exchange(pipe, "standby", vote)
        assert vote.status()["standby"] == ack
        poll, answer = pipe.stdin.getvalue().splitlines()
        assert poll == b"poll"
        assert json.loads(answer) == {"nonce": NONCE, "session": vote.session, "retired": OLD}
    with pytest.raises(ValueError):
        vote.answer("primary", challenge)
    with pytest.raises(ValueError):
        vote.answer("primary", dict(challenge, role="primary"))


def test_primary_loop_partitions_fences_then_refuses_failback(lab, monkeypatch):
    """Run the real primary loop. The two SSH links fail at different instants."""
    events = []
    running = False
    closed = False
    next_beat = 3

    class Finished(Exception):
        """Exit the intentional wait loop after the old primary learns of takeover."""

    def advance(seconds):
        nonlocal next_beat
        if closed:
            assert not running
            raise Finished
        end = lab.seconds + seconds
        assert end < 300, "the old primary did not acknowledge promotion"
        while next_beat <= end:
            lab.seconds = next_beat
            next_beat += 3
            if lab.seconds < 120:
                lab.beat("primary")
            lab.beat("standby")
            state = lab.tick()
            if state["promote"]:
                assert not running
                events.append(("promote", lab.seconds))
            if 70 <= lab.seconds < 120:
                assert running and host.local_allowed()
                assert json.loads(host.PERMIT.read_bytes())["via"] == "pc"
                assert state["assist"] == lab.pc.session
        lab.seconds = end

    def request(cmd):
        if 22 <= lab.seconds < 230:
            advance(6)  # PC and standby continue making progress while SSH blocks.
            raise TimeoutError
        advance(0.1)
        return lab.send(cmd)

    def close():
        nonlocal closed
        closed = True
        events.append(("closed", lab.seconds))

    def service(op, *units):
        nonlocal running
        assert set(host.SERVICES).issubset(units)
        if op == "start":
            assert host.local_allowed() and lab.receiver.lease.status()["mode"] == "standby"
            if not running:
                events.append(("start", lab.seconds))
            running = True
        else:
            assert op == "stop" and not host.PERMIT.exists() and running
            running = False
            events.append(("stop", lab.seconds))

    def kill(args, **_):
        assert not running and "--signal=SIGKILL" in args
        events.append(("kill", lab.seconds))

    transport = SimpleNamespace(call=request, close=close)
    monkeypatch.setattr(host.ha_sender, "Transport", lambda _: transport)
    monkeypatch.setattr(
        host, "ha_vote", SimpleNamespace(**(vars(endpoint) | {"pulse": lambda role: lab.pulse()}))
    )
    monkeypatch.setattr(host, "time", SimpleNamespace(sleep=advance))
    monkeypatch.setattr(host, "available", lambda: running)
    monkeypatch.setattr(host, "watchdog", lambda: None)
    monkeypatch.setattr(host, "service", service)
    monkeypatch.setattr(host, "call", kill)
    with pytest.raises(Finished):
        host.primary()
    assert [op for op, _ in events] == ["start", "stop", "kill", "promote", "closed"]
    assert 120 <= events[1][1] < 120 + endpoint.AUX_TTL
    assert 117 + companion.FRESH + lease.WINDOW <= events[3][1] < 230
    assert lab.receiver.lease.status()["mode"] == "promoted"
    assert not host.local_allowed()


def test_vote_endpoint_restricted_command_and_bounded_handshake(lab, monkeypatch, capsys):
    monkeypatch.setitem(
        sys.modules, "pwd", SimpleNamespace(getpwnam=lambda _: SimpleNamespace(pw_uid=90))
    )
    monkeypatch.setattr(endpoint, "signal", SimpleNamespace(alarm=lambda _: None))
    monkeypatch.setattr(endpoint, "secrets", SimpleNamespace(token_hex=lambda _: NONCE))

    def invoke(stream, *, command="vote", uid=90):
        monkeypatch.setattr(
            endpoint,
            "sys",
            SimpleNamespace(
                argv=["ha_vote.py", "standby"],
                stdin=SimpleNamespace(buffer=io.BytesIO(stream)),
                platform="linux",
            ),
        )
        monkeypatch.setattr(
            endpoint,
            "os",
            SimpleNamespace(
                **(
                    vars(endpoint.os)
                    | {"geteuid": lambda: uid, "getenv": lambda _: command, "umask": lambda _: None}
                )
            ),
        )
        endpoint.main()

    response = json.dumps({"session": NEW, "retired": "", "nonce": NONCE}).encode()
    valid = b"poll\n" + response + b"\n"
    for args in ({"uid": 0}, {"command": "other"}):
        with pytest.raises(ValueError):
            invoke(valid, **args)
    for stream in (b"other\n", b"poll\n" + response, b"poll\n" + b" " * 512 + response + b"\n"):
        with pytest.raises(ValueError):
            invoke(stream)
    assert not endpoint.pulse("standby")
    capsys.readouterr()
    invoke(valid)
    challenge, ack = map(json.loads, capsys.readouterr().out.splitlines())
    assert challenge == {"nonce": NONCE, "role": "standby", "ready": True, "assist": ""}
    assert ack == {"ok": True}
    assert endpoint.pulse("standby")["session"] == NEW


def test_user_pause_persists_across_signin_until_explicit_resume(monkeypatch, tmp_path):
    # No real mutex, key, Windows startup entry, process or thread is touched.
    key = tmp_path / "placeholder"
    key.touch()
    spawned = []
    monkeypatch.setattr(companion, "path", lambda: tmp_path)
    monkeypatch.setattr(companion, "KEY", key)
    monkeypatch.setattr(companion, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(companion, "singleton", lambda: nullcontext(True))
    monkeypatch.setattr(companion, "run", lambda: pytest.fail("unexpected heartbeat worker"))
    monkeypatch.setattr(
        companion,
        "subprocess",
        SimpleNamespace(DEVNULL=None, Popen=lambda argv, **kw: spawned.append((argv, kw))),
    )

    def action(name):
        monkeypatch.setattr(sys, "argv", ["ha_companion.py", name])
        return companion.main()

    assert action("stop") == 0 and (tmp_path / "paused").exists()
    assert action("run") == 0 and not spawned
    assert action("start") == 0 and not (tmp_path / "paused").exists()
    [(argv, options)] = spawned
    assert argv[-1] == "run" and "-IB" in argv
    assert options["creationflags"] == 0x08000000
    assert not options.get("shell")


def test_companion_uses_a_dedicated_noninteractive_identity(monkeypatch, tmp_path):
    monkeypatch.setenv("SystemRoot", str(tmp_path))
    monkeypatch.setattr(companion, "KEY", tmp_path / "placeholder")
    monkeypatch.setattr(companion, "NODES", {"primary": "primary.invalid"})
    argv = companion.ssh("primary")
    assert argv[argv.index("-i") + 1] == str(companion.KEY)
    assert argv[-2:] == ["everything-witness@primary.invalid", "vote"]
    assert {
        "BatchMode=yes",
        "IdentityAgent=none",
        "StrictHostKeyChecking=yes",
        "ClearAllForwardings=yes",
        "IdentitiesOnly=yes",
        "-T",
    } <= set(argv)
