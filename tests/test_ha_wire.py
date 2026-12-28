"""Run both sides of the replica protocol on a synthetic database without SSH."""

import io
import json
import os
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from deploy import ha_lease as lease
from deploy import ha_replica as replica
from deploy import ha_sender as sender
from deploy import ha_wire as wire
from everything.memory import Memory


class Clock:
    def __init__(self):
        self.value = 1000.0

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


@pytest.fixture
def pair(tmp_path, monkeypatch):
    clock = Clock()
    boot = tmp_path / "test-boot-id"
    boot.write_text("synthetic", encoding="ascii")
    monkeypatch.setattr(wire, "now", clock)
    monkeypatch.setattr(sender, "now", clock)
    monkeypatch.setattr(lease, "_now", lambda: int(clock() * lease.NS))
    monkeypatch.setattr(lease, "_boot_id", lambda: boot.read_text(encoding="ascii"))
    monkeypatch.setattr(
        wire, "Path", lambda s: boot if s == "/proc/sys/kernel/random/boot_id" else Path(s)
    )
    if os.name != "posix":
        # Keep the real lease transitions and filesystem writes on Windows.
        monkeypatch.setattr(lease, "_exclusive", lambda _: nullcontext())
        monkeypatch.setattr(lease, "_sync_directory", lambda _: None)
        monkeypatch.setattr(wire, "exclusive", lambda _: nullcontext())
        monkeypatch.setattr(wire, "sync_dir", lambda _: None)
        monkeypatch.setattr(wire, "os", SimpleNamespace(**(vars(os) | {"fchmod": lambda *_: None})))
    db = tmp_path / "source.sqlite3"
    memory = Memory(db)
    receiver = wire.Receiver(tmp_path / "standby")
    receiver.lease.standby()
    assert receiver.request("lease", {"op": "renew", "healthy": True}, b"")["granted"]
    with replica.Source(db, tmp_path / "cache") as source:
        yield SimpleNamespace(
            clock=clock,
            boot=boot,
            source=source,
            memory=memory,
            receiver=receiver,
            ack=tmp_path / "ack.json",
        )


class LocalClient:
    def __init__(self, pair):
        self.pair = pair
        self.sent = []

    def call(self, msg, blob=b""):
        assert len(self.sent) < 12, "unexpected retry loop"
        self.sent.append((msg, len(blob)))
        self.pair.clock.advance(0.125)
        return self.pair.receiver.request("replicate", msg, blob)


