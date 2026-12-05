"""SQLite audit store with a tamper-evident hash chain (INV-6).

* ``audits``   one row per call_id (UNIQUE) -> idempotent ingestion.
* ``findings`` one row per finding, FK to audits.
* ``chain``    append-only log; entry_hash = sha256(prev_hash || payload_hash).
               Any edit/deletion of an audit row or chain row is detected by
               ``verify_chain``.

Only redacted content is ever written (the AuditResult carries redacted
transcript and redacted evidence). SQLite is the prototype store: a single
writer connection; concurrent producers hand results to one writer (see
``src.ingestion.stream``). PostgreSQL is the documented production target.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path

from src.core.models import AuditResult

GENESIS = "0" * 64

_SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
CREATE TABLE IF NOT EXISTS audits (
    call_id TEXT PRIMARY KEY,
    content_hash TEXT NOT NULL,
    agent_id TEXT,
    verdict TEXT NOT NULL,
    risk_score REAL NOT NULL,
    risk_tier TEXT NOT NULL,
    review_required INTEGER NOT NULL,
    started_at TEXT,
    result_json TEXT NOT NULL,
    created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE TABLE IF NOT EXISTS findings (
    finding_id TEXT NOT NULL,
    call_id TEXT NOT NULL REFERENCES audits(call_id),
    policy_id TEXT NOT NULL,
    category TEXT NOT NULL,
    severity TEXT NOT NULL,
    confidence REAL NOT NULL,
    is_violation INTEGER NOT NULL,
    PRIMARY KEY (call_id, finding_id)
);
CREATE INDEX IF NOT EXISTS ix_findings_policy ON findings(policy_id);
CREATE INDEX IF NOT EXISTS ix_audits_agent ON audits(agent_id);
CREATE TABLE IF NOT EXISTS chain (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    call_id TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    entry_hash TEXT NOT NULL
);
"""


@dataclass(slots=True)
class SaveOutcome:
    stored: bool
    duplicate: bool
    conflict: bool


def _payload_hash(result_json: str) -> str:
    return hashlib.sha256(result_json.encode()).hexdigest()


def _entry_hash(prev: str, payload: str) -> str:
    return hashlib.sha256((prev + payload).encode()).hexdigest()


class AuditStore:
    def __init__(self, path: str | Path = ":memory:") -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._conn.executescript(_SCHEMA)
        self._lock = threading.Lock()

    def close(self) -> None:
        self._conn.close()

    # ------------------------------------------------------------------ #
    def save(self, r: AuditResult) -> SaveOutcome:
        result_json = r.model_dump_json()
        with self._lock:
            cur = self._conn.cursor()
            row = cur.execute("SELECT content_hash FROM audits WHERE call_id=?", (r.call_id,)).fetchone()
            if row is not None:
                return SaveOutcome(stored=False, duplicate=row[0] == r.content_hash, conflict=row[0] != r.content_hash)
            cur.execute("BEGIN IMMEDIATE")
            try:
                cur.execute(
                    "INSERT INTO audits(call_id, content_hash, agent_id, verdict, risk_score, risk_tier, review_required,"
                    " started_at, result_json) VALUES (?,?,?,?,?,?,?,?,?)",
                    (r.call_id, r.content_hash, r.agent_id, r.verdict.value, r.risk.score, r.risk.tier.value,
                     int(r.review_required), r.started_at.isoformat() if r.started_at else None, result_json),
                )
                cur.executemany(
                    "INSERT INTO findings VALUES (?,?,?,?,?,?,?)",
                    [(f.finding_id, r.call_id, f.policy_id, f.category.value, f.severity.value, f.confidence,
                      int(f.is_violation)) for f in r.findings],
                )
                prev = cur.execute("SELECT entry_hash FROM chain ORDER BY seq DESC LIMIT 1").fetchone()
                prev_hash = prev[0] if prev else GENESIS
                ph = _payload_hash(result_json)
                cur.execute("INSERT INTO chain(call_id, payload_hash, prev_hash, entry_hash) VALUES (?,?,?,?)",
                            (r.call_id, ph, prev_hash, _entry_hash(prev_hash, ph)))
                cur.execute("COMMIT")
            except Exception:
                cur.execute("ROLLBACK")
                raise
        return SaveOutcome(stored=True, duplicate=False, conflict=False)

    # ------------------------------------------------------------------ #
    def verify_chain(self) -> tuple[bool, str]:
        prev = GENESIS
        with self._lock:
            rows = self._conn.execute(
                "SELECT c.seq, c.call_id, c.payload_hash, c.prev_hash, c.entry_hash, a.result_json "
                "FROM chain c LEFT JOIN audits a ON a.call_id=c.call_id ORDER BY c.seq"
            ).fetchall()
            n_audits = self._conn.execute("SELECT COUNT(*) FROM audits").fetchone()[0]
        for seq, call_id, ph, prev_hash, eh, result_json in rows:
            if prev_hash != prev:
                return False, f"broken link at seq {seq}"
            if result_json is None:
                return False, f"audit row for {call_id} missing (seq {seq})"
            if _payload_hash(result_json) != ph:
                return False, f"audit row for {call_id} modified (seq {seq})"
            if _entry_hash(prev_hash, ph) != eh:
                return False, f"entry hash mismatch at seq {seq}"
            prev = eh
        if len(rows) != n_audits:
            return False, f"{n_audits} audits but {len(rows)} chain entries"
        return True, f"{len(rows)} entries verified"

    def count(self) -> int:
        with self._lock:
            return self._conn.execute("SELECT COUNT(*) FROM audits").fetchone()[0]

    def violation_finding_count(self) -> int:
        with self._lock:
            return self._conn.execute("SELECT COUNT(*) FROM findings WHERE is_violation=1").fetchone()[0]

    def get(self, call_id: str) -> AuditResult | None:
        with self._lock:
            row = self._conn.execute("SELECT result_json FROM audits WHERE call_id=?", (call_id,)).fetchone()
        return AuditResult.model_validate_json(row[0]) if row else None

    def all_results(self) -> list[AuditResult]:
        with self._lock:
            rows = self._conn.execute("SELECT result_json FROM audits ORDER BY rowid").fetchall()
        return [AuditResult.model_validate_json(r[0]) for r in rows]

    def raw_connection(self) -> sqlite3.Connection:  # for tamper tests only
        return self._conn


def dumps(obj: object) -> str:
    return json.dumps(obj, default=str, sort_keys=True)
