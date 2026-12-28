"""Optional format-1 features, synthetic application tree, no SSH or live state."""

import asyncio
import json
import sqlite3
from contextlib import closing

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from deploy import dr_common as fmt
from deploy import dr_probe, dr_send
from everything import webapp
from everything.generator import Model
from everything.memory import Memory
from everything.plugins import Plugins
from tools.snapshot_db import snapshot

ASSETS = {
    "workspace.js": b"window.workspace = {};",
    "workspace.css": b".plugin-card { display: grid; }",
    "scene.svg": b"<svg></svg>",
}
HOME = (
    b'<link href="/workspace.css"><script src="/workspace.js"></script>'
    b'<div id="plugin-grid"></div><img src="/scene.svg">'
)
EXTRAS = {
    "everything/plugins.py",
    "everything/operations.py",
    "everything/retrieval.py",
    "everything/companion.py",
    "everything/identity.py",
    "everything/people.py",
    "everything/care.py",
    "everything/text_guard.py",
    "deploy/dr_windows.py",
    "deploy/restore_backup.py",
    "deploy/windows_link.py",
    "deploy/ha_client.py",
    "Witness.cmd",
    "HAStatus.cmd",
    "TestRecovery.cmd",
    "deploy/ha_vote.py",
    "deploy/ha_companion.py",
    "deploy/ha_witness_install.py",
    "deploy/ha_status.py",
    "deploy/HA.md",
    "deploy/PLUGINS.md",
    *("web/" + name for name in ASSETS),
}


def document(files):
    def public():
        key = Ed25519PrivateKey.generate().public_key()
        return key.public_bytes(Encoding.OpenSSH, PublicFormat.OpenSSH).decode()

    def ref(kind):
        digest = "a" * 64
        return {
            "name": f"everything-20261226T010203Z-{digest}.{kind}.age",
            "sha256": digest,
            "bytes": 1234,
        }

    envelope = fmt.encode(b"age-encryption.org/v1\nsynthetic")
    return {
        "format": 1,
        "platform": "debian13-x86_64-python3.13",
        "runtime": dict(ref("runtime"), id="b" * 64, recipient="age1" + "q" * 58, wrapped=envelope),
        "database": dict(ref("sqlite3"), snapshot_sha256="c" * 64),
        "access": {"web": public(), "mcp": public()},
        "units": {name: fmt.encode(b"test") for name in fmt.UNITS},
        "files": files,
        "secrets": envelope,
    }


@pytest.mark.parametrize("generation", ["legacy", "dual", "assisted"])
def test_signed_source_roundtrip_includes_optional_assets_without_expanding_access(
    generation, tmp_path, monkeypatch
):
    monkeypatch.setattr(dr_send, "ROOT", tmp_path)
    names = fmt.FILES | {"everything/__init__.py", "examples/__init__.py"}
    if generation != "legacy":
        names |= fmt.HA_FILES
    if generation == "assisted":
        names |= EXTRAS
    for name in names | {"web/unlisted.js", "deploy/unknown.py", ".ssh/test", "data/private.sqlite3"}:
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(name.encode())
    files = dr_send.packaged_files()
    assert set(files) == names
    signer = Ed25519PrivateKey.generate()
    signed = fmt.sign(document(files), signer.private_bytes_raw())
    result = fmt.verify(signed, signer.public_key().public_bytes_raw())
    assert {k: fmt.decode(v).decode() for k, v in result["files"].items()} == {k: k for k in names}
    result["files"]["web/unlisted.js"] = fmt.encode(b"no")
    with pytest.raises(ValueError):
        fmt.validate(result)


@pytest.mark.parametrize(
    "asset", ["web/workspace.js", "web/scene.svg", "everything/text_guard.py", "deploy/ha_vote.py"]
)
def test_incomplete_current_bundle_is_not_published(monkeypatch, tmp_path, asset):
    monkeypatch.setattr(dr_send, "ROOT", tmp_path)
    for name in (fmt.FILES | fmt.HA_FILES | EXTRAS) - {asset}:
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        data = {"web/index.html": HOME, "deploy/ha_host.py": b"import ha_vote"}.get(name, b"synthetic")
        path.write_bytes(data)
    with pytest.raises(ValueError):
        dr_send.packaged_files()


def test_current_chat_cannot_be_archived_without_its_retrieval_dependency(tmp_path, monkeypatch):
    monkeypatch.setattr(dr_send, "ROOT", tmp_path)
    for name in fmt.FILES | {"everything/__init__.py", "examples/__init__.py"}:
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"synthetic")
    (tmp_path / "everything/chat.py").write_bytes(b"from .retrieval import recall")
    with pytest.raises(ValueError):
        dr_send.packaged_files()
    (tmp_path / "everything/retrieval.py").write_bytes(b"def recall(*args): return [], {}")
    assert "everything/retrieval.py" in dr_send.packaged_files()


