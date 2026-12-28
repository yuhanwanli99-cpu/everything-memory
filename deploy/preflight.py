"""One manual VPS check. One synthetic Go turn, no personal DB, QQ socket or reply."""

from __future__ import annotations

import json
import math
import os
import re
import sys
import tempfile
import time
from contextlib import ExitStack, contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path

from everything.chat import Chat, recall
from everything.encoder import LocalEncoder
from everything.generator import Model, ModelError
from everything.go_chat import GoChat
from everything.local_model import NAME, local_chat
from everything.memory import Memory
from everything.qq_config import Bot
from everything.qq_reply import QQReplyClient, QQReplyError

MESSAGE = "我决定从下周开始，每周六早晨去青松公园练习羽毛球。"
QUERY = "我每周六早晨去青松公园练习什么运动？"
REQUEST = "synthetic-preflight"


class CheckFailed(Exception):
    """Only constructed with fixed diagnostic labels."""


def _category(exc):
    if isinstance(exc, CheckFailed):
        return exc.args[0]
    if isinstance(exc, QQReplyError):
        return "qq_" + exc.code
    if isinstance(exc, ModelError) and (match := re.match(r"HTTP ([1-5][0-9]{2}) ", str(exc))):
        return "http_" + match[1]
    return type(exc).__name__


class Checks:
    def __init__(self, output):
        self.output = output
        self.failed = 0

    def report(self, **fields):
        print(json.dumps(fields, separators=(",", ":")), file=self.output, flush=True)

    @contextmanager
    def step(self, name):
        started = time.monotonic()
        fields = {}
        try:
            yield fields
        except Exception as exc:  # noqa: BLE001 - isolate checks and redact provider diagnostics
            self.failed += 1
            fields = {"error": _category(exc)}
        self.report(
            step=name,
            ok="error" not in fields,
            ms=round(1000 * (time.monotonic() - started)),
            **fields,
        )


def _gateway():
    directory = Path(os.environ["CREDENTIALS_DIRECTORY"])
    if not directory.is_absolute():
        raise CheckFailed("credential_directory")
    bot = Bot(**json.loads((directory / "qq.json").read_text(encoding="utf-8-sig")))
    with QQReplyClient(bot.app_id, bot.secret, bot.owner) as client:
        if not all(client.gateway()):
            raise CheckFailed("empty_gateway")
    if not bot.enabled:
        raise CheckFailed("qq_disabled")


def _wait_summary(chat):
    deadline = time.monotonic() + 135
    while time.monotonic() < deadline:
        turn = chat.store.by_request(REQUEST)
        if turn["summary_status"] == "done":
            if not turn["summary"] or turn["quote"] != MESSAGE or not turn["memory_id"]:
                raise CheckFailed("summary_evidence")
            return turn
        if turn["summary_status"] == "skipped":
            raise CheckFailed("summary_skipped")
        if turn["summary_status"] not in ("pending", "processing"):
            raise CheckFailed("summary_failed")
        if not chat.worker.is_alive():
            raise CheckFailed("worker_stopped")
        time.sleep(0.2)
    raise CheckFailed("summary_timeout")


def _vectors(memory, record):
    with memory._db() as db:
        rows = db.execute(
            "SELECT model, length(embedding) AS size FROM chunks WHERE record_id=?", (record,)
        ).fetchall()
    if not rows or any(r["model"] != LocalEncoder.name or r["size"] != 512 * 4 for r in rows):
        raise CheckFailed("invalid_embedding")
    hits = memory.search(QUERY)
    if not any(
        h["id"] == record and h["semantic_score"] is not None and math.isfinite(h["semantic_score"])
        for h in hits
    ):
        raise CheckFailed("no_vector_score")
    return len(rows)


def _run(checks, stack):
    with checks.step("qq_gateway"):
        _gateway()
    encoder = None
    with checks.step("bge_load") as result:
        candidate = LocalEncoder()
        if candidate.encode([MESSAGE]).shape != (1, 512):
            raise CheckFailed("invalid_dimensions")
        encoder = candidate
        result["dimensions"] = 512

    local = Model("", "")
    with checks.step("qwen_load"):
        candidate = stack.enter_context(local_chat())
        if not candidate.status()["ready"] or candidate.process is None or candidate.name != NAME:
            raise CheckFailed("managed_model_not_ready")
        local = candidate

    private = stack.enter_context(tempfile.TemporaryDirectory(prefix="everything-check-"))
    memory = Memory(Path(private) / "synthetic.sqlite3", encoder=encoder)
    go = GoChat()
    chat = Chat(memory, go, summary_model=local)
    if local.process is not None:
        chat.start()
        stack.callback(chat.close)
    with checks.step("go_chat") as result:
        if not go.status()["ready"]:
            raise CheckFailed("go_credential")
        turn = chat.send(MESSAGE, REQUEST)
        if not turn["assistant"].strip() or go.last_billing not in ("go", "go-plus"):
            raise CheckFailed("unconfirmed_reply")
        result.update(reply_chars=len(turn["assistant"]), subscription=True)

    if local.process is None:
        return
    saved = None
    with checks.step("background_summary") as result:
        # A failed Go request must not prevent isolated local diagnosis or trigger a second request.
        standalone = chat.store.by_request(REQUEST) is None
        if standalone:
            chat.ingest(MESSAGE, REQUEST)
        saved = _wait_summary(chat)
        result.update(standalone=standalone, summary_chars=len(saved["summary"]), records=memory.count())
    if saved is None:
        return
    record = saved["memory_id"]
    with checks.step("bge_index") as result:
        result["vectors"] = _vectors(memory, record)
    with checks.step("rag_recall") as result:
        evidence, versions = recall(memory, QUERY)
        if record not in versions or not any(
            item["编号"] == record and item["内容"] == MESSAGE for item in evidence
        ):
            raise CheckFailed("missing_source_quote")
        result["hits"] = len(evidence)


def main():
    checks = Checks(sys.stdout)
    if os.getenv("EVERYTHING_VPS") != "1":
        checks.report(step="preflight", ok=False, error="vps_only")
        return 2
    # Do not read an operator's prompt or use an unrelated model endpoint.
    os.environ.pop("EVERYTHING_DAILY_PROMPT_FILE", None)
    os.environ.pop("EVERYTHING_CHAT_URL", None)
    started = time.monotonic()
    try:
        with (
            open(os.devnull, "w") as sink,
            redirect_stdout(sink),
            redirect_stderr(sink),
            ExitStack() as stack,
        ):
            _run(checks, stack)
    except Exception as exc:  # noqa: BLE001 - never emit paths, request data or a traceback
        checks.failed += 1
        checks.report(step="runtime", ok=False, error=_category(exc))
    checks.report(
        step="preflight",
        ok=not checks.failed,
        failures=checks.failed,
        ms=round(1000 * (time.monotonic() - started)),
    )
    return int(bool(checks.failed))


if __name__ == "__main__":
    raise SystemExit(main())
