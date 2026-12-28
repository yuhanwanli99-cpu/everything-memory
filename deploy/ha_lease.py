"""Durable lease on the Debian standby. This module never starts a service.

The primary's deadline is request *start* on its own CLOCK_BOOTTIME plus TTL.
It must discard late responses and fence all writers when that deadline arrives.
The witness grants at or after request start, then waits WINDOW before takeover.
Only durations cross machines. The extra 30 seconds must cover fencing and drift.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import stat
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

TTL = 40
WINDOW = TTL + 30
HEALTH_TIMEOUT = 120
SYNC_TIMEOUT = 300
NS = 1_000_000_000
TERM = re.compile(r"[0-9a-f]{32}")


class LeaseError(RuntimeError):
    """An unreadable witness must never be interpreted as permission."""


def _require(valid):
    if not valid:
        raise LeaseError("invalid_lease")


def _now():
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


def _boot_id():
    return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()


@contextmanager
def _exclusive(fd):
    import fcntl

    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)


def _sync_directory(directory):
    fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _regular(path, flags):
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags, 0o600)
    try:
        info = os.fstat(fd)
        _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _new(mode, boot, now):
    return {
        "version": 2,
        "revision": secrets.token_hex(16),
        "assist": "",
        "mode": mode,
        "boot": boot,
        "armed": now,
        "updated": now,
        "grant": None,
        "unhealthy": None,
        "unsynced": None,
        "snapshot_ok": False,
        "app_ready": False,
        "promoted_by": "",
    }


def _unique(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs))
    return result


def _validate(state):
    _require(isinstance(state, dict) and state.keys() == _new("", "", 0).keys())
    _require(type(state["version"]) is int and state["version"] == 2)
    _require(isinstance(state["revision"], str) and TERM.fullmatch(state["revision"]))
    _require(
        state["assist"] == ""
        or (
            isinstance(state["assist"], str)
            and TERM.fullmatch(state["assist"])
            and state["mode"] == "standby"
        )
    )
    _require(state["mode"] in ("disabled", "standby", "promoted"))
    _require(isinstance(state["boot"], str) and 0 < len(state["boot"]) <= 128)
    _require(type(state["snapshot_ok"]) is bool and type(state["app_ready"]) is bool)
    _require(type(state["updated"]) is int and state["updated"] >= 0)
    for key in ("armed", "grant", "unhealthy", "unsynced"):
        value = state[key]
        if value is not None or key == "armed":
            _require(type(value) is int and 0 <= value <= state["updated"])
    if state["mode"] == "promoted":
        _require(state["promoted_by"] in ("lease_expired", "unhealthy", "sync_failed"))
    else:
        _require(state["promoted_by"] == "")


def _read(path):
    try:
        fd = _regular(path, os.O_RDONLY)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        raw = stream.read(4097)
    _require(len(raw) <= 4096)
    try:
        state = json.loads(raw, object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise LeaseError("invalid_lease") from None
    # Version 1 predates delegation. It could never have issued a PC-backed grant.
    if isinstance(state, dict) and type(state.get("version")) is int and state["version"] == 1:
        _require(not {"revision", "assist"}.intersection(state))
        state.update(version=2, revision="0" * 32, assist="")
    _validate(state)
    return state


def _save(path, state):
    _validate(state)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".lease-")
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(json.dumps(state, separators=(",", ":")).encode("ascii"))
            output.flush()
            os.fsync(output.fileno())
        os.replace(temp, path)
        _sync_directory(path.parent)
    finally:
        Path(temp).unlink(missing_ok=True)


def _fault(state, now):
    # Never intentionally stop a primary for a degraded standby with no viable restore.
    if not (state["snapshot_ok"] and state["app_ready"]):
        return ""
    for field, limit, label in (
        ("unhealthy", HEALTH_TIMEOUT, "unhealthy"),
        ("unsynced", SYNC_TIMEOUT, "sync_failed"),
    ):
        since = state[field]
        if since is not None and now - since >= limit * NS:
            return label
    return ""


def _window(state, now):
    start = max(state["armed"], state["grant"] or 0)
    return max(0, start + WINDOW * NS - now)


def _report(state, now, granted, promote):
    mode, grant = state["mode"], state["grant"]
    standby = mode == "standby"
    ready = state["snapshot_ok"] and state["app_ready"]
    wait = _window(state, now) if standby else 0
    fault = _fault(state, now) if standby else ""
    left = max(0, grant + TTL * NS - now) if standby and grant is not None else 0
    if not standby:
        stage, reason = mode, state["promoted_by"] or mode
    elif not wait and state["assist"]:
        stage, reason = "assisted", "waiting_for_witness"
    elif not wait:
        stage = "eligible" if ready else "blocked"
        reason = fault or "lease_expired"
        if not ready:
            reason = "app_not_ready" if state["snapshot_ok"] else "snapshot_unavailable"
    elif fault:
        stage, reason = "draining", fault
    elif grant is None:
        stage, reason = "waiting", "safety_window"
    elif left:
        stage, reason = "leased", "leased"
    else:
        stage, reason = "grace", "lease_expired"
    return {
        "mode": mode,
        "revision": state["revision"],
        "assist": state["assist"],
        "stage": stage,
        "reason": reason,
        "granted": granted,
        "ttl": TTL if granted else 0,
        "remaining": left // NS,
        "renew_allowed": standby and not fault,
        "wait": (wait + NS - 1) // NS,
        "can_promote": standby and not wait and ready and not state["assist"],
        "promote": promote,
        "snapshot_ok": state["snapshot_ok"],
        "app_ready": state["app_ready"],
    }


class Lease:
    """The SSH grant handler and the local arbiter must share this private directory."""

    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self.path = self.directory / "lease.json"

    def status(self):
        """An observation grants no permission and does not commit a takeover."""
        return self._run("status")

    def standby(self):
        """Arm once. Repeating this call cannot revert a promotion or extend the window."""
        return self._run("standby")

    def disable(self):
        """Stop granting and electing. A promoted node stays promoted until manual recovery."""
        return self._run("disable")

    def restart(self):
        """Call once per arbiter daemon start, never per SSH request."""
        return self._run("restart")

    def renew(self, healthy: bool = True, *, drain: bool = True):
        _require(type(healthy) is bool and type(drain) is bool)
        return self._run("renew", healthy=healthy, drain=drain)

    def negotiate(
        self, healthy: bool, revision: str, requested: str, observed: str, *, drain: bool = True
    ):
        """A direct grant may authorize the PC only if both hosts see the same session.

        A new direct request without an assistant disavows *all* preceding PC authority.
        Clients must discard their old authority before sending that request. A one-use
        revision prevents a delayed request on a previous SSH stream from disarming us.
        """
        _require(type(healthy) is bool and type(drain) is bool)
        for value in (revision, requested, observed):
            _require(isinstance(value, str) and (not value or TERM.fullmatch(value)))
        return self._run(
            "negotiate",
            healthy=healthy,
            revision=revision,
            requested=requested,
            observed=observed,
            drain=drain,
        )

    def tick(self, *, snapshot_ok: bool, app_ready: bool, sync_ok: bool = True, retired: str = ""):
        """Only a fresh local readiness check may commit takeover."""
        _require(all(type(x) is bool for x in (snapshot_ok, app_ready, sync_ok)))
        _require(isinstance(retired, str) and (not retired or TERM.fullmatch(retired)))
        return self._run(
            "tick", snapshot_ok=snapshot_ok, app_ready=app_ready, sync_ok=sync_ok, retired=retired
        )

    def _run(self, action, **inputs):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        _require(stat.S_ISDIR(self.directory.lstat().st_mode))
        lock = _regular(self.directory / "lease.lock", os.O_CREAT | os.O_RDWR)
        try:
            with _exclusive(lock):
                return self._apply(action, inputs)
        finally:
            os.close(lock)

    def _apply(self, action, inputs):
        old = _read(self.path)
        boot, now = _boot_id(), _now()
        _require(type(now) is int and now >= 0 and isinstance(boot, str) and 0 < len(boot) <= 128)
        state = old.copy() if old else _new("disabled", boot, now)
        granted = promote = False
        if state["mode"] != "promoted":
            # No arithmetic across boots. Forget observations but reserve a complete window.
            if state["boot"] != boot or state["updated"] > now:
                # Reboot loses local time but cannot revoke a live external vote.
                state = dict(_new(state["mode"], boot, now), assist=state["assist"])
            if action == "disable" and state["mode"] != "disabled":
                _require(not state["assist"])
                state = _new("disabled", boot, now)
            elif action == "standby" and state["mode"] == "disabled":
                state = _new("standby", boot, now)
            elif state["mode"] == "standby":
                if action == "restart":
                    state.update(armed=now, snapshot_ok=False, app_ready=False)
                elif action in ("renew", "negotiate"):
                    if action == "negotiate":
                        if inputs["revision"] != state["revision"]:
                            if old != state:
                                _save(self.path, state)
                            return dict(_report(state, now, False, False), retry=True)
                        if state["assist"] and not _window(state, now):
                            # A partition may span many healthy PC renewals.
                            # Two failed probes separated by that gap are not
                            # continuous evidence of an unhealthy application.
                            state["unhealthy"] = None
                        requested = inputs["requested"]
                        if requested != state["assist"]:
                            if state["assist"]:
                                # A PC-backed permit can still be valid when the
                                # last direct grant is long expired, even if this
                                # renewal is denied or its response is lost.
                                state["armed"] = now
                            state["assist"] = (
                                requested
                                if inputs["healthy"] and requested == inputs["observed"]
                                else ""
                            )
                        state["revision"] = secrets.token_hex(16)
                    else:
                        _require(not state["assist"])
                    # A reachable writer with newer, unsent data gets time to
                    # catch up. A lost writer still expires through the window.
                    if inputs["healthy"] or not inputs["drain"]:
                        state["unhealthy"] = None
                    elif state["unhealthy"] is None:
                        state["unhealthy"] = now
                    if not _fault(state, now):
                        state["grant"] = now
                        granted = True
                elif action == "tick":
                    if state["assist"] and state["assist"] == inputs["retired"]:
                        # The PC has irrevocably rotated away from this exact session.
                        # Reserve a complete window after observing its retirement.
                        state.update(assist="", revision=secrets.token_hex(16), armed=now)
                    state.update(snapshot_ok=inputs["snapshot_ok"], app_ready=inputs["app_ready"])
                    if inputs["sync_ok"]:
                        state["unsynced"] = None
                    elif state["unsynced"] is None:
                        state["unsynced"] = now
                    if (
                        not state["assist"]
                        and not _window(state, now)
                        and state["snapshot_ok"]
                        and state["app_ready"]
                    ):
                        state.update(mode="promoted", promoted_by=_fault(state, now) or "lease_expired")
                        promote = True
        if state != old:
            state["updated"] = now
            _save(self.path, state)
        elif state["mode"] == "promoted" or granted:
            # A previous writer may have died after replace but before the directory
            # barrier. Do not let an observed, non-durable promotion start writers.
            _sync_directory(self.directory)
        return _report(state, now, granted, promote)
