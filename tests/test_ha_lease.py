"""Deterministic clock, independent callers, no real services or credentials."""

import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from deploy import ha_lease as ha

READY = {"snapshot_ok": True, "app_ready": True}


@pytest.fixture
def witness(tmp_path, monkeypatch):
    clock = SimpleNamespace(boot="boot-a", ns=0)
    monkeypatch.setattr(ha, "_boot_id", lambda: clock.boot)
    monkeypatch.setattr(ha, "_now", lambda: clock.ns)
    if os.name == "nt":
        # NT has neither flock nor directory fsync. Keep the actual persistence path.
        lock = threading.Lock()
        monkeypatch.setattr(ha, "_exclusive", lambda fd: lock)
        monkeypatch.setattr(ha, "_sync_directory", lambda directory: None)
    directory = tmp_path / "witness"
    arbiter, ssh = ha.Lease(directory), ha.Lease(directory)

    def at(seconds):
        clock.ns = int(seconds * ha.NS)

    return SimpleNamespace(local=arbiter, remote=ssh, at=at, clock=clock, directory=directory)


def test_disabled_is_inert_and_arming_is_idempotent(witness):
    local, remote = witness.local, witness.remote
    assert remote.status()["mode"] == "disabled"
    assert not remote.renew()["granted"]
    assert not local.tick(**READY)["promote"]
    assert local.standby()["wait"] == 70
    witness.at(12)
    assert local.standby()["wait"] == 58
    assert remote.status()["renew_allowed"] is True
    assert remote.renew()["ttl"] == 40
    assert local.disable()["mode"] == "disabled"
    witness.at(500)
    assert not local.tick(**READY)["can_promote"]
    assert remote.renew()["ttl"] == 0
    assert local.standby()["wait"] == 70


def test_renew_in_grace_restarts_the_complete_fencing_window(witness):
    local, remote = witness.local, witness.remote
    local.standby()
    for second in range(0, 51, 5):
        witness.at(second)
        reply = remote.renew()
        assert reply["granted"] and reply["ttl"] == reply["remaining"] == 40
        assert reply["wait"] == 70
        assert local.tick(**READY)["stage"] == "leased"
    witness.at(90)
    state = local.status()
    assert state["stage"] == "grace" and state["wait"] == 30 and state["remaining"] == 0
    assert state["renew_allowed"] and not state["granted"] and state["ttl"] == 0
    witness.at(119)
    assert remote.renew()["granted"]
    witness.at(120)
    assert local.tick(**READY)["wait"] == 69
    witness.clock.ns = 189 * ha.NS - 1
    state = local.tick(**READY)
    assert state["wait"] == 1 and not state["can_promote"] and not state["promote"]
    witness.at(189)
    state = local.status()
    assert state["can_promote"] and state["renew_allowed"] and not state["promote"]
    assert remote.renew()["granted"]
    assert local.tick(**READY)["wait"] == 70


def test_exact_deadline_and_durable_takeover_cannot_be_undone(witness):
    local = witness.local
    local.standby()
    witness.remote.renew()
    witness.at(70)
    decision = local.tick(**READY)
    assert decision["promote"] and decision["reason"] == "lease_expired"
    assert not decision["renew_allowed"] and not decision["can_promote"]
    witness.clock.boot = "boot-b"
    witness.at(2)
    recovered = ha.Lease(witness.directory)
    for state in (
        recovered.status(),
        recovered.restart(),
        recovered.disable(),
        recovered.standby(),
        recovered.renew(),
        recovered.tick(snapshot_ok=False, app_ready=False),
    ):
        assert state["mode"] == "promoted" and state["reason"] == "lease_expired"
        assert not state["granted"] and not state["promote"] and not state["renew_allowed"]


@pytest.mark.parametrize("snapshot,app", [(False, False), (False, True), (True, False)])
def test_fresh_readiness_required_even_after_prior_success(witness, snapshot, app):
    local = witness.local
    local.standby()
    local.tick(**READY)
    witness.at(100)
    result = local.tick(snapshot_ok=snapshot, app_ready=app)
    assert result["stage"] == "blocked" and result["renew_allowed"]
    assert not result["can_promote"] and not result["promote"]
    assert local.tick(**READY)["promote"]


@pytest.mark.parametrize("cause", ["restart", "boot", "rollback"])
def test_recovery_reserves_another_full_window(witness, cause):
    local = witness.local
    witness.at(100)
    local.standby()
    witness.remote.renew()
    local.tick(**READY)
    if cause == "restart":
        start = 169
        witness.at(start)
        result = local.restart()
    else:
        if cause == "boot":
            witness.clock.boot = "boot-b"
        start = 500 if cause == "boot" else 3
        witness.at(start)
        result = local.status()
    assert result["wait"] == 70 and not result["snapshot_ok"] and result["renew_allowed"]
    witness.at(start + 69)
    assert not local.tick(**READY)["promote"]
    witness.at(start + 70)
    assert local.tick(**READY)["promote"]


def test_arbitration_restart_does_not_revoke_a_valid_grant(witness):
    witness.local.standby()
    witness.remote.renew()
    witness.at(12)
    status = witness.local.restart()
    assert status["wait"] == 70 and status["remaining"] == 28
    assert witness.remote.renew()["granted"]


