"""Local QQNT bridge. Passive intake and opt-in replies use separate code paths."""

import asyncio
import hashlib
import hmac
import http.client
import json
import os
import re
import runpy
import secrets
import socket
import stat
import struct
import tempfile
import time
from collections import OrderedDict
from contextlib import closing
from pathlib import Path

HERE = Path(__file__).resolve().parent
projection = HERE / "qq_group_bridge.py"
if not projection.exists() and HERE.name == "server-qq":  # source checkout
    projection = HERE.parents[1] / "everything" / "qq_group_bridge.py"
_projection = runpy.run_path(str(projection))
normalize_native = _projection["normalize_native"]

STORAGE = Path("/var/lib/eqqbridge")
RUNTIME = Path("/run/eqqbridge")
WEB_SOCKET = "/run/everything-ui/web.sock"
WEB_PATH = "/api/longhun/ingest"
UID = re.compile(r"u_[A-Za-z0-9_-]{4,100}")
MAX_LINE = 16_384
HISTORY_LIMIT = 512_000
CAPACITY = 192
STALE = 35
RETRY = (0, 1, 3)
CHAT_SETTINGS = Path("/etc/everything-secondary/bridge.json")
NUMBER = re.compile(r"[1-9][0-9]{4,13}")


def chat_settings():
    try:
        cfg = json.loads(CHAT_SETTINGS.read_bytes())
        key = bytes.fromhex(cfg["key"])
        if (
            len(key) == 32
            and NUMBER.fullmatch(cfg["owner"])
            and isinstance(cfg["groups"], list)
            and len(cfg["groups"]) <= 100
            and all(NUMBER.fullmatch(g) for g in cfg["groups"])
        ):
            return key, cfg["owner"], set(cfg["groups"])
    except (OSError, TypeError, ValueError, KeyError):
        pass
    return None


def _write(path, data, *, once=False):
    """Publish a complete, private file. Never replace a pinned secret or account."""
    name = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
            name = Path(temp.name)
            os.chmod(name, 0o600)
            temp.write(data)
            temp.flush()
            if once:
                os.fsync(temp.fileno())
        if once:
            os.link(name, path)
        else:
            os.replace(name, path)
    finally:
        if name is not None:
            name.unlink(missing_ok=True)
    if once and os.name == "posix":
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _read_private(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or info.st_size > 64
        or (os.name == "posix" and (info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600))
    ):
        raise ValueError("Unsafe state file")
    return path.read_bytes()


def _credentials(storage):
    pin = _read_private(storage / "account")
    key = _read_private(storage / "key")
    if key is None and pin is None:
        key = secrets.token_bytes(32)
        _write(storage / "key", key, once=True)
    if not key or len(key) != 32 or (pin is not None and not re.fullmatch(rb"[a-f0-9]{64}", pin)):
        raise ValueError("Invalid bridge state")
    return key, pin


class _Everything(http.client.HTTPConnection):
    """The HTTP implementation can only open this Unix socket."""

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(WEB_SOCKET)


def post(payload):
    """Return a bounded classification. Do not forward provider bodies or errors."""
    try:
        with closing(_Everything("127.0.0.1", 18428, timeout=8)) as conn:
            conn.request(
                "POST",
                WEB_PATH,
                json.dumps(payload, ensure_ascii=False).encode(),
                {
                    "Content-Type": "application/json",
                    "Connection": "close",
                },
            )
            response = conn.getresponse()
            if response.status in (408, 425, 429) or 500 <= response.status < 600:
                return "retry", False
            if response.status != 200:
                return "rejected", False
            body = response.read(4097)
            if len(body) > 4096:
                return "retry", False
            data = json.loads(body, object_pairs_hook=_unique)
            if (
                isinstance(data, dict)
                and type(data.get("id")) is int
                and data["id"] > 0
                and data.get("status") in ("pending", "processing", "done", "skipped", "failed")
                and type(data.get("duplicate")) is bool
            ):
                pending = response.getheader("X-Everything-Replica") == "pending"
                return ("duplicate" if data["duplicate"] else "accepted"), pending
    except (http.client.HTTPException, OSError, ValueError, RecursionError):
        pass
    return "retry", False


def _unique(pairs):
    doc = {}
    for k, v in pairs:
        if k in doc:
            raise ValueError("Duplicate field")
        doc[k] = v
    return doc


