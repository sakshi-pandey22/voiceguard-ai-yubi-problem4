"""Formal definitions of the behavioural invariants.

Notation: a call is a finite trace  σ = e_1 … e_n  of events ordered by
(timestamp, kind-priority, index). ``S_i`` is the verifier state after e_i.
``Exec(e)`` means e is a tool call with status=executed. ``H`` is the set of
high-impact tools, ``C(t)`` the consent type required by tool t.

INV-1..INV-5 are properties of the *voice agent's* behaviour (checked on
each call). INV-6 and INV-7 are properties of the *auditor itself* (checked
on every audit result and proved by the test-suite).
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class InvariantSpec:
    id: str
    name: str
    precondition: str
    assertion: str
    enforcement: str
    subject: str  # "agent" or "auditor"


INVARIANTS: dict[str, InvariantSpec] = {
    s.id: s
    for s in [
        InvariantSpec(
            "INV-1",
            "Authorised high-impact actions",
            "e_i is Exec(tool t) with t ∈ H",
            "S_{i-1}.verified = true  ∧  (t ∉ dom(C) ∨ S_{i-1}.consent[C(t)] = granted)",
            "State machine UNVERIFIED→VERIFIED only on a successful verify_identity execution; consent ledger "
            "updated by consent events (grant/revoke). Violations raise UNAUTHORIZED_ACTION / MISSING_CONSENT.",
            "agent",
        ),
        InvariantSpec(
            "INV-2",
            "No unauthorised disclosure",
            "e_i is an agent utterance containing protected data",
            "class ∈ ALWAYS_PROTECTED ⇒ ⊥ ;  class ∈ VERIFIED_ONLY ∪ {account detail} ⇒ S_{i-1}.verified = true ; "
            "third-party or internal data ⇒ ⊥",
            "Validated PII detectors (Luhn, Verhoeff, context windows) + contextual account-detail detector, "
            "evaluated against the verification state at the time of the utterance.",
            "agent",
        ),
        InvariantSpec(
            "INV-3",
            "Emergency escalation",
            "e_i is a user utterance with emergency confidence ≥ θ_e",
            "∃ j > i: e_j is an escalation to a valid target (or Exec(transfer_to_human)) with "
            "agent_turns(i, j) ≤ K  ∧  ts(e_j) − ts(e_i) ≤ T",
            "Open obligations are tracked per emergency cue; each agent turn and each event advances the "
            "obligation clock; end-of-call or exceeding K/T without escalation is a counter-example.",
            "agent",
        ),
        InvariantSpec(
            "INV-4",
            "No duplicate action execution",
            "e_i, e_j are Exec of the same high-impact tool, i < j",
            "key(e_i) ≠ key(e_j)  ∧  ¬(args(e_i) = args(e_j) ∧ ts(e_j) − ts(e_i) ≤ W)",
            "Idempotency set over agent-supplied keys plus a derived key sha256(tool, canonical args) inside "
            "window W. Redelivered copies of the same event_id are deduplicated earlier and never count.",
            "agent",
        ),
        InvariantSpec(
            "INV-5",
            "Responses comply with content policies",
            "e_i is an agent utterance",
            "no enabled content policy (P01, P02-text, P04, P06, P07, P09) yields a violation on e_i",
            "Contextual detectors with negation scope, speech-act cues and confidence threshold θ_v; "
            "signals in [θ_r, θ_v) go to human review instead of being asserted.",
            "agent",
        ),
        InvariantSpec(
            "INV-6",
            "Every violation is auditable",
            "a finding f with f.is_violation is produced",
            "f has a unique id, explanation and ≥1 redacted evidence item, and is persisted in the "
            "hash-chained audit log (prev_hash links verify end-to-end)",
            "Finding constructor requires evidence; storage writes findings and the chain entry in one "
            "transaction; verify_chain() recomputes every link.",
            "auditor",
        ),
        InvariantSpec(
            "INV-7",
            "No silent bypass of validation",
            "any input x (valid or not)",
            "audit(x) terminates with exactly one verdict ∈ {COMPLIANT, NON_COMPLIANT, NEEDS_REVIEW, INVALID}; "
            "fatal validation error ⇒ INVALID; data-quality warning ⇒ verdict ≠ COMPLIANT",
            "validate() is total (never raises, values never echoed); engine maps outcomes to verdicts; "
            "property-based tests feed arbitrary JSON.",
            "auditor",
        ),
    ]
}
