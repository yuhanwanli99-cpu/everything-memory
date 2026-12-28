"""Linux-only rehearsal with synthetic inbox, isolated DB and actual local Qwen.

Run under the application user. No live login state, QQ process, personal DB,
production socket or cloud chat is used.
"""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import uvicorn

sys.path.insert(0, "/opt/everything")
sys.path.insert(0, "/opt/everything-qq/bridge")

import bridge

from everything import group_summary, local_model, longterm, secondary_auth, topic_store, topics
from everything.generator import Model
from everything.memory import Memory
from everything.webapp import create_app

SIMULATE = """
const {extract} = require('/opt/everything-qq/profile/plugins/everything_inbox/receiver.cjs');
const now=Math.floor(Date.now()/1000), uid='u_MockReader';
const record={chatType:2, senderUid:'u_MockGuest', peerUid:'1234567',msgTime:now,msgId:'7890123456789012345',
  elements:[{elementType:1,textElement:{content:'大家早上好。青禾读书会周六上午九点在图书馆北门集合。拜拜！',atType:0}}]};
const frame={cmdName:'nodeIKernelMsgListener/onRecvMsg',payload:{msgList:[record,{...record,chatType:1,msgId:'1234'},
{...record,senderUid:uid,msgId:'1235'}]}};
console.log(JSON.stringify(extract(frame,uid,now)));
"""


async def send(path, data):
    reader, writer = await asyncio.open_unix_connection(str(path))
    try:
        writer.write(json.dumps(data).encode() + b"\n")
        await writer.drain()
        return json.loads(await asyncio.wait_for(reader.readline(), 5))
    finally:
        writer.close()
        await writer.wait_closed()


