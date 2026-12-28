"""On-demand workspace diagnostics. No message text, credentials or database paths."""

from __future__ import annotations

import os
import stat
import time
from datetime import UTC, datetime
from pathlib import Path

BACKUP = Path("/var/lib/everything-dr/last-system-delivery")
STATES = ("pending", "processing", "failed", "done", "skipped", "disabled")


def backup_status():
    node = os.getenv("EVERYTHING_HA_NODE")
    if node not in {"primary", "standby"}:
        return None
    # mtime of an empty file atomically published *after* a verified delivery.
    # This is an upload acknowledgement, not an attestation of restore success.
    info = {"scope": "offsite" if node == "primary" else "local", "at": None}
    try:
        entry = BACKUP.lstat()
        if (
            stat.S_ISREG(entry.st_mode)
            and entry.st_size == 0
            and entry.st_nlink == 1
            and 0 < entry.st_mtime <= time.time() + 2
        ):
            info["at"] = datetime.fromtimestamp(entry.st_mtime, UTC).isoformat(timespec="seconds")
    except (OSError, ValueError, OverflowError):
        pass
    return info


def overview(memory):
    with memory._db() as db:
        pending = dict.fromkeys(STATES, 0)
        pending.update(
            dict(db.execute("SELECT summary_status, count(*) FROM chat_turns GROUP BY summary_status"))
        )
        # Return only navigation coordinates and timestamps. The existing
        # chat viewer enforces channel ownership and handles forgotten turns.
        jobs = [
            {
                "id": r["id"],
                "thread_id": r["thread_id"],
                "created_at": r["created_at"],
                "channel": "qq" if r["qq"] else "web",
                "state": r["summary_status"],
            }
            for r in db.execute(
                """SELECT id,thread_id,created_at,summary_status,
                    EXISTS(SELECT 1 FROM qq_chat_sessions q WHERE q.thread_id=t.thread_id) AS qq
                    FROM chat_turns t WHERE summary_status IN ('failed','processing','pending')
                    ORDER BY CASE summary_status WHEN 'failed' THEN 1 WHEN 'processing' THEN 2 ELSE 3 END, id
                    LIMIT 6"""
            )
        ]
    return {"summary": pending, "jobs": jobs, "backup": backup_status()}
