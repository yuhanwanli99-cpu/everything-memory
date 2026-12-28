"""On-demand health details only expose aggregate counts and navigation metadata."""

import json
import os
import sqlite3
import time
from contextlib import closing

import pytest
from starlette.testclient import TestClient

from everything import operations
from everything.conversations import Conversations
from everything.generator import Model
from everything.memory import Memory
from everything.webapp import create_app


def test_on_demand_read_only_summary_counts_and_bounded_failed_jobs(tmp_path, monkeypatch):
    monkeypatch.delenv("EVERYTHING_HA_NODE", raising=False)
    memory = Memory(tmp_path / "demo.sqlite3")
    chats = Conversations(memory)
    for n in range(12):
        turn = chats.append(
            None, "private-synthetic", "reply", "offline", f"private-request-{n}", n != 11
        )
        if n < 9:
            leased = chats.claim()
            if n == 0:
                chats.finish(turn["id"], "note", "private")
            elif n == 1:
                chats.finish(turn["id"], "")
            else:
                chats.fail(turn["id"], "sensitive-message")
    chats.claim()
    with (
        closing(sqlite3.connect(memory.path)) as db,
        TestClient(create_app(memory, model=Model("", "")), base_url="http://localhost") as client,
    ):
        before = db.execute("PRAGMA data_version").fetchone()
        response = client.get("/api/operations")
        assert response.status_code == 200
        data = response.json()
        assert data["summary"] == {
            "disabled": 1,
            "done": 1,
            "skipped": 1,
            "failed": 7,
            "processing": 1,
            "pending": 1,
        }
        assert data["backup"] is None
        assert len(data["jobs"]) == 6
        assert all(job["state"] == "failed" and job["channel"] == "web" for job in data["jobs"])
        assert not any(
            word in json.dumps(data) for word in ("private", "sensitive", "reply", leased["lease_token"])
        )
        assert (
            client.get("/api/operations", headers={"origin": "https://example.org"}).status_code == 403
        )
        assert client.post("/api/operations", json={}).status_code == 405
        assert db.execute("PRAGMA data_version").fetchone() == before


@pytest.mark.parametrize(("role", "scope"), [("primary", "offsite"), ("standby", "local")])
def test_only_accept_empty_delivery_marker_with_sane_clock(tmp_path, monkeypatch, role, scope):
    path = tmp_path / "delivered"
    monkeypatch.setattr(operations, "BACKUP", path)
    monkeypatch.setenv("EVERYTHING_HA_NODE", role)
    assert operations.backup_status() == {"scope": scope, "at": None}
    path.write_text("this should never be returned")
    assert operations.backup_status()["at"] is None
    path.write_bytes(b"")
    when = operations.backup_status()
    assert when["scope"] == scope and when["at"].endswith("+00:00")
    future = time.time() + 7200
    os.utime(path, (future, future))
    assert operations.backup_status()["at"] is None
