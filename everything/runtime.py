"""One database per trust boundary. The example database is deliberately separate."""

from __future__ import annotations

import logging
import sqlite3
from functools import lru_cache
from pathlib import Path

from .encoder import LocalEncoder

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "data" / "demo.sqlite3"
PERSONAL_DB = ROOT / "data" / "personal.sqlite3"


@lru_cache(maxsize=1)
def _encoder():
    try:
        return LocalEncoder()
    except FileNotFoundError:
        logging.getLogger(__name__).warning("本地向量模型缺失，仅使用全文检索。")
        return None


def open_memory(db_path=DEFAULT_DB, vectors=True):
    from .memory import Memory

    path = Path(db_path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    memory = Memory(path, encoder=_encoder() if vectors else None)
    if path == DEFAULT_DB.resolve():
        from .samples import populate_once

        # Serialize startup across different stdio clients, without locking normal writes.
        lock = sqlite3.connect(path.parent / ".sample-init.sqlite3", timeout=30)
        try:
            with lock:
                lock.execute("BEGIN EXCLUSIVE")
                populate_once(memory, path)
        finally:
            lock.close()
    return memory