@pytest.mark.parametrize("cause,threshold", [("unhealthy", 120), ("sync_failed", 300)])
def test_persistent_fault_denies_renewals_but_respects_last_grant(witness, cause, threshold):
    local, remote = witness.local, witness.remote
    local.standby()
    for second in range(0, threshold, 5):
        witness.at(second)
        assert not local.tick(**READY, sync_ok=cause != "sync_failed")["promote"]
        assert remote.renew(healthy=cause != "unhealthy")["granted"]
    witness.at(threshold)
    denied = remote.renew(healthy=cause != "unhealthy")
    assert denied["stage"] == "draining" and denied["reason"] == cause
    assert denied["wait"] == 65 and denied["remaining"] == 35
    assert not denied["granted"] and not denied["renew_allowed"] and denied["ttl"] == 0
    witness.at(threshold + 64)
    assert not local.tick(**READY, sync_ok=cause != "sync_failed")["promote"]
    witness.at(threshold + 65)
    state = local.tick(**READY, sync_ok=cause != "sync_failed")
    assert state["promote"] and state["reason"] == cause


def test_short_degradation_recovers_and_bad_standby_does_not_force_an_outage(witness):
    local, remote = witness.local, witness.remote
    local.standby()
    for second in range(0, 401, 5):
        witness.at(second)
        local.tick(snapshot_ok=False, app_ready=True, sync_ok=False)
        assert remote.renew(False)["granted"]
    local.tick(**READY, sync_ok=False)
    assert not remote.renew(False)["granted"]
    assert not remote.renew(True)["granted"]  # Sync is still degraded.
    local.tick(**READY, sync_ok=True)
    assert remote.renew(True)["granted"]
    witness.at(410)
    local.tick(**READY, sync_ok=False)
    assert remote.renew(False)["granted"]


def test_parallel_grant_or_takeover_never_both(witness):
    local, remote = witness.local, witness.remote
    local.standby()
    remote.renew()
    witness.at(70)
    start = threading.Barrier(2)

    def race(operation):
        start.wait(timeout=5)
        return operation()

    with ThreadPoolExecutor(max_workers=2) as workers:
        renew = workers.submit(race, remote.renew)
        elect = workers.submit(race, lambda: local.tick(**READY))
        allowed, promoted = renew.result()["granted"], elect.result()["promote"]
    assert allowed != promoted
    assert (local.status()["mode"] == "promoted") == promoted


@pytest.mark.parametrize("bad", [None, 1, "false", []])
def test_non_boolean_health_never_authorizes_a_transition(witness, bad):
    local = witness.local
    local.standby()
    witness.at(100)
    with pytest.raises(ha.LeaseError):
        local.renew(bad)
    for field in ("app_ready", "snapshot_ok", "sync_ok"):
        with pytest.raises(ha.LeaseError):
            local.tick(**(READY | {field: bad}))
    assert local.status()["mode"] == "standby"


@pytest.mark.parametrize("raw", [b"{", b"{}", b'{"mode":"disabled","mode":"standby"}', b"x" * 4097])
def test_unreadable_state_is_never_reinitialized(witness, raw):
    local = witness.local
    local.standby()
    local.path.write_bytes(raw)
    for operation in (local.standby, local.renew, lambda: local.tick(**READY)):
        with pytest.raises(ha.LeaseError):
            operation()
    assert local.path.read_bytes() == raw


def test_failed_replace_does_not_publish_a_permit_or_promotion(witness, monkeypatch):
    local = witness.local
    local.standby()
    previous = local.path.read_bytes()
    witness.at(80)

    def fail_replace(*args):
        raise OSError("simulated disk failure")

    monkeypatch.setattr(ha.os, "replace", fail_replace)
    with pytest.raises(OSError):
        witness.remote.renew()
    with pytest.raises(OSError):
        local.tick(**READY)
    assert local.path.read_bytes() == previous
    assert not list(witness.directory.glob(".lease-*"))


def test_directory_fsync_before_acknowledgement(witness, monkeypatch):
    local = witness.local
    local.standby()
    witness.at(10)
    observed = []

    def fail_sync(directory):
        state = json.loads((directory / "lease.json").read_text())
        observed.append(state["grant"])
        raise OSError("simulated directory sync failure")

    monkeypatch.setattr(ha, "_sync_directory", fail_sync)
    with pytest.raises(OSError):
        local.renew()
    assert observed == [10 * ha.NS]


def test_visible_promotion_requires_a_successful_directory_barrier(witness, monkeypatch):
    witness.local.standby()
    witness.at(70)

    def failing_barrier(directory):
        assert json.loads((directory / "lease.json").read_text())["mode"] == "promoted"
        raise OSError("directory sync failed")

    with monkeypatch.context() as patch:
        patch.setattr(ha, "_sync_directory", failing_barrier)
        with pytest.raises(OSError):
            witness.local.tick(**READY)
        with pytest.raises(OSError):
            witness.remote.status()
        with pytest.raises(OSError):
            witness.remote.renew()
    assert witness.remote.status()["mode"] == "promoted"
    assert not witness.remote.renew()["granted"]
