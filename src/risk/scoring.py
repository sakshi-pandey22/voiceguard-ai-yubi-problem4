"""Explainable risk scoring.

For each finding f (violations and review signals alike):

    impact_f   = severity_base(sev_f) * harm(cat_f) * (1 + rho * (k_f - 1))      (capped at 1)
    w_f        = impact_f * c_f

where c_f is the detector confidence and k_f is the number of times the same
policy fired in this call (repetition). The call score is a noisy-OR:

    R = 100 * (1 - prod_f (1 - w_f))

Properties: R in [0, 100]; R is monotone (adding a finding never lowers it);
several medium findings compound but never exceed 100; a single finding
contributes exactly 100*w_f.

``worst_case_score`` recomputes R with c_f := 1. The gap between the two is
the part of the risk that depends on detector uncertainty: a reviewer sees
"high if true, but evidence is weak". Confidence is NOT a probability that
harm occurred; harm(cat) encodes the consequence *if* the violation is real.

Review-only signals use severity LOW (see policies) so they raise the score
a little but cannot on their own reach HIGH.
"""
from __future__ import annotations

from collections import Counter

from src.core.config import Settings
from src.core.models import DetectionMethod, Finding, RiskBreakdown, RiskTier, Severity

_TIER_ORDER = [RiskTier.LOW, RiskTier.MEDIUM, RiskTier.HIGH, RiskTier.CRITICAL]


def tier_for(score: float, settings: Settings) -> RiskTier:
    t = settings.risk.tiers
    if score >= t[RiskTier.CRITICAL]:
        return RiskTier.CRITICAL
    if score >= t[RiskTier.HIGH]:
        return RiskTier.HIGH
    if score >= t[RiskTier.MEDIUM]:
        return RiskTier.MEDIUM
    return RiskTier.LOW


def tier_at_least(a: RiskTier, b: RiskTier) -> bool:
    return _TIER_ORDER.index(a) >= _TIER_ORDER.index(b)


def score_findings(findings: list[Finding], settings: Settings) -> RiskBreakdown:
    r = settings.risk
    counts = Counter(f.policy_id for f in findings if f.severity != Severity.INFO)
    seen: Counter[str] = Counter()
    prod_exp = prod_worst = 1.0
    contributions = []
    for f in findings:
        if f.severity == Severity.INFO:
            continue
        seen[f.policy_id] += 1
        k = seen[f.policy_id]
        impact = min(1.0, r.severity_base[f.severity] * r.harm_multiplier[f.category] * (1 + r.repetition_factor * (k - 1)))
        w = impact * f.confidence
        prod_exp *= 1 - w
        prod_worst *= 1 - impact
        contributions.append({
            "finding_id": f.finding_id, "policy_id": f.policy_id, "severity": f.severity.value,
            "impact": round(impact, 4), "confidence": f.confidence, "weight": round(w, 4),
            "repeat_index": k, "repeats_in_call": counts[f.policy_id],
        })
    score = round(100 * (1 - prod_exp), 2)
    worst = round(100 * (1 - prod_worst), 2)
    tier = tier_for(score, settings)
    floor = None
    if any(f.is_violation and f.severity == Severity.CRITICAL and f.method == DetectionMethod.DETERMINISTIC
           for f in findings):
        want = r.deterministic_critical_floor
        if not tier_at_least(tier, want):
            tier = want
            floor = f"deterministic CRITICAL violation forces tier >= {want.value}"
    return RiskBreakdown(score=score, worst_case_score=worst, tier=tier, contributions=contributions, floor_applied=floor)