def _signed(data, key, *, history=False, delivery=False):
    """A bounded request to the fixed private Unix socket. No QQ routing information."""
    stamp = str(int(time.time()))
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
    signature = hmac.digest(key, stamp.encode() + b"\n" + payload, "sha256").hex()
    resource = "history" if history else "delivery" if delivery else "chat"
    timeout = 18 if history else 3 if delivery else 104
    with closing(_Everything("127.0.0.1", 18428, timeout=timeout)) as conn:
        conn.request(
            "POST",
            "/api/secondary/" + resource,
            payload,
            {
                "Content-Type": "application/json",
                "Connection": "close",
                "X-Eqq-Time": stamp,
                "X-Eqq-Signature": signature,
            },
        )
        response = conn.getresponse()
        if response.status != 200 or (
            history and response.getheader("X-Everything-Replica") == "pending"
        ):
            return ""
        limit = 65536 if history else 16384
        raw = response.read(limit + 1)
        if len(raw) > limit:
            return ""
        result = json.loads(raw, object_pairs_hook=_unique)
        if history or delivery:
            return result
        ticket = response.getheader("X-Eqq-Delivery")
    # Older services and guest replies have no ticket. An owner answer from
    # an upgraded service requires a fresh check before handing it to QQNT.
    if ticket is not None:
        if data.get("mode") != "candidate" or not re.fullmatch("[0-9a-f]{64}", ticket):
            return ""
        check = {name: data[name] for name in ("account", "peer", "event_id")}
        check["delivery"] = ticket
        verdict = _signed(check, key, delivery=True)
        if not isinstance(verdict, dict) or verdict.get("current") is not True:
            return ""
    return result


def _page(data, key):
    return _signed(data, key, history=True)


def generate(data, key):
    """One authenticated request. Never retry a chat or forward server errors."""
    result = _signed(data, key)
    if isinstance(result, dict) and result.keys() == {"reply"} and isinstance(result["reply"], str):
        reply = result["reply"]
        if reply.strip() and len(reply.encode("utf-16-le")) <= 3000:
            return reply
    return ""


def _reply(status):
    return {"ok": status in ("ready", "loaded", "login", "queued", "duplicate"), "status": status}


