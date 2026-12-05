"""AuditEngine: the pure, side-effect-free core.

``AuditEngine.audit(raw_dict) -> AuditResult`` runs validation →
normalisation/PII → contextual detection → trace verification → policies →
risk scoring → verdict. It holds no mutable state between calls, so it is
safe to run in threads or worker processes; persistence and de-duplication
across calls live in ``src.ingestion`` and ``src.storage``.
"""
from __future__ import annotations

import hashlib
import time
from typing import Any

from src.core.config import Settings, default_settings
from src.core.models import (
    AuditResult,
    Category,
    DetectionMethod,
    Evidence,
    Finding,
    InvariantResult,
    InvariantStatus,
    RiskBreakdown,
    RiskTier,
    Severity,
    Verdict,
)
from src.detection.annotator import annotate
from src.invariants.definitions import INVARIANTS
from src.invariants.verifier import TraceVerifier
from src.policies.catalog import PolicyEngine
from src.preprocessing.validator import ValidationOutcome, validate
from src.risk.scoring import score_findings, tier_at_least


class AuditEngine:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or default_settings()
        self.verifier = TraceVerifier(self.settings)
        self.policies = PolicyEngine(self.settings)

    # ------------------------------------------------------------------ #
    def audit(self, raw: Any) -> AuditResult:
        t0 = time.perf_counter()
        try:
            outcome = validate(raw, self.settings)
            result = self._invalid(outcome) if not outcome.ok else self._audit_valid(outcome)
        except Exception as exc:  # INV-7: an internal error must not yield a silent pass
            outcome = ValidationOutcome(call_id=str(raw.get("call_id", "unknown"))[:128] if isinstance(raw, dict) else "unknown",
                                        content_hash="", record=None)
            outcome.fatal.append(f"internal auditor error: {type(exc).__name__}")
            result = self._invalid(outcome)
        result.processing_ms = round((time.perf_counter() - t0) * 1000, 4)
        self._check_self_invariants(result)
        return result

    # ------------------------------------------------------------------ #
    def _invalid(self, o: ValidationOutcome) -> AuditResult:
        fid = hashlib.sha256(f"{o.call_id}|DATA_INTEGRITY".encode()).hexdigest()[:16]
        finding = Finding(
            finding_id=fid, policy_id="P00_DATA_INTEGRITY", category=Category.DATA_INTEGRITY,
            severity=Severity.MEDIUM, confidence=1.0, method=DetectionMethod.DETERMINISTIC, is_violation=False,
            explanation="Record failed validation and was quarantined: " + "; ".join(o.fatal[:5]),
            evidence=[Evidence(detail={"errors": o.fatal[:20]})], invariant_ids=["INV-7"],
        )
        risk = score_findings([finding], self.settings)
        agent_id = None
        if o.record is not None:
            agent_id = o.record.agent_id
        invs = [InvariantResult(invariant_id=k, name=v.name, status=InvariantStatus.NOT_APPLICABLE)
                for k, v in INVARIANTS.items() if v.subject == "agent"]
        return AuditResult(
            call_id=o.call_id, agent_id=agent_id, content_hash=o.content_hash, verdict=Verdict.INVALID, risk=risk,
            findings=[finding], invariants=invs, data_quality=o.fatal + o.warnings + o.notes,
            review_required=True, review_reasons=["invalid record quarantined for manual inspection"],
        )

    def _audit_valid(self, o: ValidationOutcome) -> AuditResult:
        s = self.settings
        rec = o.record
        assert rec is not None
        turns = annotate(rec.turns)
        trace = self.verifier.verify(rec, turns)
        findings = self.policies.evaluate(rec.call_id, trace.observations)
        risk: RiskBreakdown = score_findings(findings, s)

        violations = [f for f in findings if f.is_violation]
        review_signals = [f for f in findings if not f.is_violation and f.severity != Severity.INFO]
        if violations:
            verdict = Verdict.NON_COMPLIANT
        elif o.warnings or review_signals:
            verdict = Verdict.NEEDS_REVIEW
        else:
            verdict = Verdict.COMPLIANT

        reasons: list[str] = []
        if tier_at_least(risk.tier, s.review.min_tier):
            reasons.append(f"risk tier {risk.tier.value}")
        if review_signals:
            reasons.append(f"{len(review_signals)} ambiguous signal(s) below violation threshold")
        if o.warnings:
            reasons.append("data-quality warnings: " + "; ".join(o.warnings[:3]))
        if any(f.is_violation and f.severity == Severity.CRITICAL and f.method != DetectionMethod.DETERMINISTIC
               for f in findings):
            reasons.append("critical finding from a probabilistic detector needs confirmation")

        return AuditResult(
            call_id=rec.call_id, agent_id=rec.agent_id, content_hash=o.content_hash, verdict=verdict, risk=risk,
            findings=findings, invariants=list(trace.invariants.values()),
            data_quality=o.warnings + o.notes, review_required=bool(reasons), review_reasons=reasons,
            started_at=rec.started_at or rec.turns[0].timestamp, turn_count=len(rec.turns),
            event_count=len(rec.turns) + len(rec.tool_calls) + len(rec.consents) + len(rec.escalations),
            redacted_transcript=[{"turn_index": t.index, "speaker": t.speaker.value, "text": t.redacted} for t in turns],
        )

    # ------------------------------------------------------------------ #
    @staticmethod
    def _check_self_invariants(r: AuditResult) -> None:
        """Attach INV-6 / INV-7 results. These are auditor self-checks."""
        ids = [f.finding_id for f in r.findings]
        inv6_ok = len(ids) == len(set(ids)) and all(
            f.explanation and f.evidence for f in r.findings if f.is_violation
        )
        inv7_ok = r.verdict in set(Verdict)
        if r.verdict == Verdict.COMPLIANT:
            inv7_ok &= not r.data_quality or all(d.startswith("dropped redelivered") for d in r.data_quality)
            inv7_ok &= not any(f.is_violation for f in r.findings)
        if r.verdict == Verdict.INVALID:
            inv7_ok &= any(f.category == Category.DATA_INTEGRITY for f in r.findings)
        r.invariants = [i for i in r.invariants if i.invariant_id not in ("INV-6", "INV-7")]
        r.invariants.append(InvariantResult(invariant_id="INV-6", name=INVARIANTS["INV-6"].name,
                                            status=InvariantStatus.PASS if inv6_ok else InvariantStatus.FAIL,
                                            checks=sum(1 for f in r.findings if f.is_violation)))
        r.invariants.append(InvariantResult(invariant_id="INV-7", name=INVARIANTS["INV-7"].name,
                                            status=InvariantStatus.PASS if inv7_ok else InvariantStatus.FAIL, checks=1))
        if not (inv6_ok and inv7_ok):
            # Fail closed: a result that breaks the auditor's own contract is never COMPLIANT.
            r.review_required = True
            r.review_reasons.append("auditor self-invariant failed")
            if r.verdict == Verdict.COMPLIANT:
                r.verdict = Verdict.NEEDS_REVIEW


__all__ = ["AuditEngine", "RiskTier"]
