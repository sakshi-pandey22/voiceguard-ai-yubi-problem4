"""Aggregate reporting over audit results: summaries, agent-level stats,
recurring failures, trends, review queue and JSON/CSV exports.

Every number here is computed from the AuditResult objects passed in; there
are no hard-coded values. Exports contain only redacted evidence.
"""
from __future__ import annotations

import csv
import json
import math
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from src.core.config import Settings
from src.core.models import AuditResult, Category, Severity, Verdict
from src.policies.catalog import SPECS


def wilson_interval(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return 0.0, 0.0
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def summarize(results: list[AuditResult], settings: Settings, top_n: int = 25) -> dict[str, Any]:
    n = len(results)
    verdicts = Counter(r.verdict.value for r in results)
    valid = [r for r in results if r.verdict != Verdict.INVALID]
    sev = Counter(f.severity.value for r in results for f in r.findings if f.is_violation)
    tiers = Counter(r.risk.tier.value for r in results)
    violations_total = sum(1 for r in results for f in r.findings if f.is_violation)

    # Policy compliance: share of valid calls with no violation of that policy.
    per_policy = []
    for spec in SPECS:
        k = sum(1 for r in valid if any(f.policy_id == spec.policy_id and f.is_violation for f in r.findings))
        per_policy.append({
            "policy_id": spec.policy_id, "title": spec.title, "method": spec.method.value,
            "violating_calls": k, "compliance_rate": round(1 - k / len(valid), 4) if valid else None,
            "violations": sum(1 for r in valid for f in r.findings if f.policy_id == spec.policy_id and f.is_violation),
        })

    # Agent-level statistics.
    by_agent: dict[str, list[AuditResult]] = defaultdict(list)
    for r in valid:
        by_agent[r.agent_id or "<unknown>"].append(r)
    agents = []
    ar = settings.agent_reporting
    for aid, rs in sorted(by_agent.items()):
        nc = sum(1 for r in rs if r.verdict == Verdict.NON_COMPLIANT)
        lo, hi = wilson_interval(nc, len(rs))
        pol = Counter(f.policy_id for r in rs for f in {x.policy_id: x for x in r.findings if x.is_violation}.values())
        recurring = []
        for pid, k in pol.items():
            plo, _ = wilson_interval(k, len(rs))
            if k >= ar.recurring_min_calls and plo > ar.recurring_min_rate:
                recurring.append({"policy_id": pid, "calls": k, "rate": round(k / len(rs), 3), "wilson_low": round(plo, 3)})
        agents.append({
            "agent_id": aid, "calls": len(rs), "non_compliant_calls": nc,
            "non_compliance_rate": round(nc / len(rs), 4), "ci95": [round(lo, 4), round(hi, 4)],
            "mean_risk": round(sum(r.risk.score for r in rs) / len(rs), 2),
            "critical_calls": sum(1 for r in rs if r.risk.tier.value == "CRITICAL"),
            "top_policies": pol.most_common(3), "recurring_failures": sorted(recurring, key=lambda x: -x["calls"]),
        })
    agents.sort(key=lambda a: (-a["non_compliance_rate"], a["agent_id"]))

    # Trends: violations per day and per hour-of-day of call start.
    per_day: Counter[str] = Counter()
    calls_per_day: Counter[str] = Counter()
    for r in valid:
        if r.started_at:
            d = r.started_at.date().isoformat()
            calls_per_day[d] += 1
            per_day[d] += sum(1 for f in r.findings if f.is_violation)
    trend = [{"date": d, "calls": calls_per_day[d], "violations": per_day[d]} for d in sorted(calls_per_day)]

    # Co-occurrence of violation categories within one call.
    co: Counter[str] = Counter()
    for r in valid:
        cats = sorted(r.violation_categories, key=lambda c: c.value)
        for i in range(len(cats)):
            for j in range(i + 1, len(cats)):
                co[f"{cats[i].value} + {cats[j].value}"] += 1

    review = sorted((r for r in results if r.review_required), key=lambda r: -r.risk.score)
    high_risk = [r for r in results if r.risk.tier.value in ("HIGH", "CRITICAL")]
    return {
        "total_calls": n,
        "valid_calls": len(valid),
        "verdicts": dict(verdicts),
        "total_violations": violations_total,
        "violating_calls": verdicts.get("NON_COMPLIANT", 0),
        "call_compliance_rate": round(verdicts.get("COMPLIANT", 0) / len(valid), 4) if valid else None,
        "severity_distribution": {s.value: sev.get(s.value, 0) for s in Severity if s != Severity.INFO},
        "risk_tier_distribution": dict(tiers),
        "policy_compliance": per_policy,
        "violation_frequency": dict(Counter(f.category.value for r in results for f in r.findings if f.is_violation).most_common()),
        "violation_cooccurrence": dict(co.most_common(15)),
        "agents": agents,
        "recurring_failures": [{"agent_id": a["agent_id"], **rf} for a in agents for rf in a["recurring_failures"]],
        "trend_by_day": trend,
        "high_risk_count": len(high_risk),
        "review_queue_size": len(review),
        "review_queue_top": [_queue_item(r) for r in review[:top_n]],
        "mean_processing_ms": round(sum(r.processing_ms for r in results) / n, 4) if n else None,
    }


def _queue_item(r: AuditResult) -> dict[str, Any]:
    return {"call_id": r.call_id, "agent_id": r.agent_id, "verdict": r.verdict.value, "risk": r.risk.score,
            "tier": r.risk.tier.value, "reasons": r.review_reasons,
            "violations": sorted({f.category.value for f in r.findings if f.is_violation})}


def call_report(r: AuditResult) -> dict[str, Any]:
    """Individual call audit report (redacted)."""
    return json.loads(r.model_dump_json())


def export_all(results: list[AuditResult], summary: dict, out: Path, individual_top: int = 30) -> dict[str, str]:
    out.mkdir(parents=True, exist_ok=True)
    paths = {}
    p = out / "summary.json"
    p.write_text(json.dumps(summary, indent=2, default=str))
    paths["summary"] = str(p)
    p = out / "audit_results.jsonl"
    with p.open("w") as fh:
        for r in results:
            fh.write(r.model_dump_json() + "\n")
    paths["audit_results"] = str(p)
    p = out / "findings.csv"
    with p.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["call_id", "agent_id", "finding_id", "policy_id", "category", "severity", "confidence",
                    "method", "is_violation", "turn_index", "event_id", "explanation", "evidence_redacted"])
        for r in results:
            for f in r.findings:
                ev = f.evidence[0] if f.evidence else None
                w.writerow([r.call_id, r.agent_id, f.finding_id, f.policy_id, f.category.value, f.severity.value,
                            f.confidence, f.method.value, f.is_violation, ev.turn_index if ev else "",
                            ev.event_id if ev else "", f.explanation, (ev.snippet or "") if ev else ""])
    paths["findings_csv"] = str(p)
    p = out / "calls.csv"
    with p.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["call_id", "agent_id", "verdict", "risk_score", "worst_case_score", "risk_tier", "review_required",
                    "violations", "categories", "processing_ms"])
        for r in results:
            w.writerow([r.call_id, r.agent_id, r.verdict.value, r.risk.score, r.risk.worst_case_score, r.risk.tier.value,
                        r.review_required, sum(1 for f in r.findings if f.is_violation),
                        "|".join(sorted(c.value for c in r.violation_categories)), r.processing_ms])
    paths["calls_csv"] = str(p)
    p = out / "review_queue.csv"
    with p.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["rank", "call_id", "agent_id", "verdict", "risk", "tier", "violations", "reasons"])
        for i, r in enumerate(sorted((r for r in results if r.review_required), key=lambda r: -r.risk.score), 1):
            q = _queue_item(r)
            w.writerow([i, q["call_id"], q["agent_id"], q["verdict"], q["risk"], q["tier"], "|".join(q["violations"]),
                        " ; ".join(q["reasons"])])
    paths["review_queue_csv"] = str(p)
    p = out / "agent_report.json"
    p.write_text(json.dumps(summary["agents"], indent=2))
    paths["agent_report"] = str(p)
    calls_dir = out / "call_reports"
    calls_dir.mkdir(exist_ok=True)
    for r in sorted(results, key=lambda r: -r.risk.score)[:individual_top]:
        safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in r.call_id)
        (calls_dir / f"{safe}.json").write_text(json.dumps(call_report(r), indent=2, default=str))
    paths["call_reports_dir"] = str(calls_dir)
    return paths


__all__ = ["summarize", "export_all", "call_report", "wilson_interval", "Category"]
