"""HA transition regressions. Simulated clocks and SSH, disposable local files only."""

import json
from types import SimpleNamespace

import pytest
from test_ha_vote import Cluster

from deploy import ha_host as host
from deploy import ha_lease, ha_status, ha_vote, ha_wire


@pytest.mark.parametrize(
    "missed_poll",
    [
        pytest.param(False, id="qq-probe-fails-on-the-last-direct-grant"),
        pytest.param(True, id="one-pc-ssh-timeout-during-assistance"),
    ],
)
def test_pc_renewals_survive_one_transient_failure(tmp_path, monkeypatch, missed_poll):
    """Lose the direct link for 110 s and separately exercise two transient failures."""
    lab = Cluster(tmp_path, monkeypatch)
    running = False
    incident = None
    next_beat = 3
    events = []
    recovered_link = False

    class Complete(Exception):
        pass

    def advance(seconds):
        nonlocal next_beat
        end = lab.seconds + seconds
        assert end < 220, "lease recovery did not complete"
        while next_beat <= end:
            lab.seconds = next_beat
            next_beat += 3
            # After the t=60 ACK the next poll starts at t=63. A hung SSH child
            # takes 8 s to kill, plus 1 s backoff and 3 s to reconnect. The
            # standby continues polling throughout this single failed exchange.
            if not (missed_poll and 60 < lab.seconds < 75):
                lab.beat("primary")
            lab.beat("standby")
            state = lab.tick()
            assert state["mode"] == "standby"
            if incident is not None and lab.seconds >= incident + 45:
                assert running and host.local_allowed()
                assert state["assist"] == lab.pc.session
                if lab.seconds < incident + 110:
                    assert json.loads(host.PERMIT.read_bytes())["via"] == "pc"
                if recovered_link and lab.seconds >= incident + 120:
                    assert json.loads(host.PERMIT.read_bytes())["via"] == "standby"
                    raise Complete
        lab.seconds = end

    def available():
        return running and (missed_poll or lab.seconds < 24 or incident is not None)

    def request(cmd):
        nonlocal incident, recovered_link
        if incident is not None and lab.seconds < incident + 110:
            advance(6)
            raise TimeoutError
        last_direct = incident is None and lab.seconds >= 24
        advance(0.1)
        reply = lab.send(cmd)
        if last_direct:
            assert cmd["healthy"] is missed_poll
            assert cmd["assist"] == lab.pc.session
            assert reply["granted"] and reply["visible"]
            incident = lab.seconds
        elif incident is not None and reply["granted"]:
            recovered_link = True
        return reply

    def service(command, *_):
        nonlocal running
        if command == "stop" or not running:
            events.append(command)
        running = command == "start"

    monkeypatch.setattr(host.ha_sender, "Transport", lambda _: SimpleNamespace(call=request))
    monkeypatch.setattr(
        host, "ha_vote", SimpleNamespace(**(vars(ha_vote) | {"pulse": lambda _: lab.pulse()}))
    )
    monkeypatch.setattr(host, "time", SimpleNamespace(sleep=advance))
    monkeypatch.setattr(host, "available", available)
    monkeypatch.setattr(host, "watchdog", lambda: None)
    monkeypatch.setattr(host, "service", service)
    monkeypatch.setattr(host, "call", lambda *args, **kwargs: None)
    with pytest.raises(Complete):
        host.primary()
    assert recovered_link
    assert events == ["start"]


def test_first_health_failure_after_long_pc_assistance_starts_a_new_timer(tmp_path, monkeypatch):
    lab = Cluster(tmp_path, monkeypatch)
    # Replication stays healthy, but the independent lease stream is unavailable.
    monkeypatch.setattr(lab.receiver, "recently_synced", lambda *args, **kwargs: True)
    session = lab.pair()
    lab.seconds = 5
    assert lab.direct(False) == "granted"
    lab.seconds = 10
    ha_wire.write(host.PERMIT, lab.owner.permit(True))
    for elapsed in range(10, 200, 5):
        lab.seconds = elapsed
        lab.beat("primary")
        lab.beat("standby")
        assert lab.owner.prepare(True, lab.pulse())["assist"] == session
        if lab.owner.extend(True, lab.pulse()):
            ha_wire.write(host.PERMIT, lab.owner.permit(True))
        assert lab.tick()["mode"] == "standby" and host.local_allowed()

    assert lab.owner.via == "pc" and lab.receiver.lease.status()["wait"] == 0
    # The failed sample at t=5 cannot establish a continuous outage since then.
    # A new, genuinely continuous run of failures must still trigger handoff.
    for elapsed in range(0, ha_lease.HEALTH_TIMEOUT, 5):
        lab.seconds = 200 + elapsed
        lab.beat("primary")
        lab.beat("standby")
        lab.tick()
        assert lab.direct(False) == "granted"
    lab.seconds = 200 + ha_lease.HEALTH_TIMEOUT
    assert lab.direct(False) == "denied"
    assert lab.receiver.lease.status()["reason"] == "unhealthy"


@pytest.fixture
def reports(monkeypatch):
    main = {
        "online": True,
        "guard": True,
        "app": True,
        "mcp": True,
        "backups": True,
        "qq": True,
        "chat": True,
        "summary": True,
        "leased": True,
        "sender": True,
        "checked": 0.2,
        "sha": "same",
        "assisted": True,
        "via": "standby",
    }
    standby = {
        "online": True,
        "guard": True,
        "app": False,
        "armed": True,
        "ready": True,
        "valid": True,
        "fresh": True,
        "check_age": 2,
        "sha": "same",
        "stage": "leased",
        "assisted": True,
        "witness_seen": True,
    }
    nodes = {"primary": main, "standby": standby}
    monkeypatch.setattr(ha_status, "node", lambda role: nodes[role].copy())
    monkeypatch.setattr("sys.argv", ["ha_status"])
    return nodes


@pytest.mark.parametrize(
    "main_change,standby_change",
    [
        ({}, {"witness_seen": False}),
        ({"assisted": False}, {}),
        ({"via": "pc"}, {}),
        ({}, {"valid": False}),
        ({}, {"check_age": 100}),
        (None, {"stage": "assisted", "witness_seen": False}),
    ],
)
def test_status_does_not_promise_takeover_during_transition(
    reports, main_change, standby_change, capsys
):
    if main_change is None:
        reports["primary"] = {"online": False}
    else:
        reports["primary"].update(main_change)
    reports["standby"].update(standby_change)
    assert ha_status.report()["ok"] is False
    assert ha_status.main() != 0
    output = capsys.readouterr().out
    assert "已就绪，等待自动接管" not in output
    assert "自动接管已就绪" not in output


@pytest.mark.parametrize("assisted,mode", [(False, "dual"), (True, "online")])
def test_stable_dual_and_assisted_modes_are_healthy(reports, assisted, mode):
    reports["primary"]["assisted"] = assisted
    reports["standby"].update(assisted=assisted, witness_seen=assisted)
    info = ha_status.report()
    assert info["ok"] is True and info["witness"] == mode
    assert ha_status.main() == 0
