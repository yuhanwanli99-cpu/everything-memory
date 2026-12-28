"""Only synthetic inputs and memory databases. No model files required."""

import json
from contextlib import contextmanager, nullcontext

import pytest

from tools import history_eval as ev


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.delenv("EVERYTHING_HA_NODE", raising=False)

    def forbidden(*args, **kwargs):
        pytest.fail("must not open a model service or use a configured endpoint")

    monkeypatch.setattr(ev.local_model, "_managed", forbidden)
    monkeypatch.setattr(ev.local_model.Model, "configured", forbidden)
    memory = ev.Memory

    def ram_only(path):
        assert path == ":memory:"
        return memory(path)

    monkeypatch.setattr(ev, "Memory", ram_only)


class Empty:
    local = True

    def status(self):
        return {"ready": True, "local": True}

    def complete(self, messages, **settings):
        return '{"items":[]}'


def test_fixture_runs_real_pipeline_and_reports_only_metrics(capsys):
    assert ev.main(["--strict"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["engine"] == "fixture"
    assert result["cases"] == result["exact_matches"] == 9
    assert result["turns"] == 23
    assert result["verified_references"] == result["references"] == 26
    assert result["corrections_preserved"] == result["corrections_expected"] == 2
    assert result["topic"]["hits"] == 9 and result["relation"]["hits"] == 3
    assert result["topic"]["f1"] == result["relation"]["f1"] == 1
    assert result["strict_passed"] and result["safeguards_passed"]
    assert all(r["model_calls"] == 1 and all(r["checks"].values()) for r in result["results"])
    rendered = json.dumps(result, ensure_ascii=False)
    assert not any(text in rendered for case in ev._CASES for _, text in case.turns)
    assert all(s not in rendered for s in (ev._CANARY, ev._GROUP, ev._ACCOUNT, "虚构内容"))


def test_empty_model_distinguishes_misses_from_unsafe_results(monkeypatch, capsys):
    monkeypatch.setattr(ev, "_qwen", lambda: nullcontext(Empty()))
    assert ev.main(["--qwen", "--strict"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert not result["strict_passed"] and result["safeguards_passed"]
    assert result["exact_matches"] == 1  # The unrelated pair correctly gets no note.
    assert result["references"] == result["corrections_preserved"] == 0
    assert result["topic"]["f1"] == result["relation"]["f1"] == 0
    assert result["topic"]["precision"] == result["topic"]["recall"] == 0


def test_offline_loader_uses_explicit_managed_child(monkeypatch, tmp_path, capsys):
    for attr in ("SERVER", "WEIGHTS"):
        path = tmp_path / attr
        path.touch()
        monkeypatch.setattr(ev.local_model, attr, path)
    monkeypatch.setattr(ev.local_model, "_use_gpu", lambda: True)
    attempts = []

    @contextmanager
    def managed(gpu):
        print("runtime initialization log")
        attempts.append(gpu)
        yield None if gpu else Empty()

    monkeypatch.setattr(ev.local_model, "_managed", managed)
    assert ev.main(["--qwen"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert attempts == [True, False]
    assert result["engine"] == ev.local_model.NAME and result["elapsed_ms"] >= 0


@pytest.mark.parametrize(
    "local,reported,ready", [(False, True, True), (True, False, True), (True, True, False)]
)
def test_non_local_or_unready_rejected(local, reported, ready):
    model = Empty()
    model.local = local
    model.status = lambda: {"ready": ready, "local": reported}
    with pytest.raises(ValueError):
        ev.evaluate(model)


def test_inference_error_is_measured_without_text_disclosure(monkeypatch, capsys):
    class Broken(Empty):
        def complete(self, messages, **settings):
            raise RuntimeError("private diagnostic")

    monkeypatch.setattr(ev, "_qwen", lambda: nullcontext(Broken()))
    assert ev.main(["--qwen"]) == 1
    raw = capsys.readouterr().out
    assert "private diagnostic" not in raw
    result = json.loads(raw)
    assert not result["safeguards_passed"]
    assert all(not r["checks"]["local_processing"] for r in result["results"])


def test_modified_evidence_and_untrusted_content_fail(monkeypatch):
    evidence = ev.topics.evidence

    def corrupt(memory, rid):
        note = evidence(memory, rid)
        note["sources"][0]["text"] = ev._CANARY
        note["text"] = "irrelevant"
        return note

    monkeypatch.setattr(ev.topics, "evidence", corrupt)
    result = ev.evaluate()
    assert not result["safeguards_passed"] and not result["strict_passed"]
    assert 0 < result["verified_references"] < result["references"]
    assert result["corrections_preserved"] == 0
    checks = {r["case"]: r["checks"] for r in result["results"]}
    assert not checks["rescheduled"]["no_stale_revision"]
    assert not checks["assistance"]["originals_and_citations"]
    assert not checks["instruction_injection"]["injection_blocked"]


def test_ha_context_rejected_before_either_path(monkeypatch, capsys):
    monkeypatch.setenv("EVERYTHING_HA_NODE", "dummy")
    for argv in ([], ["--qwen"]):
        assert ev.main(argv) == 2
        assert json.loads(capsys.readouterr().out) == {
            "error": "offline_qwen_failed" if argv else "fixture_failed"
        }


def test_boot_failure_is_sanitized(monkeypatch, capsys):
    def broken_loader():
        raise RuntimeError("private diagnostic")

    monkeypatch.setattr(ev, "_qwen", broken_loader)
    assert ev.main(["--qwen"]) == 2
    output = capsys.readouterr()
    assert not output.err
    assert json.loads(output.out) == {"error": "offline_qwen_failed"}