@pytest.mark.parametrize("legacy", [True, False])
@pytest.mark.parametrize("recovery", ["reconnect", "offline"])
def test_sick_reachable_writer_requires_recent_replication_before_drain(pair, legacy, recovery):
    receiver, clock = pair.receiver, pair.clock
    client = LocalClient(pair)
    image = pair.source.prepare(None)
    msg = {"op": "put", "previous": None, "sha": image["sha256"]}
    client.call(msg, image["path"].read_bytes())
    digest = msg["sha"]
    assert receiver.tick(True)["fresh"]
    pair.memory.capture("尚未传输的变更")

    def renew():
        command = {"op": "renew", "healthy": False}
        if not legacy:
            command.update(op="negotiate", revision=receiver.lease.status()["revision"], assist="")
        return receiver.request("lease", command, b"")

    for _ in range(70):
        clock.advance(5)
        assert not receiver.tick(True)["promote"]
        assert renew()["granted"]
    assert not receiver.tick(True)["fresh"]
    if recovery == "offline":
        clock.advance(lease.WINDOW)
        assert receiver.tick(True)["promote"]
        return
    update = pair.source.prepare(digest)
    updated = update["sha256"]
    client.call({"op": "put", "previous": digest, "sha": updated}, update["path"].read_bytes())
    for _ in range(lease.HEALTH_TIMEOUT // 5):
        receiver.request("replicate", {"op": "ping", "previous": updated, "sha": updated}, b"")
        assert receiver.tick(True)["fresh"]
        assert renew()["granted"]
        clock.advance(5)
    assert not renew()["granted"]


def read(path):
    return json.loads(path.read_bytes())


def test_snapshot_idle_ping_delta_then_seal_even_after_receiver_restart(pair):
    client = LocalClient(pair)
    receiver = pair.receiver
    acks = []

    def pause(_):
        acks.append(read(pair.ack))
        assert len(acks) <= 3 and acks[-1]["sha"] == receiver.inspect()["sha256"]
        assert read(receiver.pulse)["sha"] == acks[-1]["sha"]
        assert receiver.tick(True)["fresh"]
        if len(acks) == 1:
            pair.clock.advance(1)
        elif len(acks) == 2:
            pair.memory.capture("synthetic first")
        else:
            pair.clock.advance(lease.WINDOW)
            promoted = receiver.tick(True)
            assert promoted["promote"] and promoted["mode"] == "promoted"
            pair.memory.capture("late commit after takeover")

    sender.watch(pair.source, client, pair.ack, pause)
    assert [msg["op"] for msg, _ in client.sent] == ["head", "put", "ping", "put", "put"]
    assert [a["transfer"] for a in acks] == ["full", "full", "delta"]
    assert all(a["latency_ms"] == 125 for a in acks)
    assert acks[0]["update"] == acks[1]["update"] < acks[1]["checked"]
    assert acks[0]["sha"] == acks[1]["sha"] != acks[2]["sha"]
    assert 0 == client.sent[2][1] < client.sent[3][1] < client.sent[1][1]
    assert read(pair.ack) == acks[-1] and read(receiver.pulse)["sha"] == acks[-1]["sha"]
    frozen = wire.Receiver(receiver.folder)
    assert frozen.inspect()["sha256"] == acks[-1]["sha"]
    assert frozen.inspect()["rows"]["records"] == 1
    assert frozen.request("replicate", {"op": "head"}, b"") == {"closed": True}
    assert not frozen.request("lease", {"op": "renew", "healthy": True}, b"")["granted"]
    assert frozen.tick(True)["mode"] == "promoted"


class Done(Exception):
    """Stop watch after its first fully acknowledged update."""


@pytest.mark.parametrize("during", ["put", "ping"])
def test_concurrent_commit_cannot_refresh_ack_for_outdated_image(pair, during):
    client = LocalClient(pair)
    previous_acks = []

    def call(msg, blob=b""):
        if previous_acks:
            assert msg["op"] == "put"
            assert (read(pair.ack) if pair.ack.exists() else None) == previous_acks[0]
        result = client.call(msg, blob)
        if msg["op"] == during and not previous_acks:
            previous_acks.append(read(pair.ack) if pair.ack.exists() else None)
            pair.memory.capture("commit after receiving but before returning the response")
        return result

    def pause(_):
        if previous_acks:
            assert pair.receiver.inspect()["rows"]["records"] == 1
            raise Done
        pair.clock.advance(1)

    with pytest.raises(Done):
        sender.watch(pair.source, SimpleNamespace(call=call), pair.ack, pause)
    assert len(previous_acks) == 1
    assert (previous_acks[0] is None) == (during == "put")
    ack = read(pair.ack)
    assert ack["transfer"] == "delta" and ack["sha"] == pair.receiver.inspect()["sha256"]
    assert ack["sha"] != client.sent[-2][0]["sha"]


def test_wrong_base_broken_packet_and_wrong_outer_digest_cannot_publish(pair):
    client = LocalClient(pair)
    first = pair.source.prepare()
    msg = {"op": "put", "previous": None, "sha": first["sha256"]}
    assert client.call(msg, first["path"].read_bytes()) == {"sha": first["sha256"]}
    original = pair.receiver.pulse.read_bytes()
    pair.memory.capture("new")
    next_image = pair.source.prepare(first["sha256"])
    data = next_image["path"].read_bytes()
    update = {"op": "put", "previous": first["sha256"], "sha": next_image["sha256"]}
    assert client.call(dict(update, previous=None), data) == {"retry": True}
    with pytest.raises((replica.ReplicaError, ValueError)):
        client.call(update, data[:-1])
    with pytest.raises((replica.ReplicaError, ValueError)):
        client.call(dict(update, sha="0" * 64), data)
    assert pair.receiver.inspect(force=True)["sha256"] == first["sha256"]
    assert pair.receiver.pulse.read_bytes() == original
    assert client.call(update, data)["sha"] == next_image["sha256"]


def test_expired_lease_does_not_promote_corrupt_cached_snapshot(pair):
    info = pair.source.prepare()
    pair.receiver.request(
        "replicate",
        {"op": "put", "previous": None, "sha": info["sha256"]},
        info["path"].read_bytes(),
    )
    assert pair.receiver.tick(True)["fresh"]
    pair.clock.advance(26)
    assert not pair.receiver.tick(True)["fresh"]
    pair.receiver.db.write_bytes(b"broken")
    pair.clock.advance(lease.WINDOW)
    state = pair.receiver.tick(True)
    assert not state["snapshot_ok"] and state["mode"] == "standby" and not state["promote"]
    assert pair.receiver.request("replicate", {"op": "head"}, b"") == {"sha": None}


def simulate_stdin(pair, monkeypatch, command, frame):
    override = {"umask": lambda _: None, "geteuid": lambda: 1000, "getenv": lambda _: command}
    monkeypatch.setattr(wire, "os", SimpleNamespace(**(vars(wire.os) | override)))
    monkeypatch.setattr(wire, "Receiver", lambda: pair.receiver)
    monkeypatch.setattr(wire, "signal", SimpleNamespace(alarm=lambda _: None))
    monkeypatch.setattr(wire, "sys", SimpleNamespace(stdin=SimpleNamespace(buffer=io.BytesIO(frame))))
    return wire.main()


def test_transport_frames_round_trip_over_one_in_memory_stream(pair, monkeypatch, capsys):
    info = pair.source.prepare()
    digest = info["sha256"]
    replies = [{"sha": None}, {"sha": digest}, {"sha": digest}]
    raw = b"".join(json.dumps(reply).encode("ascii") + b"\n" for reply in replies)
    child = SimpleNamespace(stdin=io.BytesIO(), stdout=io.BytesIO(raw))
    starts = []

    def spawn(args, **kwargs):
        starts.append(args)
        return child

    monkeypatch.setattr(sender, "subprocess", SimpleNamespace(Popen=spawn, PIPE=-1, DEVNULL=-3))
    monkeypatch.setattr(sender, "os", SimpleNamespace(environ={"CREDENTIALS_DIRECTORY": "synthetic"}))
    monkeypatch.setattr(
        sender, "signal", SimpleNamespace(SIGALRM=1, signal=lambda *_: None, alarm=lambda _: None)
    )
    transport = sender.Transport("replicate")
    assert transport.call({"op": "head"}) == replies[0]
    update = {"op": "put", "previous": None, "sha": digest}
    assert transport.call(update, info["path"].read_bytes()) == replies[1]
    assert transport.call({"op": "ping", "previous": digest, "sha": digest}) == replies[2]
    assert len(starts) == 1 and starts[0][-1] == "replicate"
    assert simulate_stdin(pair, monkeypatch, "replicate", child.stdin.getvalue()) == 0
    assert [json.loads(line) for line in capsys.readouterr().out.splitlines()] == replies
    assert pair.receiver.inspect()["sha256"] == digest


@pytest.mark.parametrize(
    "command,frame",
    [
        ("other", b""),
        ("lease", b'{"op":"renew","healthy":true,"n":1}\nx'),
        ("replicate", b'{"op":"head","n":true}\n'),
        ("replicate", b'{"op":"put","n":3}\nxx'),
        ("replicate", b'{"op":"head","n":-1}\n'),
        ("replicate", b'{"op":"head","n":9999999999}\n'),
        ("replicate", b'{"op":"head","n":0}'),
        ("replicate", b"x" * (wire.HEAD + 1) + b"\n"),
    ],
)
def test_invalid_input_frames_fail_closed(pair, monkeypatch, capsys, command, frame):
    assert simulate_stdin(pair, monkeypatch, command, frame) == 1
    assert capsys.readouterr().out == ""
    assert not pair.receiver.pulse.exists() and not pair.receiver.db.exists()
