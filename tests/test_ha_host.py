"""Test the ownership boundary without touching the service manager or production state."""

import hashlib
import json
import os
import sys
from types import SimpleNamespace

import pytest

from deploy import ha_host as host
from deploy.ha_prepare import UNITS, override


def test_deadline_counts_transport_time_and_rejects_late_or_ambiguous_replies(monkeypatch):
    monkeypatch.setattr(host, "now", lambda: 100)
    grant = {"mode": "standby", "ttl": 40, "granted": True}
    assert host.accepted(95, grant)
    assert not host.accepted(91, grant)
    assert not host.accepted(110, grant)
    for bad in (dict(grant, mode="promoted"), dict(grant, ttl=42), dict(grant, granted=1), {}):
        assert not host.accepted(95, bad)


@pytest.mark.parametrize("unit", UNITS)
def test_all_units_require_the_local_owner(unit):
    a, b = override(unit, True), override(unit, False)
    assert "BindsTo=everything-ha-primary.service" in a
    assert "ConditionPathExists=/run/everything-ha/permit.json" in a
    assert "ConditionPathExists=/var/lib/everything-recovery/ha-active" in b
    assert "BindsTo=" not in b


def test_dead_primary_revokes_permission_before_stopping_writers(tmp_path, monkeypatch):
    permit = tmp_path / "permit"
    permit.write_text('{"until":140}')
    monkeypatch.setattr(host, "PERMIT", permit)
    monkeypatch.setattr(host, "now", lambda: 102)
    assert host.local_allowed()
    calls = []

    def control(args, **kwargs):
        assert not permit.exists()
        calls.append(args)

    monkeypatch.setattr(host, "call", control)
    host.fence()
    assert not host.local_allowed()
    assert all(unit in calls[0] for unit in host.SERVICES)
    assert "--signal=SIGKILL" in calls[1] and "everything.service" in calls[1]


@pytest.fixture
def setup(tmp_path, monkeypatch):
    live = tmp_path / "personal.sqlite3"
    image = tmp_path / "standby.sqlite3"
    live.write_bytes(b"original")
    image.write_bytes(b"latest")
    (tmp_path / "state.json").write_text(
        json.dumps({"snapshot_sha256": hashlib.sha256(live.read_bytes()).hexdigest()})
    )
    monkeypatch.setattr(host, "LIVE", live)
    monkeypatch.setattr(host, "RECOVERY", tmp_path)
    monkeypatch.setattr(host, "ACTIVE", tmp_path / "marker")
    monkeypatch.setattr(host.ha_wire, "HOME", tmp_path)
    monkeypatch.setattr(host.ha_wire, "sync_dir", lambda _: None)
    monkeypatch.setattr(host, "target_ready", lambda: True)
    monkeypatch.setitem(
        sys.modules, "pwd", SimpleNamespace(getpwnam=lambda _: SimpleNamespace(pw_uid=123, pw_gid=123))
    )
    shim = SimpleNamespace(
        **(
            vars(os)
            | {"fchmod": lambda *_: None, "fchown": lambda *_: None, "O_NOFOLLOW": 0, "O_NONBLOCK": 0}
        )
    )
    monkeypatch.setattr(host, "os", shim)
    monkeypatch.setattr(host.ha_wire, "os", shim)
    return live, image, hashlib.sha256(image.read_bytes()).hexdigest()


def test_one_way_ownership_cannot_overwrite_new_data(setup):
    live, image, sha = setup
    host.materialize(sha)
    assert live.read_bytes() == image.read_bytes()
    assert json.loads(host.ACTIVE.read_bytes())["sha"] == sha
    live.write_bytes(b"first post failover conversation")
    with pytest.raises(ValueError):
        host.materialize(sha)
    assert live.read_bytes() == b"first post failover conversation"


@pytest.mark.parametrize("problem", ["tampered", "changed", "wal", "resume"])
def test_handoff_requires_verified_source_and_untouched_destination(setup, problem):
    live, image, sha = setup
    if problem == "resume":
        live.write_bytes(image.read_bytes())
        host.materialize(sha)
        assert host.ACTIVE.is_file()
        return
    if problem == "tampered":
        image.write_bytes(b"other")
    if problem == "changed":
        live.write_bytes(b"changed")
    if problem == "wal":
        live.with_name(live.name + "-wal").touch()
    old = live.read_bytes()
    with pytest.raises(ValueError):
        host.materialize(sha)
    assert not host.ACTIVE.exists() and old == live.read_bytes()
