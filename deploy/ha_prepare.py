"""Install the boot interlock before prewarming a standby or enabling a primary."""

import os
import sys
from pathlib import Path

UNITS = (
    "everything.service",
    "everything-mcp.socket",
    "everything-mcp@.service",
    "everything-backup.timer",
    "everything-backup.service",
)


def override(unit, primary):
    leader = "/run/everything-ha/permit.json" if primary else "/var/lib/everything-recovery/ha-active"
    data = f"[Unit]\nConditionPathExists={leader}\n"
    if primary:
        data += "BindsTo=everything-ha-primary.service\nAfter=everything-ha-primary.service\n"
        if unit == "everything-mcp.socket":
            # This private socket may be opened only after the network lease is granted.
            data += "DefaultDependencies=no\nBefore=shutdown.target\nConflicts=shutdown.target\n"
    if unit == "everything-mcp@.service":
        data += "PartOf=everything-mcp.socket\n"
    if unit in ("everything.service", "everything-mcp@.service"):
        data += (
            "[Service]\nEnvironment=EVERYTHING_HA_NODE=" + ("primary" if primary else "standby") + "\n"
        )
        if primary:
            data += "ExecCondition=/usr/bin/python3 -IB /opt/everything-ha/ha_host.py permitted\n"
        if unit == "everything.service":
            data += "Environment=EVERYTHING_HA_CLIENT_ROOT=C:/Dev/everything-memory\nTimeoutStopSec=12s\n"
    if unit == "everything-backup.timer" and not primary:
        data += "[Timer]\nPersistent=true\n"
    return data


def install(role):
    if os.geteuid() != 0 or role not in ("primary", "standby"):
        raise ValueError("role")
    if role == "primary" and not Path("/run/everything-ha/permit.json").is_file():
        raise ValueError("lease_required")
    for name in UNITS:
        folder = Path("/etc/systemd/system") / (name + ".d")
        folder.mkdir(mode=0o755, exist_ok=True)
        target = folder / "50-everything-ha.conf"
        value = override(name, role == "primary")
        if target.exists():
            if target.read_text() != value:
                raise ValueError("override_conflict")
        else:
            with target.open("x") as output:
                output.write(value)
                output.flush()
                os.fchmod(output.fileno(), 0o644)
                os.fsync(output.fileno())


if __name__ == "__main__":
    install(sys.argv[1])
