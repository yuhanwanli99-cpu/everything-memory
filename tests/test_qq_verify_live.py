"""Local verification with synthetic SQLite, fake status and no live transport."""

import importlib.util
import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from everything import group_summary
from everything.memory import Memory

MODULE = Path(__file__).resolve().parents[1] / "integrations" / "server-qq" / "verify_live.py"
spec = importlib.util.spec_from_file_location("qq_verify_live", MODULE)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)
NOW = 1_850_000_000
PHRASE = "春升博物馆周六在南门集合。"
SOURCE = "a" * 64
OFFICIAL = "d" * 64


@pytest.fixture
def sample(tmp_path, monkeypatch):
    monkeypatch.delenv("EVERYTHING_HA_NODE", raising=False)
    db = tmp_path / "synthetic.sqlite3"
    status = tmp_path / "fake.json"
    status.write_text(
        json.dumps(
            {
                "seen_at": NOW - 3,
                "pinned": True,
                "state": "ready",
                "accepted": 1,
                "last_accepted_at": NOW - 2,
                "secret": "not for output",
            }
        )
    )
    monkeypatch.setattr(check, "DATABASE", db)
    monkeypatch.setattr(check, "BRIDGE", status)
    monkeypatch.setattr(check, "time", SimpleNamespace(time=lambda: NOW))
    monkeypatch.setattr(
        check,
        "_web",
        lambda: {
            "chat": {
                "ready": True,
                "summary_local": True,
                "summary_ready": True,
                "summary_model": "Qwen3-1.7B",
            },
            "qq": {"state": "connected", "detail": "hidden"},
        },
    )
    monkeypatch.setattr(group_summary, "_now", lambda: check._stamp(NOW - 3))
    return Memory(db)


def add(memory, text=PHRASE, account=SOURCE, idx=1, number=1):
    item = {
        "account": account,
        "group": "b" * 64,
        "speaker": "c" * 64,
        "event_id": f"{number:064x}",
        "text": text,
    }
    receipt = group_summary.ingest(memory, item, official=account == OFFICIAL)
    if idx is not None and receipt["status"] == "pending":
        model = Mock(local=True)
        model.status.return_value = {"ready": True, "local": True}
        model.complete.return_value = json.dumps({"index": idx})
        assert group_summary.work_once(memory, model)


def test_probe_full_message_and_no_output_leak(sample, monkeypatch, capsys):
    full = "大家好。" + PHRASE + "拜拜！"
    add(sample, full)
    before = check.DATABASE.read_bytes()
    monkeypatch.setattr(check.sys, "stdin", SimpleNamespace(buffer=io.BytesIO((full + "\n").encode())))
    assert check.main(["--probe", "--since", str(NOW - 3)]) == 0
    captured = capsys.readouterr()
    assert not captured.err
    out = json.loads(captured.out)
    assert all(type(v) in (bool, int) for v in out.values())
    assert all(v not in captured.out for v in (PHRASE, SOURCE, str(NOW), "hidden", "not for output"))
    assert (
        out["db_ok"] and out["bridge_ready"] and out["bridge_last_match"] and out["bridge_counts_match"]
    )
    assert out["summary_local"] and out["qwen_1_7b"] and out["official_connected"]
    assert out["done"] == out["social_matched"] == out["fts_rows"] == out["fts_hits"] == 1
    assert out["probe_received"] == out["probe_excerpt"] == out["probe_fts_hits"] == 1
    assert out["probe_exact"] == 0
    assert out["full_quote_matches"] == 0
    assert check.DATABASE.read_bytes() == before
    assert check.inspect(NOW - 3, PHRASE)["probe_received"] == 0
    assert check.inspect(NOW - 2)["received"] == 0


