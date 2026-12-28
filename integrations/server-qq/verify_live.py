"""Local, read-only evidence for the server QQ inbox. Print only counts and flags.

Run with --since <epoch seconds>. With --probe, pipe one complete test message
to stdin. Neither the text nor the search term goes on the command line.
Non-official accounts can include desktop sources. Matching bridge totals and
times are corroboration, not an account identifier or a per-row model log.
"""

import hashlib
import hmac
import http.client
import json
import re
import socket
import sqlite3
import sys
import time
import unicodedata
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

DATABASE = Path("/var/lib/everything/personal.sqlite3")
BRIDGE = Path("/run/eqqbridge/status.json")
WEB_SOCKET = "/run/everything-ui/web.sock"
SAMPLE = 64
_WINDOW = """
  FROM group_summary_queue q
  LEFT JOIN official_intake o ON o.account=q.account
  LEFT JOIN longterm_group g ON g.account=q.account AND g.grp=q.grp
       AND g.speaker=q.speaker AND g.event_id=q.event_id
  LEFT JOIN longterm_group_fts f ON f.rowid=g.id
  WHERE q.created_at>=? AND q.created_at<?"""
_DONE = """q.status='done' AND q.attempts>0 AND q.text IS NULL
  AND g.id IS NOT NULL AND g.created_at=q.created_at AND g.summary=g.quote AND length(g.quote)>0"""


