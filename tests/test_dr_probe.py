"""Offline application drills with a simulated managed Qwen process."""

import json
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from deploy import check_restored, dr_probe
from everything import go_chat, local_model, qq_live
from everything.conversations import Conversations
from everything.generator import Model
from everything.runtime import open_memory
from tools.snapshot_db import snapshot

PRIVATE = "synthetic-no-output-52391"


@pytest.fixture
def drill(tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("unexpected external transport, QQ service startup or Go initialization")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", unexpected)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", unexpected)
    monkeypatch.setattr(qq_live.QQService, "start", unexpected)
    monkeypatch.setattr(go_chat.GoChat, "__init__", unexpected)
    monkeypatch.setattr(dr_probe, "ROOT", tmp_path)
    monkeypatch.setattr(dr_probe, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(dr_probe, "platform", SimpleNamespace(machine=lambda: "x86_64"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("EVERYTHING_CHAT_URL", raising=False)
    process = Mock()
    process.poll.return_value = None
    model = Model(
        "http://127.0.0.1:1234/v1/chat/completions", local_model.NAME, process=process, device="CPU"
    )
    model.complete = Mock(return_value=json.dumps({"kind": "plan", "summary": "每周六练习羽毛球。"}))
    entered = []

    @contextmanager
    def synthetic_model():
        print(PRIVATE)
        entered.append(True)
        try:
            yield model
        finally:
            entered.append(False)

    monkeypatch.setattr(local_model, "local_chat", synthetic_model)
    path = tmp_path / "data" / "restored.sqlite3"
    path.parent.mkdir()
    return SimpleNamespace(path=path, model=model, entered=entered)


def run(capsys, expected):
    assert dr_probe.main() == expected
    output = capsys.readouterr()
    assert not output.err and len(output.out.splitlines()) == 1
    assert PRIVATE not in output.out and dr_probe.MESSAGE not in output.out
    return json.loads(output.out)


def test_real_synthetic_snapshot_mcp_bge_and_asgi_no_restored_job_replayed(drill, capsys):
    memory = open_memory(drill.path.parent / "fixture.sqlite3")
    chat = Conversations(memory)
    with chat.qq_dispatch("fake", PRIVATE, "request") as (peer, thread, _):
        chat.append(thread, PRIVATE, "模拟回答", "mock", "request", _qq_peer=peer)
    chat.finish(chat.claim()["id"], "合成测试", PRIVATE)
    chat.append(None, PRIVATE, "已排队", "mock", "pending")
    original = snapshot(memory.path, drill.path)
    before = drill.path.stat().st_mtime_ns
    files = set(drill.path.parent.iterdir())

    report = run(capsys, 0)
    assert report["ok"] and report["qwen_ready"] and report["summary_ready"]
    assert report["bge_ready"] and report["web_ready"] and report["qq_imports"]
    assert report["restored"]["sha256"] == original["sha256"]
    assert report["restored"]["mcp_qq"] and report["restored"]["mcp_search"]
    assert report["restored"]["summary_status"]["pending"] == 1
    assert snapshot(drill.path) == original and drill.path.stat().st_mtime_ns == before
    assert set(drill.path.parent.iterdir()) == files
    assert drill.entered == [True, False]
    drill.model.complete.assert_called_once()
    messages = drill.model.complete.call_args.args[0]
    assert json.loads(messages[-1]["content"]) == {"原文": dr_probe.MESSAGE}
    assert PRIVATE not in str(messages)


def test_missing_snapshot_or_external_override_stops_before_inference(drill, monkeypatch, capsys):
    assert run(capsys, 1) == {"ok": False, "step": "restore", "error": "source"}
    monkeypatch.setenv("EVERYTHING_CHAT_URL", "http://127.0.0.1:1234")
    assert run(capsys, 1)["step"] == "environment"
    assert not drill.entered


@pytest.mark.parametrize("failure", ["unmanaged", "gpu", "skipped", "unrelated", "web"])
def test_failure_is_redacted_and_model_released(drill, monkeypatch, capsys, failure):
    monkeypatch.setattr(check_restored, "check", lambda _: {"ok": True})
    expected = "qwen_load"
    if failure == "unmanaged":
        drill.model.process = None
    elif failure == "gpu":
        drill.model.device = "Vulkan"
    elif failure in {"skipped", "unrelated"}:
        expected = "summary"
        kind = "skip" if failure == "skipped" else "note"
        drill.model.complete.return_value = json.dumps({"kind": kind, "summary": PRIVATE})
    else:
        expected = "web"
        monkeypatch.setattr(dr_probe, "_web", Mock(side_effect=RuntimeError(PRIVATE)))
    report = run(capsys, 1)
    assert set(report) == {"ok", "step", "error"}
    assert not report["ok"] and report["step"] == expected
    assert drill.entered == [True, False]
