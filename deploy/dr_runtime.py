"""Offline Debian runtime, separate from application code, state and credentials."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import stat
import sys
import tarfile
import tempfile
from pathlib import Path

PYTHON = f"{sys.version_info.major}.{sys.version_info.minor}"
MANIFEST = "runtime-manifest.json"
VERSION = 1
BLOCK = 1024 * 1024
MAX_MANIFEST = 64 * BLOCK
MAX_ENTRIES = 150_000
MAX_BYTES = 12 * 1024 * BLOCK
DIRECTORIES = {"models", "models/llama", "models/bge-small-zh-v1.5", ".venv"}
FILES = {
    "pyproject.toml",
    "uv.lock",
    "BGE-LICENSE.txt",
    "models/Qwen3-1.7B-Q8_0.gguf",
    "models/Qwen3-1.7B-LICENSE.txt",
    "models/bge-small-zh-v1.5/model_quantized.onnx",
    "models/bge-small-zh-v1.5/tokenizer.json",
    "models/llama/llama-server",
}
LIBRARY = re.compile(r"models/llama/[A-Za-z0-9_+.-]+\.so(?:\.[0-9]+)*")
PYTHON_LINKS = {".venv/bin/python", ".venv/bin/python3", f".venv/bin/python{PYTHON}"}
CACHE = {"__pycache__", ".cache", ".pytest_cache", ".mypy_cache", ".ruff_cache"}


class RuntimeArchiveError(ValueError):
    """A source or archive is outside the deployed runtime format."""


def _require(condition):
    if not condition:
        raise RuntimeArchiveError("invalid_runtime")


def _venv_allowed(parts):
    if parts[0] != ".venv" or len(parts) < 2:
        return False
    if parts[1] in {"data", "secrets", "credentials", ".ssh", ".dsh", ".config"}:
        return False
    return not any(
        part in CACHE or part.endswith((".pyc", ".pyo")) or part == ".env" or part.startswith(".env.")
        for part in parts[1:]
    )


def _path_allowed(name, kind):
    _require(isinstance(name, str) and 0 < len(name) <= 2048)
    _require(not any(c in name for c in ("\\", ":", "\0", "\n", "\r")))
    parts = name.split("/")
    _require(not any(p in {"", ".", ".."} for p in parts))
    if name in DIRECTORIES:
        _require(kind == "dir")
    elif name in FILES:
        _require(kind == "file")
    elif LIBRARY.fullmatch(name):
        _require(kind in {"file", "link"})
    else:
        _require(_venv_allowed(parts))


def _validate(entries):
    index = {}
    total = 0
    _require(isinstance(entries, list) and 0 < len(entries) <= MAX_ENTRIES)
    for item in entries:
        _require(isinstance(item, dict))
        name, kind = item.get("path"), item.get("type")
        _path_allowed(name, kind)
        _require(name not in index)
        parent = name.rpartition("/")[0]
        _require(not parent or index.get(parent, {}).get("type") == "dir")
        index[name] = item
        fields = {"path", "type"}
        if kind == "link":
            fields.add("target")
            _require(isinstance(item.get("target"), str))
        else:
            _require(kind in {"dir", "file"})
            fields.add("mode")
            _require(type(item.get("mode")) is int and 0 <= item["mode"] <= 0o777)
            if kind == "file":
                fields.update({"size", "sha256"})
                _require(type(item.get("size")) is int and item["size"] >= 0)
                total += item["size"]
                _require(total <= MAX_BYTES)
                _require(
                    isinstance(item.get("sha256"), str) and re.fullmatch("[0-9a-f]{64}", item["sha256"])
                )
        _require(set(item) == fields)
    _require((DIRECTORIES | FILES | {".venv/bin/python"}) <= index.keys())
    for name, item in index.items():
        if item["type"] != "link":
            continue
        target = item["target"]
        if name == ".venv/lib64":
            _require(target == "lib" and index.get(".venv/lib", {}).get("type") == "dir")
            continue
        seen = set()
        while item["type"] == "link":
            _require(item["path"] not in seen and len(seen) < 32)
            seen.add(item["path"])
            target = item["target"]
            if name in PYTHON_LINKS and target in {"/usr/bin/python3", f"/usr/bin/python{PYTHON}"}:
                break
            # Deployed library links and Python aliases are always in their own directory.
            resolved = name.rpartition("/")[0] + "/" + target.removeprefix("./")
            _require(
                (name in PYTHON_LINKS and resolved in PYTHON_LINKS)
                or (LIBRARY.fullmatch(name) and LIBRARY.fullmatch(resolved))
            )
            _require(resolved in index)
            item = index[resolved]
        else:
            _require(item["type"] == "file")


def _paths(root):
    _require(stat.S_ISDIR(root.lstat().st_mode))
    for name in sorted(DIRECTORIES):
        _require(stat.S_ISDIR((root / name).lstat().st_mode))
        yield name
    yield from sorted(FILES)
    for child in sorted((root / "models/llama").iterdir()):
        name = "models/llama/" + child.name
        if LIBRARY.fullmatch(name):
            yield name

    def visit(parent):
        for child in sorted(parent.iterdir()):
            parts = child.relative_to(root).parts
            if _venv_allowed(parts):
                yield "/".join(parts)
                if stat.S_ISDIR(child.lstat().st_mode):
                    yield from visit(child)

    yield from visit(root / ".venv")


class _DigestReader:
    def __init__(self, source):
        self.source = source
        self.digest = hashlib.sha256()

    def read(self, count):
        block = self.source.read(count)
        self.digest.update(block)
        return block


def _manifest(root, archive=None):
    entries = []
    for name in _paths(root):
        path = root / name
        metadata = path.lstat()
        mode = metadata.st_mode
        info = tarfile.TarInfo(name)
        info.mode = mode & 0o777
        item = {"path": name, "mode": info.mode}
        if stat.S_ISREG(mode):
            _path_allowed(name, "file")
            info.size = metadata.st_size
            with path.open("rb") as stream:
                _require(os.path.samestat(metadata, os.fstat(stream.fileno())))
                if archive is None:
                    digest = hashlib.file_digest(stream, "sha256")
                else:
                    reader = _DigestReader(stream)
                    archive.addfile(info, reader)
                    digest = reader.digest
                current = os.fstat(stream.fileno())
                _require(current.st_size == info.size and current.st_mtime_ns == metadata.st_mtime_ns)
            item.update(type="file", size=info.size, sha256=digest.hexdigest())
        else:
            if stat.S_ISDIR(mode):
                info.type = tarfile.DIRTYPE
                item["type"] = "dir"
            else:
                _require(stat.S_ISLNK(mode))
                info.type = tarfile.SYMTYPE
                info.linkname = os.readlink(path)
                item = {"path": name, "type": "link", "target": info.linkname}
            _path_allowed(name, item["type"])
            if archive is not None:
                archive.addfile(info)
        entries.append(item)
    _validate(entries)
    raw = json.dumps(
        {"format": VERSION, "python": PYTHON, "entries": entries},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")
    _require(len(raw) <= MAX_MANIFEST)
    return raw


def runtime_id(root: Path) -> str:
    return hashlib.sha256(_manifest(root)).hexdigest()


def write_runtime(root: Path, destination: Path) -> str:
    _require(not destination.resolve().is_relative_to((root / ".venv").resolve()))
    with destination.open("xb") as output:
        try:
            with tarfile.open(fileobj=output, mode="w:", copybufsize=BLOCK) as archive:
                raw = _manifest(root, archive)
                info = tarfile.TarInfo(MANIFEST)
                info.mode, info.size = 0o600, len(raw)
                archive.addfile(info, io.BytesIO(raw))
            output.flush()
        except BaseException:
            output.close()
            destination.unlink(missing_ok=True)
            raise
    return hashlib.sha256(raw).hexdigest()


def _read_manifest(archive, expected):
    # Only inspect regular data members. Never let tarfile resolve a link or choose a path.
    members = []
    manifest = None
    allowed = {tarfile.REGTYPE: "file", tarfile.DIRTYPE: "dir", tarfile.SYMTYPE: "link"}
    for info in archive:
        _require(manifest is None and len(members) <= MAX_ENTRIES)
        _require(info.type in allowed and info.sparse is None and 0 <= info.size <= MAX_BYTES)
        _require(set(info.pax_headers) <= {"path", "linkpath", "size"})
        if info.name == MANIFEST:
            _require(info.type == tarfile.REGTYPE and 0 < info.size <= MAX_MANIFEST)
            manifest = info
        else:
            members.append(info)
    _require(manifest is not None)
    # No concatenated archives, trailing payload or truncated tar terminator.
    end = manifest.offset_data + ((manifest.size + 511) // 512) * 512
    archive.fileobj.seek(end)
    padding = archive.fileobj.read(2 * tarfile.RECORDSIZE)
    _require(1024 <= len(padding) < 2 * tarfile.RECORDSIZE and not any(padding))
    with archive.extractfile(manifest) as stream:
        raw = stream.read()
    _require(hashlib.sha256(raw).hexdigest() == expected)
    doc = json.loads(raw.decode("ascii"))
    _require(isinstance(doc, dict) and set(doc) == {"format", "python", "entries"})
    _require(json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("ascii") == raw)
    _require(type(doc["format"]) is int and doc["format"] == VERSION and doc["python"] == PYTHON)
    entries = doc["entries"]
    _validate(entries)
    _require(len(entries) == len(members))
    for item, info in zip(entries, members, strict=True):
        _require(item["path"] == info.name and item["type"] == allowed[info.type])
        _require(info.size == item.get("size", 0) and info.linkname == item.get("target", ""))
        if item["type"] != "link":
            _require(info.mode == item["mode"])
    return entries, members


def _unpack(archive, staging, expected):
    entries, members = _read_manifest(archive, expected)
    for item, info in zip(entries, members, strict=True):
        path = staging / item["path"]
        if item["type"] == "dir":
            path.mkdir(mode=0o700)
        elif item["type"] == "file":
            digest = hashlib.sha256()
            with archive.extractfile(info) as stream, path.open("xb") as output:
                while block := stream.read(BLOCK):
                    digest.update(block)
                    output.write(block)
                _require(output.tell() == item["size"] and digest.hexdigest() == item["sha256"])
            path.chmod(item["mode"])
    # No archive-controlled link exists during any file write. chmod only real directories.
    for item in entries:
        if item["type"] == "link":
            os.symlink(
                item["target"], staging / item["path"], target_is_directory=item["path"] == ".venv/lib64"
            )
    for item in reversed(entries):
        if item["type"] == "dir":
            (staging / item["path"]).chmod(item["mode"])


def restore_runtime(source: Path, target: Path, expected: str) -> None:
    """Restore into a new empty directory using an independently supplied manifest digest."""
    _require(isinstance(expected, str) and re.fullmatch("[a-f0-9]{64}", expected))
    _require(stat.S_ISDIR(target.lstat().st_mode) and not any(target.iterdir()))
    _require(stat.S_ISREG(source.lstat().st_mode))
    with tempfile.TemporaryDirectory(dir=target, prefix=".restoring-") as folder:
        staging = Path(folder)
        try:
            with tarfile.open(source, mode="r:") as archive:
                _unpack(archive, staging, expected)
        except (tarfile.TarError, UnicodeError, json.JSONDecodeError, RecursionError, OverflowError):
            raise RuntimeArchiveError("invalid_runtime") from None
        moved = []
        try:
            for item in list(staging.iterdir()):
                path = target / item.name
                _require(not os.path.lexists(path))
                item.rename(path)
                moved.append(path)
        except BaseException:
            for path in reversed(moved):
                path.rename(staging / path.name)
            raise
