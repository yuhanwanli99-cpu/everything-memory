"""Private resume cursors for group history. The client never receives an outbound address."""

import asyncio
import json
import os
import re
import stat
from pathlib import Path

_COUNT_KEYS = ("pages", "scanned", "accepted", "duplicate", "filtered", "conflict", "forgotten")
_GROUP = re.compile("[1-9][0-9]{4,13}")
_CURSOR = re.compile("(?:0|[1-9][0-9]{0,21})")
_BASE = {"kind", "action", "account"}
_SKIPPED = {"ok": False, "status": "history_retry"}


def _state(path):
    try:
        info = path.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_size > 4_000_000
            or os.name == "posix"
            and (info.st_uid != os.geteuid() or info.st_mode & 0o077)
        ):
            return {}
        return json.loads(path.read_bytes())
    except (OSError, ValueError, RecursionError):
        return {}


def _job():
    return {"cursor": "0", "status": "running", **dict.fromkeys(_COUNT_KEYS, 0)}


class History:
    """Advance native cursors only after durable intake; all pages can be replayed."""

    def __init__(self, bridge, projection, post, write):
        self.bridge = bridge
        self.scope = projection["native_scope"]
        self.project = projection["normalize_history"]
        self.post = post
        self.path = Path(bridge.storage) / "history.json"
        self.write = write
        self.data = {}
        self.lock = asyncio.Lock()
        self.last_report = None
        self.last_at = 0

    def _snapshot(self, error=False):
        jobs = list(self.data.get("jobs", {}).values())
        counts = {key: sum(job[key] for job in jobs) for key in _COUNT_KEYS}
        finished, paused, errors = (
            sum(job["status"] == s for job in jobs) for s in ("complete", "paused", "error")
        )
        if error:
            phase = "error"
        elif len(jobs) > finished + paused + errors:
            phase = "running"
        else:
            phase = "partial" if errors or paused else "complete"
        return {
            **counts,
            "groups": len(jobs),
            "finished": finished,
            "paused": paused,
            "errors": errors,
            "phase": phase,
        }

    def _save(self):
        self.write(self.path, json.dumps(self.data, separators=(",", ":")).encode())

    async def _call(self, data):
        reply = await asyncio.to_thread(self.post, data, self.bridge.chat_config[0])
        if (
            not isinstance(reply, dict)
            or reply.get("ok") is not True
            or type(reply.get("run_id")) is not int
        ):
            raise ValueError("History handoff failed")
        return reply

    async def _report(self, *, error=False, force=False):
        snap = self._snapshot(error)
        now = self.bridge.clock()
        if not force and (snap == self.last_report or now - self.last_at < 9):
            return
        await self._call({"mode": "report", "run_id": self.data["run_id"], "progress": snap})
        self.last_report = snap
        self.last_at = now

    def _active(self, account, gen):
        bridge = self.bridge
        bridge.expire(bridge.clock())
        return bridge.generation == gen and bridge.state == "ready" and bridge._matches(account)

    async def handle(self, doc):
        if (
            self.lock.locked()
            or not self.bridge.chat_config
            or not isinstance(doc, dict)
            or doc.get("kind") != "history"
            or not self._active(doc.get("account"), self.bridge.generation)
        ):
            return _SKIPPED
        async with self.lock:
            gen = self.bridge.generation
            account = doc["account"]
            result = await self._handle(doc, account, gen)
            if not self._active(account, gen):
                return _SKIPPED
            return result

    async def _handle(self, doc, account, gen):
        action = doc.get("action")
        key = self.bridge.key
        scope = self.scope(key, account)
        ack = {"ok": True, "status": "history"}
        if action in ("poll", "unavailable") and doc.keys() == _BASE:
            info = await self._call({"mode": "poll"})
            if action == "unavailable" and info["enabled"]:
                if not self.data:
                    self.data = _state(self.path)
                if not self.data or self.data["run_id"] != info["run_id"]:
                    self.data = {"run_id": info["run_id"], "account": scope, "jobs": {}}
                await self._report(error=True, force=True)
            return {**ack, "enabled": info["enabled"], "run_id": info["run_id"]}
        if action == "begin" and doc.keys() == _BASE | {"groups"}:
            groups = doc["groups"]
            if (
                not isinstance(groups, list)
                or len(groups) > 3000
                or not all(isinstance(g, str) and _GROUP.fullmatch(g) for g in groups)
                or len(groups) != len(set(groups))
            ):
                return _SKIPPED
            ids = [self.scope(key, account, g) for g in groups]
            info = await self._call({"mode": "plan", "account": scope, "groups": ids})
            if not info["enabled"] or not self._active(account, gen):
                return {**ack, "enabled": False}
            run = info["run_id"]
            old = _state(self.path)
            previous = (
                old.get("jobs", {}) if old.get("account") == scope and old.get("run_id") == run else {}
            )
            jobs = {}
            blocked = set(info["blocked"])
            tasks = []
            for i, ident in enumerate(ids):
                job = previous.get(ident) or _job()
                if i in blocked:
                    job["status"] = "paused"
                elif job["status"] != "complete":
                    job["status"] = "running"
                    tasks.append([i, job["cursor"]])
                jobs[ident] = job
            self.data = {"account": scope, "run_id": run, "jobs": jobs}
            self._save()
            await self._report(force=True)
            return {**ack, "enabled": True, "run_id": run, "jobs": tasks}
        if (
            not self.data
            or self.data["account"] != scope
            or doc.get("run_id") != self.data["run_id"]
            or type(doc.get("run_id")) is not int
            or not isinstance(doc.get("group"), str)
            or not _GROUP.fullmatch(doc["group"])
        ):
            return _SKIPPED
        group = doc["group"]
        opaque = self.scope(key, account, group)
        job = self.data["jobs"].get(opaque)
        if not job or job["status"] != "running" or job["cursor"] != doc.get("before"):
            return _SKIPPED
        required = _BASE | {"group", "run_id", "before"}
        if action == "error" and doc.keys() == required:
            job["status"] = "error"
            self._save()
            await self._report(force=True)
            return ack
        if action != "page" or doc.keys() != required | {"items", "done", "cursor", "scanned"}:
            return _SKIPPED
        items, done, after, scanned = (doc[k] for k in ("items", "done", "cursor", "scanned"))
        if (
            type(done) is not bool
            or not isinstance(items, list)
            or type(scanned) is not int
            or not len(items) <= scanned <= 100
            or (done and after is not None)
            or (
                not done
                and (
                    not isinstance(after, str)
                    or not _CURSOR.fullmatch(after)
                    or after in ("0", job["cursor"])
                    or scanned == 0
                )
            )
        ):
            return _SKIPPED
        now = self.bridge.clock()
        clean = []
        for event in items:
            if (
                not isinstance(event, dict)
                or event.get("account") != account
                or event.get("group") != group
                or "direct" in event
                or "mention" in event
            ):
                return _SKIPPED
            projected = self.project(event, account_id=account, group=group, key=key, now=now)
            if projected:
                clean.append(projected)
        receipt = await self._call(
            {
                "mode": "page",
                "run_id": self.data["run_id"],
                "data": {"account": scope, "group": opaque, "items": clean, "done": done},
            }
        )
        if not self._active(account, gen):
            return _SKIPPED
        if receipt.get("stopped"):
            return {**ack, "stop": True}
        if receipt["paused"]:
            job["status"] = "paused"
        else:
            if not all(
                type(receipt[k]) is int and 0 <= receipt[k] <= len(clean) for k in _COUNT_KEYS[2:]
            ):
                return _SKIPPED
            if sum(receipt[k] for k in _COUNT_KEYS[2:]) != len(clean):
                return _SKIPPED
            job["status"] = "complete" if done else "running"
            job["cursor"] = after or job["cursor"]
            job["pages"] += int(scanned > 0)
            job["scanned"] += scanned
            job["filtered"] += scanned - len(clean)
            for k in _COUNT_KEYS[2:]:
                job[k] += receipt[k]
        self._save()
        await self._report(force=done or receipt["paused"] or job["pages"] == 1)
        return {**ack, "paused": receipt["paused"]}