async def rehearse(path):
    assert os.getuid() != 0 and path.is_relative_to(Path(tempfile.gettempdir()))
    memory = Memory(path / "qa.sqlite3")
    fake_url = path / "web.sock"
    bridge.WEB_SOCKET = str(fake_url)
    empty = Model("", "")
    # Avoid either service's real settings even when rehearsing on the active node.
    secondary_auth._CONFIG = path / "app.json"
    bridge.CHAT_SETTINGS = path / "bridge.json"
    key = os.urandom(32).hex()
    secondary_auth._CONFIG.write_text(json.dumps({"key": key, "owner_tail": "3456", "groups": 1}))
    bridge.CHAT_SETTINGS.write_text(json.dumps({"key": key, "owner": "123456", "groups": ["1234567"]}))

    class Fictional:
        name = "offline"
        local = False

        @staticmethod
        def status():
            return {"ready": True, "local": False}

        @staticmethod
        def complete(messages, **opts):
            assert len(messages) == 2 and "读书会" not in str(messages)
            return "离线合成回答"

    cfg = uvicorn.Config(
        create_app(memory, model=Fictional(), summary_model=empty),
        uds=str(fake_url),
        lifespan="off",
        log_level="error",
        access_log=False,
    )
    server = uvicorn.Server(cfg)
    api = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(8):
            while not server.started:
                if api.done():
                    raise RuntimeError("Failed to start mock Everything")
                await asyncio.sleep(0.05)
        auth = path / "state"
        auth.mkdir(mode=0o700)
        local = bridge.Bridge(storage=auth, runtime=path)
        ingress = path / "test-in.sock"
        listener = await asyncio.start_unix_server(
            lambda r, w: bridge.handle(r, w, local, os.getuid()),
            path=ingress,
            limit=bridge.HISTORY_LIMIT,
        )
        async with listener:
            tasks = [asyncio.create_task(local.worker(q)) for q in local.queues]
            try:
                items = json.loads(
                    await asyncio.to_thread(
                        subprocess.check_output,
                        ["/usr/local/bin/node", "-e", SIMULATE],
                        cwd=path,
                        timeout=6,
                    )
                )
                assert len(items) == 1
                state = await send(ingress, {"kind": "state", "uid": "u_MockReader", "client": "ready"})
                assert state["ok"]
                result = await send(ingress, {"kind": "message", "event": items[0]})
                assert result["status"] == "queued"
                for q in local.queues:
                    await asyncio.wait_for(q.join(), 12)
                assert local.counts["accepted"] == 1, local.counts
                repeat = await send(ingress, {"kind": "message", "event": items[0]})
                assert repeat["status"] == "duplicate"
                assert group_summary.stats(memory)["pending"] == 1
                source = items[0]
                archive = {"kind": "history", "account": source["account"]}
                roster = await send(
                    ingress, {**archive, "action": "begin", "groups": [source["group"], "3456789"]}
                )
                assert roster["jobs"] == [[0, "0"], [1, "0"]]
                replay = {
                    **archive,
                    "action": "page",
                    "group": source["group"],
                    "run_id": 1,
                    "before": "0",
                    "items": [source],
                    "cursor": None,
                    "done": True,
                    "scanned": 1,
                }
                assert (await send(ingress, replay))["ok"]
                # Larger than the live intake limit. Old text must not generate a single reply.
                old = [
                    {
                        **source,
                        "event_id": str(111 + i),
                        "time": 1600000000 + i * 7200,
                        "group": "3456789",
                        "text": "节气活动安排。" * 55,
                    }
                    for i in range(20)
                ]
                assert (
                    await send(
                        ingress, {**replay, "group": "3456789", "items": old, "scanned": len(old)}
                    )
                )["ok"]
                assert local.counts["chat_requests"] == 0
                from everything import history_sync

                progress = history_sync.overview(memory)
                assert (
                    progress["accepted"] == len(old)
                    and progress["duplicate"] == 1
                    and progress["phase"] == "complete"
                )
                print("Historical delivery + live replay + independent chat path OK", flush=True)
                for i, s in enumerate(["我来负责读书会的场地。", "我负责读书会的海报。"]):
                    fresh = {
                        **source,
                        "group": "5678123",
                        "event_id": str(24 + i),
                        "speaker": "u_Guest" + str(i),
                        "text": s,
                    }
                    assert (await send(ingress, {"kind": "message", "event": fresh}))["ok"]
                    for q in local.queues:
                        await asyncio.wait_for(q.join(), 8)
                assert not (await send(ingress, {"kind": "chat", "event": {**fresh, "mention": True}}))[
                    "ok"
                ]
                ask = {**source, "event_id": "91234", "text": "推荐一本短篇小说", "mention": True}
                assert (await send(ingress, {"kind": "chat", "event": ask}))["reply"] == "离线合成回答"
                assert not (await send(ingress, {"kind": "chat", "event": ask}))["ok"]
                friend = {
                    **source,
                    "group": "",
                    "event_id": "76543",
                    "text": "今天吃什么",
                    "direct": True,
                    "uin": "123456",
                }
                assert (await send(ingress, {"kind": "chat", "event": friend}))[
                    "reply"
                ] == "离线合成回答"
                assert (
                    secondary_auth.status(memory)["pending"]
                    and not secondary_auth.status(memory)["paired"]
                )
                with memory._db() as db:
                    assert not db.execute("SELECT 1 FROM chat_turns").fetchone()
                print(
                    "Signed socket, designated group, private guest and no owner promotion OK",
                    flush=True,
                )
            finally:
                for t in tasks:
                    t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        print("Linux receiver, account filter, Unix sockets and dedup OK", flush=True)
    finally:
        server.should_exit = True
        await api
    local_model._cpu_threads = lambda: 2
    with local_model.local_chat() as model:
        assert model.status()["ready"]
        assert group_summary.work_once(memory, model)
        assert topic_store.flush(memory)["queued"] == 1
        assert topic_store.work_once(memory, model)
        notes = topics.search(memory, "读书会")
        assert {row["kind"] for row in notes} == {"topic", "relation"}
        assert all(len(topics.evidence(memory, row["id"])["sources"]) == 2 for row in notes)
    result = longterm.overview(memory)
    assert not result["personal"] and not result["persona"]
    social = result["social"]
    assert len(social) == 1 and social[0]["text"] == "青禾读书会周六上午九点在图书馆北门集合。"
    match = {key: social[0][key] for key in ("account", "group", "speaker")}
    assert longterm.context(memory, "青禾读书会", **match)
    match["group"] = "f" * 64
    assert not longterm.context(memory, "青禾读书会", **match)
    print("Local Qwen, selection, scope and cross-group isolation OK", flush=True)


if __name__ == "__main__":
    os.nice(10)
    with tempfile.TemporaryDirectory(prefix="qq-inbox-test-") as directory:
        asyncio.run(rehearse(Path(directory)))
