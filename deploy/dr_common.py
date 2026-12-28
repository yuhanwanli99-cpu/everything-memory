"""Portable format for a signed system manifest, encrypted in its entirety with age."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_ssh_public_key

MAGIC = b"Everything-DR-1\n"
APP_LIMIT = 16 * 1024 * 1024
UNITS = (
    "everything.service",
    "everything-mcp.socket",
    "everything-mcp@.service",
    "everything-backup.service",
    "everything-backup.timer",
)
FILES = {
    "run.py",
    "everything_mcp.py",
    "tools/snapshot_db.py",
    "deploy/stdio_bridge.py",
    "deploy/backup_send.py",
    "deploy/check_restored.py",
    "deploy/dr_common.py",
    "deploy/dr_runtime.py",
    "deploy/dr_send.py",
    "deploy/dr_probe.py",
    "deploy/backup_ssh_config",
    "deploy/preflight.py",
    "deploy/rotate.py",
    "deploy/README.md",
    "deploy/BACKUP.md",
    "deploy/RECOVERY.md",
    "web/app.js",
    "web/index.html",
    "web/brand.svg",
    "web/style.css",
}
HA_FILES = {
    "deploy/ha_wire.py",
    "deploy/ha_sender.py",
    "deploy/ha_replica.py",
    "deploy/ha_lease.py",
    "deploy/ha_host.py",
    "deploy/ha_prepare.py",
    "deploy/ha_ssh_config",
    "deploy/everything-ha-primary.service",
    "deploy/everything-ha-standby.service",
    "deploy/everything-replica.service",
}
# Only these additional files may occur in newer backups. Old recovery sets
# stay verifiable and no PC credentials or personal state are packaged.
EXTRAS = {
    "Witness.cmd",
    "HAStatus.cmd",
    "TestRecovery.cmd",
    "deploy/dr_windows.py",
    "deploy/restore_backup.py",
    "deploy/ha_client.py",
    "deploy/windows_link.py",
    "deploy/ha_vote.py",
    "deploy/ha_witness_install.py",
    "deploy/ha_companion.py",
    "deploy/ha_status.py",
    "deploy/HA.md",
    "deploy/PLUGINS.md",
    "web/workspace.js",
    "web/workspace.css",
    "web/scene.svg",
}
PACKAGES = re.compile(r"(?:everything|examples)/[A-Za-z0-9_]+\.py")
HEX = re.compile("[a-f0-9]{64}")
BLOB = re.compile(r"everything-([0-9]{8}T[0-9]{6}Z)-([a-f0-9]{64})\.(sqlite3|runtime|system)\.age")
RECIPIENT = re.compile("age1[ac-hj-np-z02-9]{58}")
CREDENTIALS = ("go.key", "qq.json", "sign.key")


def require(valid):
    if not valid:
        raise ValueError("invalid_recovery_set")


def encode(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def decode(text: str) -> bytes:
    return base64.b64decode(text, validate=True)


def dump(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def digest(path: Path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def check_ref(obj, extension):
    match = BLOB.fullmatch(obj["name"])
    require(match and match[2] == obj["sha256"] and match[3] == extension)
    datetime.strptime(match[1], "%Y%m%dT%H%M%SZ")
    require(type(obj["bytes"]) is int and 0 < obj["bytes"] <= 4 * 1024**3)


def validate(doc):
    require(doc["format"] == 1 and doc["platform"] == "debian13-x86_64-python3.13")
    check_ref(doc["runtime"], "runtime")
    check_ref(doc["database"], "sqlite3")
    require(HEX.fullmatch(doc["database"]["snapshot_sha256"]))
    require(HEX.fullmatch(doc["runtime"]["id"]))
    require(RECIPIENT.fullmatch(doc["runtime"]["recipient"]))
    require(decode(doc["runtime"]["wrapped"]).startswith(b"age-encryption.org/v1\n"))
    require(decode(doc["secrets"]).startswith(b"age-encryption.org/v1\n"))
    paths = set(doc["files"])
    require(FILES <= paths and {"everything/__init__.py", "examples/__init__.py"} <= paths)
    require(all(name in FILES | HA_FILES | EXTRAS or PACKAGES.fullmatch(name) for name in paths))
    require(not (paths & HA_FILES) or HA_FILES <= paths)
    require(set(doc["units"]) == set(UNITS))
    require(set(doc["access"]) == {"web", "mcp"})
    for key in doc["access"].values():
        require(re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]{60,100}={0,2}", key))
        require(isinstance(load_ssh_public_key(key.encode("ascii")), Ed25519PublicKey))
    require(doc["access"]["web"] != doc["access"]["mcp"])


def sign(doc, key: bytes):
    validate(doc)
    raw = dump(doc)
    require(len(raw) <= APP_LIMIT)
    signature = Ed25519PrivateKey.from_private_bytes(key).sign(MAGIC + raw)
    return MAGIC + signature + raw


def verify(bundle: bytes, public: bytes):
    require(bundle.startswith(MAGIC) and len(bundle) <= APP_LIMIT + 128)
    signature = bundle[len(MAGIC) : len(MAGIC) + 64]
    raw = bundle[len(MAGIC) + 64 :]
    Ed25519PublicKey.from_public_bytes(public).verify(signature, MAGIC + raw)
    doc = json.loads(raw)
    validate(doc)
    return doc


def check_secrets(values, verification_key):
    require(set(values) == set(CREDENTIALS))
    require(
        Ed25519PrivateKey.from_private_bytes(values["sign.key"]).public_key().public_bytes_raw()
        == verification_key
    )
    require(re.fullmatch(rb"[!-~]{1,4096}", values["go.key"].strip()))
    qq = json.loads(values["qq.json"])
    require(qq.get("mode") == "open" and qq.get("enabled") is True and qq.get("owner") is None)
    require(
        re.fullmatch("[1-9][0-9]{0,19}", qq["app_id"]) and re.fullmatch("[!-~]{8,256}", qq["secret"])
    )