class _LocalStatus(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(WEB_SOCKET)


def _web():
    with closing(_LocalStatus("127.0.0.1", 18428, timeout=4)) as conn:
        conn.request("GET", "/api/status", headers={"Connection": "close"})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError
        return json.loads(response.read(131072))


def _bridge():
    with BRIDGE.open("rb") as stream:
        return json.loads(stream.read(4096))


def _count(data, key):
    value = data.get(key)
    return value if type(value) is int and 0 <= value < 2**63 else 0


def _stamp(seconds):
    return datetime.fromtimestamp(seconds, UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _hit(db, row):
    # Confirm a posting for this exact social record, not just the FTS content row.
    quote = unicodedata.normalize("NFKC", row["quote"]).casefold()
    terms = [t for t in (row["terms"] or "").split() if t.isalnum() and len(t) <= 64 and t in quote]
    if not terms:
        return False
    term = max(terms, key=lambda t: (not t.isdecimal(), len(t)))
    return (
        db.execute(
            "SELECT 1 FROM longterm_group_fts WHERE rowid=? AND longterm_group_fts MATCH ?",
            (row["id"], '"' + term + '"'),
        ).fetchone()
        is not None
    )


def _original(row, text):
    return hmac.compare_digest(
        hashlib.sha256(row["digest"] + text.encode("utf-8")).digest(), row["fingerprint"]
    )


def _database(since, now, probe, status):
    bounds = (_stamp(since), _stamp(now + 1))
    with closing(sqlite3.connect(DATABASE.as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN")
        nonofficial = _WINDOW + " AND o.account IS NULL"
        stats = dict(
            db.execute(
                f"""SELECT COUNT(*) AS received, COUNT(DISTINCT q.account) AS sources,
                       COUNT(DISTINCT q.grp) AS groups,
                       COUNT(*) FILTER (WHERE q.status='pending') AS pending,
                       COUNT(*) FILTER (WHERE q.status='processing') AS processing,
                       COUNT(*) FILTER (WHERE q.status='failed') AS failed,
                       COUNT(*) FILTER (WHERE q.status='skipped' AND q.attempts=0) AS rule_skipped,
                       COUNT(*) FILTER (WHERE q.status='skipped' AND q.attempts>0) AS worker_skipped,
                       COUNT(*) FILTER (WHERE q.status='done') AS done,
                       COUNT(*) FILTER (WHERE {_DONE}) AS social_matched,
                       COUNT(*) FILTER (WHERE {_DONE} AND f.rowid IS NOT NULL) AS fts_rows,
                       MAX(q.created_at) AS latest"""
                + nonofficial,
                bounds,
            ).fetchone()
        )
        stats["official_received"] = db.execute(
            "SELECT COUNT(*) " + _WINDOW + " AND o.account IS NOT NULL", bounds
        ).fetchone()[0]
        latest = stats.pop("latest")
        stats["bridge_counts_match"] = stats["sources"] == 1 and stats["received"] == _count(
            status, "accepted"
        )
        stats["bridge_last_match"] = (
            bool(latest)
            and 0
            <= (_count(status, "last_accepted_at") - int(datetime.fromisoformat(latest).timestamp()))
            <= 10
        )
        recent = db.execute(
            "SELECT q.digest,q.fingerprint,g.id,g.quote,f.terms "
            + nonofficial
            + " AND "
            + _DONE
            + " ORDER BY q.id DESC LIMIT ?",
            (*bounds, SAMPLE),
        ).fetchall()
        stats["fts_checked"] = len(recent)
        stats["fts_hits"] = sum(_hit(db, row) for row in recent)
        # A shorter selection can differ legitimately. Only a supplied probe
        # can corroborate one of those after the original leaves the queue.
        stats["full_quote_matches"] = sum(_original(row, row["quote"]) for row in recent)
        if probe is not None:
            # One-way fingerprints persist even after the worker clears q.text.
            stats.update(
                probe_received=0, probe_skipped=0, probe_excerpt=0, probe_exact=0, probe_fts_hits=0
            )
            rows = db.execute(
                f"""SELECT q.digest,q.fingerprint,q.status,({_DONE}) AS valid,g.id,g.quote,f.terms """
                + nonofficial,
                bounds,
            )
            for row in rows:
                if not _original(row, probe):
                    continue
                stats["probe_received"] += 1
                stats["probe_skipped"] += int(row["status"] == "skipped")
                if row["valid"] and row["quote"] in probe:
                    stats["probe_excerpt"] += 1
                    stats["probe_exact"] += int(row["quote"] == probe)
                    stats["probe_fts_hits"] += int(_hit(db, row))
        return stats


def inspect(since, probe=None):
    now = int(time.time())
    report = {"db_ok": False, "web_ok": False, "bridge_ok": False}
    try:
        status = _bridge()
        fresh = 0 <= now - _count(status, "seen_at") <= 35
        report.update(
            bridge_ok=True,
            bridge_fresh=fresh,
            pinned=status.get("pinned") is True,
            bridge_ready=fresh and status.get("state") == "ready" and status.get("pinned") is True,
        )
        for key in ("accepted", "duplicate", "rejected", "pending", "failed", "replica_pending"):
            report["bridge_" + key] = _count(status, key)
    except (ValueError, OSError, TypeError, AttributeError, RecursionError):
        status = {}
    try:
        web = _web()
        chat = web["chat"]
        report.update(
            web_ok=True,
            chat_ready=chat.get("ready") is True,
            summary_ready=chat.get("summary_ready") is True,
            summary_local=chat.get("summary_local") is True,
            qwen_1_7b=chat.get("summary_model") == "Qwen3-1.7B",
            official_connected=web.get("qq", {}).get("state") == "connected",
        )
    except (
        http.client.HTTPException,
        ValueError,
        OSError,
        KeyError,
        TypeError,
        AttributeError,
        RecursionError,
    ):
        pass
    try:
        report.update(_database(since, now, probe, status))
        report["db_ok"] = True
    except (OSError, ValueError, TypeError, OverflowError, sqlite3.Error):
        pass
    return report


def main(argv):
    # Deliberately avoid echoing unexpected arguments or parser errors into logs.
    try:
        args = list(argv)
        probe = None
        if "--probe" in args:
            args.remove("--probe")
            raw = sys.stdin.buffer.read(6145)
            probe = raw.decode("utf-8-sig").strip()
            if not probe or "\0" in probe or len(raw) > 6144 or len(probe.encode("utf-16-le")) > 3000:
                raise ValueError
        if len(args) != 2 or args[0] != "--since" or not re.fullmatch("[0-9]{1,10}", args[1]):
            raise ValueError
        result = inspect(int(args[1]), probe)
        if not all(type(v) in (bool, int) for v in result.values()):
            raise ValueError
    except Exception:  # noqa: BLE001 - input, server errors and SQL details must stay local.
        print('{"check_error":true}')
        return 2
    print(json.dumps(result, separators=(",", ":")))
    return int(not result["db_ok"])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