def test_scope_key_and_index_integrity(sample):
    with sample._db(write=True) as db:
        db.execute("INSERT INTO official_intake VALUES (?,1)", (OFFICIAL,))
    add(sample, account=OFFICIAL)
    with sample._db(write=True) as db:
        db.execute("UPDATE official_intake SET enabled=0")
    assert check.inspect(NOW - 10, PHRASE)["probe_received"] == 0
    add(sample)
    out = check.inspect(NOW - 10, PHRASE)
    assert (
        out["probe_exact"] == out["received"] == out["official_received"] == out["probe_fts_hits"] == 1
    )
    assert out["full_quote_matches"] == 1
    with sample._db(write=True) as db:
        db.execute("UPDATE longterm_group_fts SET terms='unrelated'")
    out = check.inspect(NOW - 10, PHRASE)
    assert out["fts_rows"] == 1
    assert out["fts_hits"] == out["probe_fts_hits"] == 0
    with sample._db(write=True) as db:
        db.execute("UPDATE longterm_group SET speaker=? WHERE account=?", ("e" * 64, SOURCE))
    out = check.inspect(NOW - 10, PHRASE)
    assert out["done"] == 1 and out["social_matched"] == out["probe_excerpt"] == 0


def test_rule_worker_skip_failure_pending_and_stale_status(sample):
    add(sample, "您好。", idx=0)
    add(sample, "大家好。", number=2)
    add(sample, idx=9, number=3)
    add(sample, account="f" * 64, number=4, idx=None)
    check.BRIDGE.write_text(
        json.dumps({"state": "ready", "pinned": True, "seen_at": NOW - 40, "accepted": 4})
    )
    out = check.inspect(NOW - 10, "大家好。")
    assert out["received"] == 4 and out["sources"] == 2 and not out["bridge_counts_match"]
    assert not out["bridge_ready"] and not out["bridge_fresh"]
    assert out["rule_skipped"] == out["worker_skipped"] == out["failed"] == out["pending"] == 1
    assert out["probe_received"] == out["probe_skipped"] == 1
    assert not out["probe_fts_hits"]


def test_unavailable_dependencies_no_file_creation(sample, monkeypatch, capsys):
    missing = check.DATABASE.with_name("absent.sqlite")
    monkeypatch.setattr(check, "DATABASE", missing)
    check.BRIDGE.write_bytes(b"broken")
    monkeypatch.setattr(check, "_web", Mock(side_effect=OSError("hidden details")))
    assert check.main(["--since", "0"]) == 1
    assert json.loads(capsys.readouterr().out) == {"db_ok": False, "web_ok": False, "bridge_ok": False}
    assert not missing.exists()


def test_status_uses_only_local_get(monkeypatch):
    conn = Mock()
    conn.getresponse.return_value.status = 200
    conn.getresponse.return_value.read.return_value = b'{"ok":true}'
    make = Mock(return_value=conn)
    monkeypatch.setattr(check, "_LocalStatus", make)
    assert check._web() == {"ok": True}
    make.assert_called_once_with("127.0.0.1", 18428, timeout=4)
    conn.request.assert_called_once_with("GET", "/api/status", headers={"Connection": "close"})
    conn.close.assert_called_once()
    conn.getresponse.return_value.status = 302
    with pytest.raises(ValueError):
        check._web()


def test_sample_limit_does_not_hide_probe(sample, monkeypatch):
    monkeypatch.setattr(check, "SAMPLE", 1)
    add(sample)
    add(sample, "周日去西门。", number=2)
    result = check.inspect(NOW - 10, PHRASE)
    assert result["fts_rows"] == result["done"] == 2
    assert result["fts_checked"] == result["fts_hits"] == 1
    assert result["probe_fts_hits"] == 1


@pytest.mark.parametrize(
    ("argv", "data"),
    [
        (["--since", "bad input"], b""),
        (["--since", "0", "--probe"], b"\xff"),
        (["--since", "0", "--probe"], b""),
        (["--since", "0", "--probe"], b"a" * 1501),
        (["--since", "0", "--probe"], b"\0"),
        (["--since", "0", "--probe", "hidden details"], b"x"),
    ],
)
def test_bad_input_never_echoed(sample, argv, data, capsys, monkeypatch):
    monkeypatch.setattr(check.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(data)))
    assert check.main(argv) == 2
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"check_error": True}
    assert not captured.err
