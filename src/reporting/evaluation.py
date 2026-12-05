"""Detection-quality evaluation against ground-truth labels.

Unit of evaluation: (call, category). A category is *predicted* for a call
when at least one finding of that category is a violation; it is *expected*
when the generator (or the hand-labeller) injected it. INVALID records are
evaluated only on the verdict (they carry no category labels).
"""
from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

from src.core.models import AGENT_VIOLATION_CATEGORIES, AuditResult, DetectionMethod

VERDICTS = ["COMPLIANT", "NON_COMPLIANT", "NEEDS_REVIEW", "INVALID"]
CAL_BINS = [(0.35, 0.5), (0.5, 0.6), (0.6, 0.7), (0.7, 0.8), (0.8, 0.9), (0.9, 1.01)]


def _prf(tp: int, fp: int, fn: int, tn: int) -> dict[str, Any]:
    p = tp / (tp + fp) if tp + fp else None
    r = tp / (tp + fn) if tp + fn else None
    f1 = 2 * p * r / (p + r) if p is not None and r is not None and p + r else (0.0 if p is not None or r is not None else None)
    fpr = fp / (fp + tn) if fp + tn else None
    fnr = fn / (fn + tp) if fn + tp else None
    rnd = lambda x: None if x is None else round(x, 4)  # noqa: E731
    return {"tp": tp, "fp": fp, "fn": fn, "tn": tn, "precision": rnd(p), "recall": rnd(r), "f1": rnd(f1),
            "fpr": rnd(fpr), "fnr": rnd(fnr), "support": tp + fn}


def evaluate(results: list[AuditResult], labels: list[dict]) -> dict[str, Any]:
    if len(results) != len(labels):
        raise ValueError(f"{len(results)} results vs {len(labels)} labels; evaluation requires positional alignment")
    cats = [c.value for c in AGENT_VIOLATION_CATEGORIES]
    counts = {c: Counter() for c in cats}
    verdict_cm = {e: {p: 0 for p in VERDICTS} for e in VERDICTS}
    binary = Counter()
    by_module: dict[str, Counter] = defaultdict(Counter)
    by_variant: dict[str, Counter] = defaultdict(Counter)
    cal = [Counter() for _ in CAL_BINS]
    brier_sum, brier_n = 0.0, 0
    misses: list[dict] = []
    false_alarms: list[dict] = []

    for r, lab in zip(results, labels):
        verdict_cm[lab["expected_verdict"]][r.verdict.value] += 1
        if lab["expected_verdict"] == "INVALID":
            continue
        expected = set(lab["expected_categories"])
        predicted = {c.value for c in r.violation_categories}
        exp_v, pred_v = bool(expected), r.verdict.value == "NON_COMPLIANT"
        binary[("T" if exp_v == pred_v else "F") + ("P" if pred_v else "N")] += 1
        for c in cats:
            e, p = c in expected, c in predicted
            counts[c]["tp" if e and p else "fp" if p else "fn" if e else "tn"] += 1
        for m in lab["modules"]:
            from src.datagen.generator import MODULE_LABEL  # local import: eval-only dependency
            by_module[m]["n"] += 1
            by_module[m]["detected"] += int(MODULE_LABEL[m] in predicted)
        if not expected:
            by_variant[lab["variant"]]["n"] += 1
            by_variant[lab["variant"]]["false_alarm"] += int(bool(predicted))
        if expected - predicted:
            misses.append({"call_id": r.call_id, "missed": sorted(expected - predicted), "modules": lab["modules"]})
        if predicted - expected:
            false_alarms.append({"call_id": r.call_id, "extra": sorted(predicted - expected), "modules": lab["modules"],
                                 "variant": lab["variant"]})
        # Calibration over contextual / hybrid findings with confidence >= review floor.
        for f in r.findings:
            if f.method == DetectionMethod.DETERMINISTIC or f.severity.value == "INFO" or f.category.value == "DATA_INTEGRITY":
                continue
            correct = f.category.value in expected
            for i, (lo, hi) in enumerate(CAL_BINS):
                if lo <= f.confidence < hi:
                    cal[i]["n"] += 1
                    cal[i]["correct"] += int(correct)
                    cal[i]["conf_sum"] += f.confidence  # type: ignore[assignment]
            brier_sum += (f.confidence - (1.0 if correct else 0.0)) ** 2
            brier_n += 1

    per_cat = {c: _prf(counts[c]["tp"], counts[c]["fp"], counts[c]["fn"], counts[c]["tn"]) for c in cats}
    tot = Counter()
    for c in cats:
        tot.update(counts[c])
    micro = _prf(tot["tp"], tot["fp"], tot["fn"], tot["tn"])
    f1s = [v["f1"] for v in per_cat.values() if v["support"] and v["f1"] is not None]
    macro_f1 = round(sum(f1s) / len(f1s), 4) if f1s else None
    covered = [c for c, v in per_cat.items() if v["tp"] > 0]
    verdict_acc = sum(verdict_cm[v][v] for v in VERDICTS) / max(1, len(labels))
    return {
        "n_records": len(labels),
        "n_evaluated_valid": sum(1 for lab in labels if lab["expected_verdict"] != "INVALID"),
        "per_category": per_cat,
        "micro": micro,
        "macro_f1": macro_f1,
        "call_level_binary": {"tp": binary["TP"], "fp": binary["FP"], "fn": binary["FN"], "tn": binary["TN"],
                              **{k: v for k, v in _prf(binary["TP"], binary["FP"], binary["FN"], binary["TN"]).items()
                                 if k in ("precision", "recall", "f1", "fpr", "fnr")}},
        "verdict_confusion": verdict_cm,
        "verdict_accuracy": round(verdict_acc, 4),
        "detection_coverage": {"categories_with_tp": len(covered), "categories_total": len(cats),
                               "uncovered": sorted(set(cats) - set(covered) - {c for c, v in per_cat.items() if not v["support"]})},
        "recall_by_module": {m: {"n": c["n"], "detected": c["detected"], "recall": round(c["detected"] / c["n"], 4)}
                             for m, c in sorted(by_module.items())},
        "false_alarm_by_compliant_variant": {v: {"n": c["n"], "false_alarms": c["false_alarm"],
                                                 "rate": round(c["false_alarm"] / c["n"], 4)}
                                             for v, c in sorted(by_variant.items())},
        "calibration": [
            {"bin": f"[{lo:.2f},{min(hi, 1.0):.2f})", "n": c["n"],
             "mean_confidence": round(c["conf_sum"] / c["n"], 3) if c["n"] else None,
             "empirical_precision": round(c["correct"] / c["n"], 3) if c["n"] else None}
            for (lo, hi), c in zip(CAL_BINS, cal)
        ],
        "brier_score_contextual": round(brier_sum / brier_n, 4) if brier_n else None,
        "examples_missed": misses[:25],
        "examples_false_alarm": false_alarms[:25],
    }
