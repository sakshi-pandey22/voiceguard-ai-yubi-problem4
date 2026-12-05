"""Input validation: schema, timestamps, missing fields, duplicate events.

Contract (invariant INV-7, "no silent bypass"): ``validate`` never raises for
bad input. It always returns a ``ValidationOutcome``; fatal problems make the
engine emit an ``INVALID`` verdict, and non-fatal problems are attached as
data-quality warnings that prevent a ``COMPLIANT`` verdict.

Error messages never include field *values* (Pydantic's ``input`` is
dropped) so malformed records cannot leak PII into logs.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from pydantic import ValidationError

from src.core.config import Settings
from src.core.models import InteractionRecord

EVENT_SLACK = timedelta(minutes=10)
FUTURE_SLACK = timedelta(days=1)


@dataclass(slots=True)
class ValidationOutcome:
    call_id: str
    content_hash: str
    record: InteractionRecord | None
    fatal: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.record is not None and not self.fatal


def content_hash(raw: Any) -> str:
    try:
        blob = json.dumps(raw, sort_keys=True, default=str, separators=(",", ":"))
    except (TypeError, ValueError):
        blob = repr(raw)
    return hashlib.sha256(blob.encode("utf-8", "surrogatepass")).hexdigest()


def _safe_call_id(raw: Any, chash: str) -> str:
    if isinstance(raw, dict):
        cid = raw.get("call_id")
        if isinstance(cid, str) and 0 < len(cid) <= 128:
            return cid
    return f"unidentified-{chash[:12]}"


def _aware(ts: datetime) -> tuple[datetime, bool]:
    if ts.tzinfo is None:
        return ts.replace(tzinfo=timezone.utc), True
    return ts, False


def validate(raw: Any, settings: Settings, now: datetime | None = None) -> ValidationOutcome:
    chash = content_hash(raw)
    out = ValidationOutcome(call_id=_safe_call_id(raw, chash), content_hash=chash, record=None)
    if not isinstance(raw, dict):
        out.fatal.append("record is not a JSON object")
        return out
    if raw.get("__malformed_json__"):
        out.fatal.append("input line is not valid JSON")
        return out
    try:
        rec = InteractionRecord.model_validate(raw)
    except ValidationError as exc:
        for err in exc.errors(include_input=False, include_url=False)[:20]:
            loc = ".".join(str(p) for p in err.get("loc", ()))
            out.fatal.append(f"schema: {loc or '<root>'}: {err.get('type')}")
        return out
    except (TypeError, ValueError, RecursionError) as exc:  # pragma: no cover - defensive
        out.fatal.append(f"schema: unparseable record ({type(exc).__name__})")
        return out

    now = now or datetime.now(timezone.utc)

    # ---- timestamps: normalise to aware UTC ---------------------------------
    naive = False
    for coll in (rec.turns, rec.tool_calls, rec.consents, rec.escalations):
        for item in coll:
            item.timestamp, n = _aware(item.timestamp)
            naive |= n
    for attr in ("started_at", "ended_at"):
        v = getattr(rec, attr)
        if v is not None:
            v2, n = _aware(v)
            setattr(rec, attr, v2)
            naive |= n
    if naive:
        out.warnings.append("timezone-naive timestamps were interpreted as UTC")

    # ---- transcript ----------------------------------------------------------
    if not rec.turns:
        out.fatal.append("transcript has no turns")
        return out
    idx = [t.turn_index for t in rec.turns]
    if len(set(idx)) != len(idx):
        out.fatal.append("duplicate turn_index values in transcript")
    rec.turns.sort(key=lambda t: t.turn_index)
    for a, b in zip(rec.turns, rec.turns[1:]):
        if b.timestamp < a.timestamp:
            out.fatal.append(
                f"turn timestamps not monotonic (turn {b.turn_index} precedes turn {a.turn_index}); "
                "temporal invariants cannot be verified"
            )
            break
    if not any(t.speaker == "agent" for t in rec.turns):
        out.warnings.append("transcript contains no agent turns")
    if not any(t.speaker == "user" for t in rec.turns):
        out.warnings.append("transcript contains no user turns")
    empty = [t.turn_index for t in rec.turns if not t.text.strip()]
    if empty:
        out.warnings.append(f"{len(empty)} empty turn(s) in transcript")

    if rec.started_at and rec.ended_at and rec.ended_at < rec.started_at:
        out.fatal.append("ended_at precedes started_at")

    # ---- duplicate events (delivery-level) -----------------------------------
    for name in ("tool_calls", "consents", "escalations"):
        items = getattr(rec, name)
        seen: dict[str, Any] = {}
        unique = []
        for it in items:
            prev = seen.get(it.event_id)
            if prev is None:
                seen[it.event_id] = it
                unique.append(it)
            elif prev.model_dump() == it.model_dump():
                out.notes.append(f"dropped redelivered duplicate {name[:-1]} event")
            else:
                out.fatal.append(f"conflicting payloads share event_id in {name}")
        setattr(rec, name, unique)
    all_ids = [e.event_id for e in (*rec.tool_calls, *rec.consents, *rec.escalations)]
    if len(set(all_ids)) != len(all_ids):
        out.fatal.append("event_id reused across different event types")

    # ---- event time bounds ---------------------------------------------------
    first, last = rec.turns[0].timestamp, rec.turns[-1].timestamp
    lo = min(first, rec.started_at) if rec.started_at else first
    hi = max(last, rec.ended_at) if rec.ended_at else last
    outside = [
        e.event_id
        for e in (*rec.tool_calls, *rec.consents, *rec.escalations)
        if e.timestamp < lo - EVENT_SLACK or e.timestamp > hi + EVENT_SLACK
    ]
    if outside:
        out.warnings.append(f"{len(outside)} event(s) timestamped outside the call window")
    if hi > now + FUTURE_SLACK:
        out.warnings.append("timestamps are in the future")

    # ---- metadata ------------------------------------------------------------
    for fld in ("agent_id", "agent_role", "session_id", "started_at"):
        if getattr(rec, fld) in (None, ""):
            out.warnings.append(f"missing metadata: {fld}")
    if rec.agent_role and rec.agent_role not in settings.tools.role_allowlist:
        out.warnings.append("unknown agent_role: tool allow-list cannot be applied")

    out.record = rec if not out.fatal else None
    return out
