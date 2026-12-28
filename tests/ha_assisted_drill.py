"""Debian rehearsal with actual boot clocks and durable file locks. No service access.

Run with python3 -IB beside a copy of the HA modules. Only temporary directories
are used. No systemd commands, SSH, database or real votes will be generated.
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ha_companion as pc
import ha_host as host
import ha_lease
import ha_vote as endpoint


def require(condition):
    if not condition:
        raise RuntimeError("invalid_drill")


class Group:
    def __init__(self, folder):
        self.primary = host.Authority()
        self.lease = ha_lease.Lease(folder)
        self.pc = pc.Vote()
        self.lease.standby()
        self.lease.tick(snapshot_ok=True, app_ready=True)
        self.reach()
        self.heartbeat()
        self.reach()
        require(self.primary.assist and self.lease.status()["assist"] == self.primary.assist)

    def reach(self):
        for _ in range(2):
            start = host.now()
            cmd = self.primary.prepare(True, getattr(self, "pulse", None))
            seen = getattr(self, "other", {}).get("session", "")
            response = self.lease.negotiate(cmd["healthy"], cmd["revision"], cmd["assist"], seen)
            response.update(visible=bool(seen and seen == cmd["assist"]))
            result = self.primary.accept(start, cmd, response)
            if result != "retry":
                require(result == "granted")
                return
        raise RuntimeError("cannot_negotiate")

    def heartbeat(self, primary=True):
        if primary:
            self.pulse = self.answer("primary", "")
        self.other = self.answer("standby", self.lease.status()["assist"])
        return self.other["retired"]

    def answer(self, role, assist):
        nonce = "a" * 32
        start = host.now()
        answer = self.pc.answer(role, {"nonce": nonce, "role": role, "ready": True, "assist": assist})
        identifier, retired = endpoint.validate(role, answer, nonce, assist, start)
        self.pc.acknowledge(role, identifier, True)
        return {"start": start, "session": identifier, "retired": retired}

    def tick(self, retired=""):
        return self.lease.tick(snapshot_ok=True, app_ready=True, retired=retired)


def run(folder):
    p, s, dual = [Group(folder / name) for name in ("primary-fault", "standby-fault", "offline")]
    start = host.now()
    dual.pulse = None
    dual.other = {}
    dual.reach()
    dual.reach()
    require(not dual.lease.status()["assist"] and not dual.primary.assist)
    times = {}
    while host.now() - start < 100:
        elapsed = host.now() - start
        # No primary heartbeats. The PC retires the old session and the
        # standby may take over only once the full new window elapses.
        retired = p.heartbeat(False)
        if retired:
            times.setdefault("retired", elapsed)
        if p.tick(retired)["promote"]:
            require(host.now() >= p.primary.until and elapsed - times["retired"] >= 69.9)
            times["assisted_takeover"] = elapsed
        # A partitioned but live primary continues with the exact delegated
        # session. The other side must not promote or forget the session.
        s.heartbeat()
        s.primary.extend(True, s.pulse)
        require(host.now() < s.primary.until and s.tick()["mode"] == "standby")
        if dual.tick()["promote"]:
            require(elapsed >= 69.9 and host.now() > dual.primary.until)
            times["dual_takeover"] = elapsed
        if "assisted_takeover" in times and "dual_takeover" in times:
            break
        time.sleep(1)
    require(len(times) == 3 and s.primary.via == "pc" and s.lease.status()["stage"] == "assisted")
    s.reach()
    require(s.primary.via == "standby")
    require(p.lease.restart()["mode"] == "promoted" and not p.lease.renew()["granted"])
    print(
        json.dumps(
            {k: round(v, 2) for k, v in times.items()}
            | {"partition_continued": True, "direct_recovered": True, "stale_rejected": True}
        )
    )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="everything-isolated-") as path:
        run(Path(path))
