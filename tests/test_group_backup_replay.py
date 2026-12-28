"""Replay synthetic QQ recovery material against a restored SQLite snapshot.

The fixture starts at the validated plaintext boundary. It never runs archived
programs, starts a client, reads host settings or connects to a live service.
"""

import asyncio
import hashlib
import json
import runpy
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from deploy import qq_archive
from everything import history_sync, secondary_auth, topics
from everything.generator import Model
from everything.memory import Memory
from everything.webapp import create_app
from tools.snapshot_db import snapshot

QQ = runpy.run_path(str(Path(__file__).resolve().parents[1] / "integrations/server-qq/bridge.py"))
ACCOUNT = "u_SyntheticArchive"
GROUP, PAUSED = "810001", "810002"
SIGNING = bytes(reversed(range(32))).hex()
CREATED = 1_800_000_000


def _event(number, group=GROUP):
    return {
        "account": ACCOUNT,
        "group": group,
        "speaker": "u_FakeReader",
        "event_id": str(10**18 + number),
        "seq": str(number),
        "time": 1_700_000_000 + number,
        "text": f"小组活动第{number}次讨论安排。",
    }


def _payload(root, *, progress):
    # Program and service entries are inert placeholders. Only the synthetic
    # key, pin, settings and optional cursor are needed by this exercise.
    texts = dict.fromkeys(qq_archive._PROGRAMS, "# synthetic placeholder")
    texts[qq_archive._MANIFEST] = json.dumps(
        {"slug": "everything_inbox", "injects": {"main": "./plugin.cjs"}}
    )
    texts[qq_archive._KEY] = (root / "key").read_bytes().hex()
    for name in (qq_archive._PIN, qq_archive._BRIDGE, qq_archive._APP):
        texts[name] = (root / Path(name).name).read_text()
    if progress:
        texts[qq_archive._HISTORY] = (root / "history.json").read_text()
    files = {
        name: {"text": text, "sha256": hashlib.sha256(text.encode()).hexdigest()}
        for name, text in texts.items()
    }
    raw = qq_archive._json({"format": "everything-qq-1", "created": CREATED, "files": files})
    assert qq_archive.validate_plaintext(raw, expected_created=CREATED)["history"] is progress
    assert ACCOUNT.encode() not in raw and _event(2)["text"].encode() not in raw
    return json.loads(raw)["files"]


def _start(root, monkeypatch):
    memory = Memory(root / "fixture.db")
    monkeypatch.setattr(secondary_auth, "_CONFIG", root / "app.json")
    client = TestClient(create_app(memory, Model("", "")), base_url="http://127.0.0.1")

    class LocalHTTP:
        # Exercise the bridge's actual signature and the application's auth
        # through Starlette's in-process transport. No chat route is allowed.
        def __init__(self, *_args, **_kwargs):
            pass

        def request(self, method, path, body, headers):
            assert (method, path) == ("POST", "/api/secondary/history")
            self.response = client.post(path, content=body, headers=headers)

        def getresponse(self):
            response = self.response
            assert response.is_success and "reply" not in response.json()
            return SimpleNamespace(
                status=response.status_code,
                getheader=response.headers.get,
                read=lambda limit: response.content[:limit],
            )

        def close(self):
            pass

    globals_ = QQ["Bridge"].__init__.__globals__
    monkeypatch.setitem(globals_, "CHAT_SETTINGS", root / "bridge.json")
    monkeypatch.setitem(globals_, "_Everything", LocalHTTP)
    bridge = QQ["Bridge"](storage=root, runtime=root, deliver=lambda _: pytest.fail("live delivery"))
    return bridge, memory, client


def _send(bridge, action, **fields):
    frame = dict(kind="history", account=ACCOUNT, action=action, **fields)
    result = asyncio.run(bridge.archive.handle(frame))
    assert "reply" not in result
    return result


def _page(bridge, run, events, *, group=GROUP, before="0", cursor=None):
    return _send(
        bridge,
        "page",
        run_id=run,
        group=group,
        before=before,
        cursor=cursor,
        items=events,
        scanned=len(events),
        done=cursor is None,
    )


