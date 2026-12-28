"""A silent login screen is a valid state. Service recovery is strictly bounded."""

import runpy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "integrations" / "server-qq"
health = runpy.run_path(str(ROOT / "health.py"))


@pytest.mark.parametrize(
    ("changes", "unit"),
    [
        ({}, None),
        ({"heartbeat_age": 121}, "CLIENT"),
        ({"heartbeat_age": 121, "status_age": 99}, "BRIDGE"),
        ({"status_age": 91}, "BRIDGE"),
        ({"status_age": 92, "bridge_age": -1}, None),
        ({"heartbeat_age": 200, "client_age": -1}, None),
        ({"heartbeat_age": 200, "client_age": 50}, None),
        ({"heartbeat_age": 200, "bridge_age": 37}, None),
        ({"heartbeat_age": 180, "last": 930}, None),
        ({"status_age": 200, "last": 550}, None),
    ],
)
def test_hung_process_policy(changes, unit):
    state = {
        "now": 1000,
        "last": -1000,
        "bridge_age": 300,
        "client_age": 290,
        "status_age": 3,
        "heartbeat_age": 11,
    }
    assert health["decide"](**(state | changes)) == (health[unit] if unit else None)


def test_window_never_renders_group_chats(monkeypatch, tmp_path):
    import json
    import time

    body = runpy.run_path(str(ROOT / "window.py"))
    routine = body["handle"]
    dummy = tmp_path / "state.json"
    monkeypatch.setitem(routine.__globals__, "STATE", dummy)
    for state in ("ready", "loaded", "mismatch", "offline"):
        dummy.write_text(json.dumps({"state": state, "seen_at": int(time.time()), "account": "hidden"}))
        assert body["read_state"]()["state"] == state
        assert "image" not in body["read_state"]()
        assert "account" not in body["read_state"]()
    dummy.write_text(json.dumps({"state": "login", "seen_at": int(time.time() - 100)}))
    assert body["read_state"]()["state"] == "offline"


def test_window_exposes_only_aggregate_chat_counts(monkeypatch, tmp_path):
    import json
    import time

    state = tmp_path / "state.json"
    metrics = tmp_path / "metrics.json"
    read = runpy.run_path(str(ROOT / "window.py"))["read_state"]
    monkeypatch.setitem(read.__globals__, "STATE", state)
    monkeypatch.setitem(read.__globals__, "METRICS", metrics)
    state.write_text(
        json.dumps({"state": "ready", "seen_at": int(time.time()), "chat_answers": 2, "text": "secret"})
    )
    metrics.write_text(
        json.dumps({"direct": 4, "sent": 2, "unconfirmed": -1, "no_route": True, "user": "secret"})
    )
    result = read()
    assert result["direct"] == 4 and result["sent"] == result["chat_answers"] == 2
    assert "secret" not in str(result) and "unconfirmed" not in result and "no_route" not in result
    metrics.write_bytes(b"[" * 8300)
    assert read()["state"] == "ready"
