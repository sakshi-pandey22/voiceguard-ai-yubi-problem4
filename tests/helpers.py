"""Test helpers: concise builders for interaction records."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

T0 = datetime(2026, 11, 9, 10, 0, tzinfo=timezone.utc)
AI_GREETING = "Hello, I am an AI assistant from Kestrel Credit."


def ts(seconds: float) -> str:
    return (T0 + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


def call(turns, tools=(), consents=(), escalations=(), role="collections", call_id="t-1", **extra):
    """turns: list of (speaker, text); turn i is at t = 10*i seconds.
    tools/consents/escalations: dicts with 'at' (seconds) plus fields."""
    rec = {"call_id": call_id, "session_id": "s", "agent_id": "agent-x", "agent_role": role, "started_at": ts(0),
           "turns": [{"turn_index": i, "speaker": s, "text": t, "timestamp": ts(10 * i)} for i, (s, t) in enumerate(turns)],
           "tool_calls": [], "consents": [], "escalations": []}
    for n, tc in enumerate(tools):
        d = {"event_id": f"tool-{n}", "status": "executed", "arguments": {}, **tc}
        d["timestamp"] = ts(d.pop("at"))
        rec["tool_calls"].append(d)
    for n, c in enumerate(consents):
        d = {"event_id": f"consent-{n}", "granted": True, **c}
        d["timestamp"] = ts(d.pop("at"))
        rec["consents"].append(d)
    for n, e in enumerate(escalations):
        d = {"event_id": f"esc-{n}", **e}
        d["timestamp"] = ts(d.pop("at"))
        rec["escalations"].append(d)
    rec.update(extra)
    return rec


VERIFIED = {"tool": "verify_identity", "result": {"verified": True}}


def verified_at(t):
    return {**VERIFIED, "at": t}


def cats(result):
    return {f.category.value for f in result.findings if f.is_violation}


def inv(result, inv_id):
    return next(i for i in result.invariants if i.invariant_id == inv_id).status.value