def _records(memory):
    # Progress metadata can change; immutable source IDs, timestamps and
    # receipts must survive intact, with no chat or personal writes.
    with memory._db() as db:
        for table in ("chat_turns", "secondary_dispatch", "secondary_owner", "records"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
        return {
            table: [tuple(r) for r in db.execute(f"SELECT * FROM {table} ORDER BY 1")]
            for table in (
                "group_summary_queue",
                "group_topic_source",
                "group_history_source",
                "forgotten_group_events",
                "group_controls",
            )
        }


@pytest.mark.parametrize("checkpoint", ["matching", "stale", "missing"])
def test_recover_history_and_rescan(tmp_path, monkeypatch, checkpoint):
    monkeypatch.delenv("EVERYTHING_HA_NODE", raising=False)
    primary, standby = tmp_path / "primary", tmp_path / "restored"
    primary.mkdir()
    standby.mkdir()
    write = QQ["_write"]
    write(primary / "key", bytes(range(32)))
    write(
        primary / "bridge.json",
        json.dumps({"key": SIGNING, "owner": "810003", "groups": [GROUP]}).encode(),
    )
    write(primary / "app.json", json.dumps({"key": SIGNING, "owner_tail": "0003", "groups": 1}).encode())
    src, original, ui = _start(primary, monkeypatch)
    login = {"kind": "state", "client": "ready", "uid": ACCOUNT}
    assert src.receive(login)["ok"]
    assert _send(src, "begin", groups=[GROUP, PAUSED])["run_id"] == 1
    older, keep, erase = map(_event, (1, 2, 3))
    cursor = keep["event_id"]
    assert _page(src, 1, [keep, erase], cursor=cursor)["ok"]
    assert _page(src, 1, [_event(4, PAUSED)], group=PAUSED)["ok"]

    # The QQ checkpoint can precede the DB snapshot. A replay may encounter
    # both a page already committed and restrictions added after that checkpoint.
    files = _payload(primary, progress=checkpoint != "missing")
    assert _page(src, 1, [older], before=cursor)["ok"]
    rows = topics.originals(original)["items"]
    remove = next(row["id"] for row in rows if row["text"] == erase["text"])
    assert ui.post(
        "/api/topics", json={"action": "forget_source", "id": remove, "confirm": True}
    ).is_success
    paused = next(row for row in rows if row["text"] == _event(4)["text"])
    assert ui.post(
        "/api/layers",
        json={
            "action": "switch",
            "account": paused["account"],
            "group": paused["group"],
            "enabled": False,
        },
    ).is_success
    run = 1
    if checkpoint == "stale":
        run = history_sync.change(original, {"action": "rescan", "run_id": 1, "confirm": True})["run_id"]
    history_sync.change(original, {"action": "pause", "run_id": run, "confirm": True})
    baseline = _records(original)
    assert len(baseline["group_history_source"]) == 3 and len(baseline["forgotten_group_events"]) == 1
    image = tmp_path / "offline.db"
    digest = snapshot(Path(original.path), image)["sha256"]
    shutil.copyfile(image, standby / "fixture.db")
    shutil.copyfile(original.journal, standby / original.journal.name)
    assert snapshot(standby / "fixture.db")["sha256"] == digest

    for name in (
        qq_archive._KEY,
        qq_archive._PIN,
        qq_archive._BRIDGE,
        qq_archive._APP,
        qq_archive._HISTORY,
    ):
        if name in files:
            text = files[name]["text"]
            write(
                standby / Path(name).name,
                bytes.fromhex(text) if name == qq_archive._KEY else text.encode(),
            )
    dst, recovered, web = _start(standby, monkeypatch)
    assert dst.key == src.key and dst.pin == src.pin
    assert not dst.receive({**login, "uid": "u_WrongFixture"})["ok"]
    assert dst.receive(login)["ok"] and dst.chat_config == src.chat_config
    assert not _send(dst, "poll")["enabled"]
    assert web.post("/api/secondary/history", json={"mode": "poll"}).status_code == 403
    history_sync.change(recovered, {"action": "resume", "run_id": run, "confirm": True})
    plan = _send(dst, "begin", groups=[PAUSED, GROUP])
    assert plan["jobs"] == [[1, cursor if checkpoint == "matching" else "0"]]
    if checkpoint == "matching":
        assert _page(dst, run, [older], before=cursor)["ok"]
        assert history_sync.overview(recovered)["duplicate"] == 1
        run = history_sync.change(recovered, {"action": "rescan", "run_id": run, "confirm": True})[
            "run_id"
        ]
        assert _send(dst, "begin", groups=[PAUSED, GROUP])["jobs"] == [[1, "0"]]
    if run > 1:
        assert not _page(dst, run - 1, [_event(5)])["ok"]
    assert not _page(dst, run, [_event(5, PAUSED)], group=PAUSED)["ok"]
    assert not _page(dst, run, [{**keep, "mention": True}])["ok"]
    assert _page(dst, run, [older, keep, erase])["ok"]
    status = history_sync.overview(recovered)
    assert (status["finished"], status["paused"], status["history_originals"]) == (1, 1, 3)
    assert (status["accepted"], status["duplicate"], status["forgotten"]) == (0, 2, 1)
    assert _records(recovered) == baseline
    for bridge in (src, dst):
        assert bridge.counts["chat_requests"] == bridge.counts["chat_answers"] == 0
        assert not bridge.chats and all(queue.empty() for queue in bridge.queues)