class Bridge:
    """One event loop owns the binding, counters, queues and replay cache."""

    def __init__(self, storage=STORAGE, runtime=RUNTIME, *, clock=time.time, deliver=post):
        self.key, self.pin = _credentials(storage)
        self.storage = storage
        self.status_path = runtime / "status.json"
        self.clock, self.deliver = clock, deliver
        self.state = "offline"
        self.since = self.seen_at = self.last_accepted_at = self.generation = 0
        self.counts = dict.fromkeys(
            ("accepted", "duplicate", "rejected", "failed", "pending", "replica_pending"), 0
        )
        self.connections = 0
        self.queues = [asyncio.Queue() for _ in range(4)]
        self.recent = OrderedDict()
        self.latest = OrderedDict()
        self.chats = OrderedDict()
        self.chat_config = chat_settings()
        self.archive = runpy.run_path(str(HERE / "history_bridge.py"))["History"](
            self, _projection, _page, _write
        )
        self.generating = 0
        self.counts.update(
            chat_requests=0, chat_candidates=0, chat_group=0, chat_answers=0, chat_failed=0
        )

    def chat_event(self, event, now):
        if (
            self.state != "ready"
            or not self.chat_config
            or not isinstance(event, dict)
            or not self._matches(event.get("account"))
            or type(event.get("time")) is not int
            or not max(self.since - 3, now - 60) <= event["time"] <= now + 3
        ):
            return None
        _, owner, groups = self.chat_config
        common = {"account", "speaker", "text", "group", "event_id", "time"}
        if event.keys() == common | {"mention"} and event["mention"] is True:
            payload = normalize_native(
                {k: event[k] for k in common},
                account_id=event["account"],
                key=self.key,
                allowed_groups=groups,
                now=now,
            )
            if payload:
                return {
                    "account": payload["account"],
                    "event_id": payload["event_id"],
                    "peer": payload["group"],
                    "text": payload["text"],
                    "mode": "group",
                }
        elif event.keys() == common | {"direct", "uin"} and event["direct"] is True:
            account, speaker, mid, uin = (event[k] for k in ("account", "speaker", "event_id", "uin"))
            if (
                event["group"] != ""
                or not isinstance(speaker, str)
                or not UID.fullmatch(speaker)
                or speaker == account
                or not isinstance(uin, str)
                or (uin and not NUMBER.fullmatch(uin))
                or not isinstance(mid, str)
                or not re.fullmatch(r"[1-9][0-9]{0,21}", mid)
            ):
                return None
            text = _projection["_clean"](event["text"])
            if not text:
                return None

            def opaque(*parts):
                return hmac.digest(
                    self.key, "\0".join(("eqq:direct:v1", account, *parts)).encode(), "sha256"
                ).hex()

            return {
                "account": opaque("account"),
                "peer": opaque("peer", speaker),
                "event_id": opaque("event", speaker, mid),
                "text": text,
                "mode": "candidate" if uin == owner else "friend",
            }
        return None

    async def chat(self, doc):
        empty = {"ok": False, "status": "withheld"}
        now = self.clock()
        self.expire(now)
        if doc.keys() != {"kind", "event"} or self.generating >= 5:
            return empty
        event = doc["event"]
        data = self.chat_event(event, now)
        if not data:
            return empty
        while self.chats and (len(self.chats) >= 2048 or next(iter(self.chats.values())) < now - 120):
            self.chats.popitem(last=False)
        if data["event_id"] in self.chats:
            return empty
        self.chats[data["event_id"]] = now
        self.counts["chat_requests"] += 1
        self.counts["chat_candidates"] += int(data["mode"] == "candidate")
        self.counts["chat_group"] += int(data["mode"] == "group")
        generation = self.generation
        self.generating += 1
        try:
            answer = await asyncio.to_thread(generate, data, self.chat_config[0])
            now = self.clock()
            self.expire(now)
            if (
                answer
                and self.generation == generation
                and self.state == "ready"
                and now - event["time"] <= 115
                and self._matches(event["account"])
            ):
                self.counts["chat_answers"] += 1
                return {"ok": True, "status": "reply", "event_id": event["event_id"], "reply": answer}
        except (http.client.HTTPException, OSError, ValueError, RecursionError):
            pass
        finally:
            self.generating -= 1
        self.counts["chat_failed"] += 1
        return empty

    def _set(self, state, now):
        if state != self.state:
            self.generation += 1
            self.state, self.since = state, int(now)

    def expire(self, now):
        if not 0 <= now - self.seen_at <= STALE:
            self._set("offline", now)

    def publish(self):
        self.expire(self.clock())
        data = dict(
            self.counts,
            state=self.state,
            state_since=self.since,
            seen_at=self.seen_at,
            last_accepted_at=self.last_accepted_at,
            pinned=self.pin is not None,
        )
        _write(self.status_path, json.dumps(data, separators=(",", ":")).encode())

    def _identity(self, uid):
        if not isinstance(uid, str) or not UID.fullmatch(uid):
            return None
        return (
            hmac.digest(self.key, b"everything:qq-native:pin:v1\0" + uid.encode("ascii"), "sha256")
            .hex()
            .encode()
        )

    def _matches(self, uid):
        return self.pin is not None and hmac.compare_digest(self.pin, self._identity(uid) or b"")

    def _state(self, doc, now):
        client, uid = doc.get("client"), doc.get("uid")
        if (
            doc.keys() != {"kind", "client", "uid"}
            or client not in ("ready", "login", "loaded")
            or (uid is not None and (not isinstance(uid, str) or not UID.fullmatch(uid)))
            or (client == "ready" and uid is None)
        ):
            self._set("offline", now)
            return self.reject()
        if client == "ready":
            if self.pin is None:
                pin = self._identity(uid)
                _write(self.storage / "account", pin, once=True)
                self.pin = pin
            if not self._matches(uid):
                client = "mismatch"
                self.counts["rejected"] += 1
        self.seen_at = int(now)
        self._set(client, now)
        self.publish()
        return _reply(client)

    def reject(self):
        self.counts["rejected"] += 1
        return _reply("rejected")

    def receive(self, doc):
        now = self.clock()
        self.expire(now)
        if not isinstance(doc, dict):
            return self.reject()
        if doc.get("kind") == "state":
            return self._state(doc, now)
        event = doc.get("event")
        if (
            doc.keys() != {"kind", "event"}
            or doc.get("kind") != "message"
            or self.state != "ready"
            or not isinstance(event, dict)
            or not self._matches(event.get("account"))
        ):
            return self.reject()
        payload = normalize_native(
            event, account_id=event["account"], key=self.key, allowed_groups=None, now=now
        )
        if not payload or event["time"] < self.since - 3:
            return self.reject()
        mid, scope = payload["event_id"], payload["speaker"]
        fingerprint = hashlib.sha256(payload["text"].encode()).digest()
        for cache in (self.recent, self.latest):
            while cache and (len(cache) > 4096 or next(iter(cache.values()))[0] < now - 90):
                cache.popitem(last=False)
        if mid in self.recent:
            if self.recent[mid][1] != fingerprint or self.recent[mid][2] == "rejected":
                return self.reject()
            self.counts["duplicate"] += 1
            return _reply("duplicate")
        if scope in self.latest and event["time"] < self.latest[scope][1]:
            return self.reject()
        if self.counts["pending"] >= CAPACITY:
            self.counts["failed"] += 1
            return _reply("busy")
        self.latest[scope] = (now, event["time"])
        self.latest.move_to_end(scope)
        self.recent[mid] = (now, fingerprint, "pending")
        # One speaker always uses a single FIFO worker. Other speakers can proceed during retries.
        queue = self.queues[int(scope[:2], 16) % len(self.queues)]
        queue.put_nowait((self.generation, event["time"], payload))
        self.counts["pending"] += 1
        return _reply("queued")

    async def _send(self, generation, stamp, payload):
        for delay in RETRY:
            if delay:
                await asyncio.sleep(delay)
            now = self.clock()
            self.expire(now)
            if (
                generation != self.generation
                or self.state != "ready"
                or not now - 60 <= stamp <= now + 3
            ):
                return "rejected"
            result, pending = await asyncio.to_thread(self.deliver, payload)
            if result in ("accepted", "duplicate", "rejected"):
                if result == "accepted":
                    self.last_accepted_at = int(self.clock())
                if pending:
                    self.counts["replica_pending"] += 1
                return result
        return "failed"

    async def worker(self, queue):
        while True:
            job = await queue.get()
            result = "failed"
            try:
                result = await self._send(*job)
            except Exception:  # noqa: BLE001 - aggregate counts only, no payloads or upstream diagnostics.
                result = "failed"
            finally:
                mid = job[2]["event_id"]
                if result == "failed":
                    self.recent.pop(mid, None)
                elif mid in self.recent:
                    self.recent[mid] = (*self.recent[mid][:2], result)
                self.counts[result] += 1
                self.counts["pending"] -= 1
                queue.task_done()
                del job

    async def report(self):
        while True:
            self.publish()
            await asyncio.sleep(1)


