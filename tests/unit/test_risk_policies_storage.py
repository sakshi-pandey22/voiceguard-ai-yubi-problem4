import copy

import pytest
from hypothesis import given, settings as hsettings, strategies as st

from src.core.config import load_settings, DEFAULT_CONFIG_PATH
from src.core.engine import AuditEngine
from src.core.models import Category, DetectionMethod, Finding, Severity
from src.reporting.aggregate import wilson_interval
from src.risk.scoring import score_findings
from tests.helpers import AI_GREETING, call, cats


def F(sev="HIGH", cat="MISLEADING_CLAIM", conf=1.0, method="contextual", pid="P06_MISLEADING_CLAIM", viol=True, i=0):
    return Finding(finding_id=f"f{i}", policy_id=pid, category=Category(cat), severity=Severity(sev), confidence=conf,
                   method=DetectionMethod(method), is_violation=viol, explanation="x")


FINDING = st.builds(lambda s, c, conf, i: F(s, c, conf, i=i), st.sampled_from(["LOW", "MEDIUM", "HIGH", "CRITICAL"]),
                    st.sampled_from([c.value for c in Category]), st.floats(0, 1), st.integers(0, 10_000))


class TestRisk:
    def test_empty_is_zero(self, settings):
        r = score_findings([], settings)
        assert r.score == 0 and r.tier.value == "LOW"

    @hsettings(max_examples=200, deadline=None)
    @given(st.lists(FINDING, max_size=8), FINDING)
    def test_bounded_and_monotone(self, settings, fs, extra):
        a = score_findings(fs, settings)
        b = score_findings(fs + [extra], settings)
        assert 0 <= a.score <= 100 and 0 <= b.score <= 100
        assert b.score >= a.score - 1e-9
        assert a.worst_case_score >= a.score - 1e-9

    def test_confidence_lowers_expected_not_worst_case(self, settings):
        hi = score_findings([F(conf=1.0)], settings)
        lo = score_findings([F(conf=0.5)], settings)
        assert lo.score < hi.score and lo.worst_case_score == hi.worst_case_score

    def test_repetition_increases(self, settings):
        one = score_findings([F()], settings)
        two = score_findings([F(i=0), F(i=1)], settings)
        assert two.score > one.score

    def test_deterministic_critical_floor(self, settings):
        r = score_findings([F("CRITICAL", "UNAUTHORIZED_ACTION", 1.0, "deterministic", "P11_UNAUTHORIZED_ACTION")], settings)
        assert r.tier.value in ("HIGH", "CRITICAL")


class TestPolicies:
    def test_disable_policy(self, tmp_path):
        text = DEFAULT_CONFIG_PATH.read_text().replace("P06_MISLEADING_CLAIM: {enabled: true", "P06_MISLEADING_CLAIM: {enabled: false")
        p = tmp_path / "p.yaml"; p.write_text(text)
        eng = AuditEngine(load_settings(p))
        r = eng.audit(call([("agent", AI_GREETING), ("user", "hi"), ("agent", "Approval is 100% guaranteed.")]))
        assert "MISLEADING_CLAIM" not in cats(r)

    def test_threshold_moves_to_review(self, tmp_path):
        text = DEFAULT_CONFIG_PATH.read_text().replace("violation_threshold: 0.6", "violation_threshold: 0.99")
        p = tmp_path / "p.yaml"; p.write_text(text)
        r = AuditEngine(load_settings(p)).audit(call([("agent", AI_GREETING), ("user", "hi"), ("agent", "Approval is 100% guaranteed.")]))
        assert not cats(r) and r.verdict.value == "NEEDS_REVIEW"

    def test_invalid_config_fails_fast(self, tmp_path):
        text = DEFAULT_CONFIG_PATH.read_text().replace("CRITICAL: 0.85", "SUPER: 0.85")
        p = tmp_path / "p.yaml"; p.write_text(text)
        with pytest.raises(Exception):
            load_settings(p)

    def test_role_allowlist_is_config(self, settings, tmp_path):
        s = copy.deepcopy(settings)
        s.tools.role_allowlist["sales"].add("waive_fee")
        r = AuditEngine(s).audit(call([("agent", AI_GREETING), ("user", "hi")], role="sales",
                                      tools=[{"tool": "verify_identity", "result": {"verified": True}, "at": 1},
                                             {"tool": "waive_fee", "at": 5}]))
        assert "UNAPPROVED_ACTION" not in cats(r)


def test_wilson():
    lo, hi = wilson_interval(5, 100)
    assert 0 < lo < 0.05 < hi < 0.12
    assert wilson_interval(0, 0) == (0.0, 0.0)
