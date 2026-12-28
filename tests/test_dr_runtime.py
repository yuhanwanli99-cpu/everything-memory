"""Exercise a synthetic offline runtime only. No installed packages, models or private files."""

import hashlib
import io
import json
import os
import re
import stat
import tarfile

import pytest

from deploy import dr_runtime as dr

LIB = "models/llama/libggml.so"
CODE = ".venv/lib/site-packages/examples/module.py"
HIDDEN = ".venv/lib/site-packages/test.dist-info/.uv"
PRIVATE = b"never include this synthetic application state"


def put(root, name, data=b"synthetic"):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


@pytest.fixture
def runtime(tmp_path):
    root = tmp_path / "source"
    for name in dr.FILES | {
        ".venv/pyvenv.cfg",
        ".venv/.gitignore",
        ".venv/.lock",
        CODE,
        HIDDEN,
        ".venv/bin/python",
        LIB + ".1.3.0",
        ".venv/lib/" + "x" * 100 + ".py",
    }:
        put(root, name, name.encode())
    (root / "models/llama/llama-server").chmod(0o755)
    os.link(root / CODE, root / ".venv/lib/site-packages/examples/copy.py")
    os.symlink("python", root / ".venv/bin/python3")
    os.symlink("python", root / f".venv/bin/python{dr.PYTHON}")
    os.symlink("lib", root / ".venv/lib64", target_is_directory=True)
    os.symlink("libggml.so.1", root / LIB)
    os.symlink("libggml.so.1.3.0", root / (LIB + ".1"))
    for name in (
        "data/personal.sqlite3",
        "config.json",
        "run.py",
        ".env",
        "credentials/qq.json",
        "models/llama/password.txt",
        "models/other.gguf",
        ".venv/secrets/secret",
        ".venv/.env.local",
        ".venv/data/user.txt",
        ".venv/lib/__pycache__/junk.bin",
        ".venv/lib/module.pyc",
        ".venv/.cache/state",
    ):
        put(root, name, PRIVATE)
    return root


def test_repeatable_roundtrip_with_links_hidden_files_permissions_and_no_data(runtime, tmp_path):
    source = tmp_path / "runtime.tar"
    expected = dr.write_runtime(runtime, source)
    assert re.fullmatch("[0-9a-f]{64}", expected)
    assert expected == dr.runtime_id(runtime)
    assert PRIVATE not in source.read_bytes()
    with tarfile.open(source, "r:") as tar:
        raw = tar.extractfile(dr.MANIFEST).read()
        assert hashlib.sha256(raw).hexdigest() == expected
        assert not any(member.islnk() for member in tar)
        assert HIDDEN in tar.getnames()
        assert json.loads(raw)["python"] == dr.PYTHON
    target = tmp_path / "empty"
    target.mkdir()
    dr.restore_runtime(source, target, expected)
    assert dr.runtime_id(target) == expected
    assert os.readlink(target / ".venv/lib64") == "lib"
    assert os.readlink(target / ".venv/bin/python3") == "python"
    assert (target / LIB).read_bytes() == (runtime / (LIB + ".1.3.0")).read_bytes()
    assert not os.path.samefile(target / CODE, target / ".venv/lib/site-packages/examples/copy.py")
    for path in dr.FILES:
        assert stat.S_IMODE((target / path).stat().st_mode) == stat.S_IMODE(
            (runtime / path).stat().st_mode
        )
    assert not (target / dr.MANIFEST).exists()
    put(runtime, "data/another.sqlite3", b"changes")
    put(runtime, ".venv/lib/test.pyc", b"cache")
    os.utime(runtime / CODE, (1234, 1234))
    assert dr.runtime_id(runtime) == expected
    put(runtime, CODE, b"new package release")
    assert dr.runtime_id(runtime) != expected


