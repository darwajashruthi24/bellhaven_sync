"""SQLite persistence for runs and proposals.

The `fingerprint` column is UNIQUE: a proposal that has ever been made (and
especially one that was approved or rejected) is never inserted again, which is
what makes daily re-runs safe.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  started_at TEXT, finished_at TEXT,
  n_locations INTEGER, n_accounts INTEGER,
  n_new INTEGER, n_already_known INTEGER, n_stale INTEGER,
  report TEXT
);
CREATE TABLE IF NOT EXISTS proposals (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  fingerprint TEXT UNIQUE NOT NULL,
  run_id INTEGER, created_at TEXT, last_seen_run INTEGER,
  kind TEXT, title TEXT, slug TEXT, account_id TEXT,
  confidence TEXT, recommendation TEXT, summary TEXT,
  evidence TEXT, reasons TEXT, ops TEXT,
  status TEXT DEFAULT 'pending',     -- pending | approved | rejected | failed | stale
  decided_at TEXT, decided_by TEXT, reviewer_comment TEXT,
  result TEXT                        -- JSON: created ids, API responses, errors
);
"""

JSON_COLS = ("evidence", "reasons", "ops", "result")


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")


def connect(path: str) -> sqlite3.Connection:
    from pathlib import Path
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    return con


def row_to_dict(r: sqlite3.Row) -> dict:
    d = dict(r)
    for c in JSON_COLS:
        if d.get(c):
            d[c] = json.loads(d[c])
    return d


def start_run(con) -> int:
    cur = con.execute("INSERT INTO runs(started_at) VALUES (?)", (now(),))
    con.commit()
    return cur.lastrowid


def upsert_proposals(con, run_id: int, proposals: list[dict]) -> tuple[int, int, int]:
    """Insert unseen proposals. Returns (new, already_known, marked_stale)."""
    new = known = 0
    seen = set()
    for p in proposals:
        seen.add(p["fingerprint"])
        row = con.execute("SELECT id, status FROM proposals WHERE fingerprint=?", (p["fingerprint"],)).fetchone()
        if row:
            known += 1
            # A pending item that went stale earlier but is needed again comes back to the queue.
            con.execute("UPDATE proposals SET last_seen_run=?, status=CASE WHEN status='stale' THEN 'pending' "
                        "ELSE status END WHERE id=?", (run_id, row["id"]))
            continue
        con.execute(
            "INSERT INTO proposals(fingerprint, run_id, created_at, last_seen_run, kind, title, slug, account_id, "
            "confidence, recommendation, summary, evidence, reasons, ops) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (p["fingerprint"], run_id, now(), run_id, p["kind"], p["title"], p["slug"], p["account_id"],
             p["confidence"], p["recommendation"], p["summary"], json.dumps(p["evidence"]),
             json.dumps(p["reasons"]), json.dumps(p["ops"])))
        new += 1
    # Pending proposals the latest run no longer generates (CRM or website changed
    # underneath them) are parked as stale rather than left to be approved blindly.
    stale = 0
    for r in con.execute("SELECT id, fingerprint FROM proposals WHERE status='pending'").fetchall():
        if r["fingerprint"] not in seen:
            con.execute("UPDATE proposals SET status='stale' WHERE id=?", (r["id"],))
            stale += 1
    con.commit()
    return new, known, stale


def finish_run(con, run_id, n_locations, n_accounts, new, known, stale, report):
    con.execute("UPDATE runs SET finished_at=?, n_locations=?, n_accounts=?, n_new=?, n_already_known=?, "
                "n_stale=?, report=? WHERE id=?",
                (now(), n_locations, n_accounts, new, known, stale, json.dumps(report), run_id))
    con.commit()


def get(con, pid: int) -> dict | None:
    r = con.execute("SELECT * FROM proposals WHERE id=?", (pid,)).fetchone()
    return row_to_dict(r) if r else None


def list_by_status(con, statuses: tuple[str, ...]) -> list[dict]:
    q = f"SELECT * FROM proposals WHERE status IN ({','.join('?' * len(statuses))}) ORDER BY kind, title"
    return [row_to_dict(r) for r in con.execute(q, statuses).fetchall()]


def set_decision(con, pid, status, by, comment, result=None):
    con.execute("UPDATE proposals SET status=?, decided_at=?, decided_by=?, reviewer_comment=?, result=? WHERE id=?",
                (status, now(), by, comment, json.dumps(result) if result is not None else None, pid))
    con.commit()


def save_result(con, pid, result):
    con.execute("UPDATE proposals SET result=? WHERE id=?", (json.dumps(result), pid))
    con.commit()


def last_run(con) -> dict | None:
    r = con.execute("SELECT * FROM runs WHERE finished_at IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()
    if not r:
        return None
    d = dict(r)
    d["report"] = json.loads(d["report"] or "[]")
    return d
