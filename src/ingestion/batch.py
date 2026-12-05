"""Batch ingestion: JSONL loading, call-level de-duplication, parallel audit.

De-duplication semantics (auditor side, distinct from INV-4 which is about
the *agent* executing an action twice):

* same call_id, same content hash  -> redelivery; audited once, counted once.
* same call_id, different content  -> conflict; the later copy is quarantined
  as INVALID so it cannot silently overwrite or double-count the first.
"""
from __future__ import annotations

import json
import os
from collections.abc import Iterable, Iterator
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from src.core.engine import AuditEngine
from src.core.models import AuditResult
from src.preprocessing.validator import ValidationOutcome, content_hash


def read_jsonl(path: str | Path) -> Iterator[Any]:
    """Yield parsed objects; an unparseable line yields a marker dict that the
    validator rejects (INVALID) instead of crashing the batch."""
    with open(path, encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                yield {"__malformed_json__": True, "call_id": f"malformed-line-{lineno}"}


@dataclass(slots=True)
class DedupIndex:
    seen: dict[str, str] = field(default_factory=dict)
    redelivered: int = 0
    conflicts: int = 0

    def classify(self, raw: Any) -> str:
        """Return 'new', 'duplicate' or 'conflict'."""
        cid = raw.get("call_id") if isinstance(raw, dict) else None
        if not isinstance(cid, str):
            return "new"
        h = content_hash(raw)
        prev = self.seen.get(cid)
        if prev is None:
            self.seen[cid] = h
            return "new"
        if prev == h:
            self.redelivered += 1
            return "duplicate"
        self.conflicts += 1
        return "conflict"


_ENGINE: AuditEngine | None = None


def _worker_init() -> None:
    global _ENGINE
    _ENGINE = AuditEngine()


def _audit_one(raw: Any) -> AuditResult:
    assert _ENGINE is not None
    return _ENGINE.audit(raw)


def conflict_result(engine: AuditEngine, raw: dict) -> AuditResult:
    o = ValidationOutcome(call_id=f"{raw['call_id']}#conflict-{content_hash(raw)[:8]}",
                          content_hash=content_hash(raw), record=None)
    o.fatal.append("call_id re-delivered with different content; quarantined")
    r = engine._invalid(o)
    engine._check_self_invariants(r)
    return r


@dataclass(slots=True)
class BatchOutput:
    results: list[AuditResult]
    redelivered: int
    conflicts: int


def run_batch(records: Iterable[Any], workers: int = 1, engine: AuditEngine | None = None,
              chunksize: int = 64) -> BatchOutput:
    engine = engine or AuditEngine()
    dedup = DedupIndex()
    todo: list[Any] = []
    conflicts: list[AuditResult] = []
    for raw in records:
        kind = dedup.classify(raw)
        if kind == "new":
            todo.append(raw)
        elif kind == "conflict":
            conflicts.append(conflict_result(engine, raw))
    if workers <= 1 or len(todo) < 2 * chunksize:
        results = [engine.audit(r) for r in todo]
    else:
        workers = min(workers, os.cpu_count() or 1)
        with ProcessPoolExecutor(max_workers=workers, initializer=_worker_init) as pool:
            results = list(pool.map(_audit_one, todo, chunksize=chunksize))
    return BatchOutput(results=results + conflicts, redelivered=dedup.redelivered, conflicts=dedup.conflicts)