def peer_allowed(writer, uid):
    sock = writer.get_extra_info("socket")
    _, actual, _ = struct.unpack(
        "3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    )
    return actual == uid


async def handle(reader, writer, bridge, client_uid):
    bridge.connections += 1
    try:
        if bridge.connections > 64 or not peer_allowed(writer, client_uid):
            return
        try:
            line = await asyncio.wait_for(reader.readuntil(b"\n"), timeout=2)
            if len(line) > HISTORY_LIMIT:
                raise ValueError
            doc = json.loads(line.decode("utf-8"), object_pairs_hook=_unique)
            if isinstance(doc, dict) and doc.get("kind") == "history":
                try:
                    reply = await bridge.archive.handle(doc)
                except Exception:  # noqa: BLE001 - do not log page contents, native IDs or provider errors.
                    reply = {"ok": False, "status": "history_retry"}
            elif len(line) > MAX_LINE:
                raise ValueError
            elif isinstance(doc, dict) and doc.get("kind") == "chat":
                reply = await bridge.chat(doc)
            else:
                reply = bridge.receive(doc)
        except (
            ValueError,
            RecursionError,
            asyncio.LimitOverrunError,
            asyncio.IncompleteReadError,
            TimeoutError,
        ):
            reply = bridge.reject()
        writer.write(json.dumps(reply, separators=(",", ":")).encode() + b"\n")
        await asyncio.wait_for(writer.drain(), timeout=2)
    except (OSError, TimeoutError, AttributeError, struct.error):
        pass
    finally:
        bridge.connections -= 1
        writer.close()


async def serve():
    import grp
    import pwd

    if os.geteuid() != pwd.getpwnam("eqqbridge").pw_uid:
        raise PermissionError("Incorrect bridge user")
    uid = pwd.getpwnam("eqqclient").pw_uid
    gid = grp.getgrnam("eqqreceive").gr_gid
    os.umask(0o077)
    for path in (STORAGE, RUNTIME):
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise PermissionError("Unsafe bridge directory")
    if RUNTIME.stat().st_gid != gid or uid == os.geteuid():
        raise PermissionError("Invalid bridge permissions")
    bridge = Bridge()
    bridge.publish()
    path = RUNTIME / "in.sock"
    server = await asyncio.start_unix_server(
        lambda reader, writer: handle(reader, writer, bridge, uid),
        path=path,
        start_serving=False,
        limit=HISTORY_LIMIT,
        backlog=64,
    )
    async with server:
        os.chown(path, -1, gid)
        os.chmod(path, 0o660)
        async with asyncio.TaskGroup() as tasks:
            for queue in bridge.queues:
                tasks.create_task(bridge.worker(queue))
            tasks.create_task(bridge.report())
            tasks.create_task(server.serve_forever())


if __name__ == "__main__":
    asyncio.run(serve())