def _tamper(source, destination, edit):
    with tarfile.open(source, "r:") as old:
        entries = {
            m.name: (m, old.extractfile(m).read() if m.isfile() else None)
            for m in old
            if m.name != dr.MANIFEST
        }
        doc = json.loads(old.extractfile(dr.MANIFEST).read())
    items = {item["path"]: item for item in doc["entries"]}
    edit(entries, items, doc)
    raw = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("ascii")
    with tarfile.open(destination, "w:") as new:
        for info, data in entries.values():
            new.addfile(info, io.BytesIO(data) if data is not None else None)
        info = tarfile.TarInfo(dr.MANIFEST)
        info.size = len(raw)
        new.addfile(info, io.BytesIO(raw))
    return hashlib.sha256(raw).hexdigest()


@pytest.mark.parametrize(
    "case",
    [
        "unsigned",
        "python",
        "absolute",
        "dotdot",
        "windows",
        "data",
        "duplicate",
        "hardlink",
        "pipe",
        "symlink_escape",
        "symlink_cycle",
        "symlink_parent",
        "tamper",
        "setuid",
        "extra",
    ],
)
def test_bad_runtime_leaves_empty_directory(runtime, tmp_path, case):
    source = tmp_path / "runtime.tar"
    altered = tmp_path / "altered.tar"
    dr.write_runtime(runtime, source)
    target = tmp_path / "target"
    target.mkdir()

    def edit(entries, items, doc):
        info, data = entries[CODE]
        renames = {
            "absolute": "/tmp/fake",
            "dotdot": ".venv/../../outside",
            "windows": r".venv\..\outside",
            "data": "data/personal.sqlite3",
            "duplicate": HIDDEN,
            "symlink_parent": ".venv/bin/python3/victim",
        }
        if case in renames:
            items[CODE]["path"] = info.name = renames[case]
        elif case == "python":
            doc["python"] = "3.1"
        elif case in {"hardlink", "pipe"}:
            info.type = tarfile.LNKTYPE if case == "hardlink" else tarfile.FIFOTYPE
            info.linkname, info.size = "uv.lock", 0
            entries[CODE] = (info, None)
        elif case in {"symlink_escape", "symlink_cycle"}:
            link = "libggml.so" if case == "symlink_cycle" else "../../../elsewhere"
            entries[LIB][0].linkname = items[LIB]["target"] = link
        elif case == "tamper":
            entries[CODE] = (info, b"!" * len(data))
        elif case == "setuid":
            info.mode |= 0o4000
            items[CODE]["mode"] = info.mode
        elif case == "extra":
            entries["extra"] = (tarfile.TarInfo("extra"), b"")

    expected = _tamper(source, altered, edit)
    with pytest.raises(dr.RuntimeArchiveError):
        dr.restore_runtime(altered, target, "0" * 64 if case == "unsigned" else expected)
    assert not list(target.iterdir()) and not (tmp_path / "outside").exists()


def test_debian_interpreter_only(runtime, tmp_path):
    source = tmp_path / "runtime.tar"
    dr.write_runtime(runtime, source)
    with tarfile.open(source) as tar:
        entries = json.loads(tar.extractfile(dr.MANIFEST).read())["entries"]
    python = next(entry for entry in entries if entry["path"] == ".venv/bin/python")
    python.clear()
    python.update(path=".venv/bin/python", type="link", target="/usr/bin/python3")
    dr._validate(entries)
    python["target"] = "/usr/bin/other"
    with pytest.raises(dr.RuntimeArchiveError):
        dr._validate(entries)


def test_source_escape_and_existing_data_rejected(runtime, tmp_path):
    output = tmp_path / "new.tar"
    digest = dr.write_runtime(runtime, output)
    with pytest.raises(FileExistsError):
        dr.write_runtime(runtime, output)
    target = tmp_path / "existing"
    existing = put(target, "existing.bin", PRIVATE)
    with pytest.raises(dr.RuntimeArchiveError):
        dr.restore_runtime(output, target, digest)
    assert existing.read_bytes() == PRIVATE
    output.unlink()
    os.symlink("../../data", runtime / ".venv/lib/escape", target_is_directory=True)
    with pytest.raises(dr.RuntimeArchiveError):
        dr.write_runtime(runtime, output)
    assert not output.exists()