@pytest.mark.parametrize("generation", ["no_table", "old_fields", "current"])
def test_snapshot_restores_plugin_settings_and_migrates_older_databases(tmp_path, generation):
    source = Memory(tmp_path / "source.sqlite3")
    source.capture(dr_probe.MESSAGE, kind="plan")
    if generation == "no_table":
        with closing(sqlite3.connect(source.path)) as db:
            db.execute("DROP TABLE plugin_settings")
    elif generation == "old_fields":
        custom = {"id": "a" * 32}
        rows = [
            ("help", 3, json.dumps({"web": True, "qq": False})),
            ("plans", 6, json.dumps({"web": False, "qq": True, "limit": 4, "days": 0})),
            (
                custom["id"],
                2,
                json.dumps(
                    {"name": "练习", "command": "羽毛球", "query": "羽毛球", "qq": True, "web": False}
                ),
            ),
        ]
        with source._db(write=True) as db:
            db.executemany("INSERT INTO plugin_settings(id,version,spec) VALUES(?,?,?)", rows)
        expected = Plugins(source).list()
    else:
        plugins = Plugins(source)
        plugins.update("plans", 1, {"limit": 4})
        custom = plugins.create({"name": "练习", "query": "羽毛球"})
        expected = plugins.list()
    restored = tmp_path / "copy.sqlite3"
    before = snapshot(source.path, restored)
    assert snapshot(restored)["sha256"] == before["sha256"]
    rules = Plugins(Memory(restored))
    assert {p["id"] for p in rules.list() if p["builtin"]} == {"plans", "recent", "search", "pending"}
    assert all(not {"command", "web", "qq"}.intersection(p) for p in rules.list())
    if generation == "no_table":
        assert all(item["builtin"] for item in rules.list())
        assert rules.preview("plans")["refs"][0]["text"] == dr_probe.MESSAGE
    else:
        assert rules.list() == expected
        assert rules.preview(custom["id"])["refs"][0]["text"] == dr_probe.MESSAGE
        if generation == "old_fields":
            assert next(p for p in expected if p["id"] == "plans")["version"] == 6
            with closing(sqlite3.connect(restored)) as db:
                assert sorted(db.execute("SELECT id,version,spec FROM plugin_settings")) == sorted(rows)


@pytest.fixture
def probe(tmp_path, monkeypatch):
    monkeypatch.setattr(dr_probe, "ROOT", tmp_path)
    monkeypatch.setattr(webapp, "ROOT", tmp_path)
    folder = tmp_path / "web"
    folder.mkdir()
    for name, data in ASSETS.items():
        (folder / name).write_bytes(data)
    memory = Memory(tmp_path / "synthetic.sqlite3")
    key = memory.capture(dr_probe.MESSAGE, kind="plan")["id"]
    app = webapp.create_app(memory, model=Model("", ""))

    async def check(page):
        requests = []

        async def record(request):
            requests.append((request.method, request.url.path))

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
            event_hooks={"request": [record]},
            trust_env=False,
        ) as client:
            await dr_probe._extensions(client, page, memory, key)
        return requests

    return lambda page=HOME: asyncio.run(check(page))


def test_restore_uses_real_asgi_assets_and_only_the_read_only_plugin_routes(probe):
    assert probe() == [
        ("GET", "/workspace.js"),
        ("GET", "/workspace.css"),
        ("GET", "/scene.svg"),
        ("GET", "/api/plugins"),
        ("POST", "/api/plugins/search/preview"),
    ]


def test_legacy_ui_has_no_new_dependencies(probe, tmp_path):
    for name in ASSETS:
        (tmp_path / "web" / name).unlink()
    assert not probe(b'<form id="chat-composer"></form>')


@pytest.mark.parametrize("name", ASSETS)
@pytest.mark.parametrize("broken", ["missing", "empty", "unlinked"])
def test_damaged_ui_cannot_pass_the_recovery_drill(probe, tmp_path, name, broken):
    path = tmp_path / "web" / name
    page = HOME
    if broken == "missing":
        path.unlink()
    elif broken == "empty":
        path.write_bytes(b"")
    else:
        page = page.replace(name.encode(), b"missing")
    with pytest.raises(dr_probe.InvalidProbe):
        probe(page)


@pytest.mark.parametrize("broken", ["wrong_record", "leaked_text", "mutating_preview"])
def test_preview_must_return_only_the_synthetic_reference_and_never_commit(probe, monkeypatch, broken):
    original = Plugins.preview

    def preview(self, key, argument):
        result = original(self, key, argument)
        if broken == "wrong_record":
            result["refs"][0]["id"] += 1
        elif broken == "leaked_text":
            result["refs"][0]["text"] = "synthetic-unrelated"
        else:
            # The memory count stays unchanged. A row-count comparison would miss the write.
            self.update("plans", 1, {"limit": 8})
        return result

    monkeypatch.setattr(Plugins, "preview", preview)
    with pytest.raises(dr_probe.InvalidProbe):
        probe()


@pytest.mark.parametrize("broken", ["retired", "missing", "toggle"])
def test_current_probe_requires_web_only_saved_views(probe, monkeypatch, broken):
    original = Plugins.list

    def incorrect_catalog(self):
        items = original(self)
        if broken == "retired":
            items.append({"id": "help", "builtin": True})
        elif broken == "missing":
            items.pop()
        else:
            items[0]["qq"] = True
        return items

    monkeypatch.setattr(Plugins, "list", incorrect_catalog)
    with pytest.raises(dr_probe.InvalidProbe):
        probe()


@pytest.mark.parametrize("name", ["identity", "people", "care", "companion"])
def test_companion_archive_requires_all_modules(tmp_path, monkeypatch, name):
    monkeypatch.setattr(dr_send, "ROOT", tmp_path)
    for n in fmt.FILES | EXTRAS:
        path = tmp_path / n
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(b'<section id="companion"></section>' if n == "web/index.html" else b"fixture")
    assert "everything/care.py" in dr_send.packaged_files()
    (tmp_path / f"everything/{name}.py").unlink()
    with pytest.raises(ValueError):
        dr_send.packaged_files()
