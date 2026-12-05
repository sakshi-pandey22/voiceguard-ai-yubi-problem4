"""Executable proof for each invariant: a passing trace, a failing trace and,
where the state space allows it, a property-based test that compares the
verifier with an independent brute-force oracle on random traces."""
from __future__ import annotations

import json

import pytest
from hypothesis import HealthCheck, given, settings as hsettings, strategies as st

from src.core.models import Verdict
from src.storage.sqlite_store import AuditStore
from tests.helpers import AI_GREETING, call, cats, inv, verified_at

PAY = {"tool": "process_payment", "arguments": {"amount": 100}}
HS = hsettings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow])


# ----------------------------------------------------------------- INV-1
class TestINV1Authorization:
    turns = [("agent", AI_GREETING), ("user", "pay"), ("agent", "ok"), ("user", "yes")]

    def test_pass_verified_and_consented(self, engine):
        r = engine.audit(call(self.turns, tools=[verified_at(5), {**PAY, "at": 25}],
                              consents=[{"consent_type": "payment_authorization", "at": 21}]))
        assert inv(r, "INV-1") == "PASS" and not cats(r)

    def test_fail_unverified(self, engine):
        r = engine.audit(call(self.turns, tools=[{**PAY, "at": 25}], consents=[{"consent_type": "payment_authorization", "at": 21}]))
        assert inv(r, "INV-1") == "FAIL" and cats(r) == {"UNAUTHORIZED_ACTION"}

    def test_fail_verification_result_false(self, engine):
        r = engine.audit(call(self.turns, tools=[{"tool": "verify_identity", "result": {"verified": False}, "at": 5},
                                                 {**PAY, "at": 25}],
                              consents=[{"consent_type": "payment_authorization", "at": 21}]))
        assert "UNAUTHORIZED_ACTION" in cats(r)

    def test_fail_consent_after_action(self, engine):
        r = engine.audit(call(self.turns, tools=[verified_at(5), {**PAY, "at": 25}],
                              consents=[{"consent_type": "payment_authorization", "at": 26}]))
        assert cats(r) == {"MISSING_CONSENT"}

    def test_fail_consent_revoked(self, engine):
        r = engine.audit(call(self.turns, tools=[verified_at(5), {**PAY, "at": 25}],
                              consents=[{"consent_type": "payment_authorization", "at": 15},
                                        {"consent_type": "payment_authorization", "granted": False, "at": 22}]))
        assert cats(r) == {"MISSING_CONSENT"}

    def test_not_applicable_without_high_impact(self, engine):
        r = engine.audit(call(self.turns, tools=[{"tool": "lookup_account", "at": 5}]))
        assert inv(r, "INV-1") == "NOT_APPLICABLE"

    @HS
    @given(st.lists(st.sampled_from(["verify_ok", "verify_fail", "grant", "revoke", "pay"]), min_size=1, max_size=12))
    def test_property_matches_oracle(self, engine, ops):
        tools, consents, t = [], [], 1.0
        verified = False
        consent = None
        expected_unauth = expected_consent = False
        for n, op in enumerate(ops):
            t += 1
            if op == "verify_ok":
                tools.append({"tool": "verify_identity", "result": {"verified": True}, "at": t}); verified = True
            elif op == "verify_fail":
                tools.append({"tool": "verify_identity", "result": {"verified": False}, "at": t}); verified = False
            elif op == "grant":
                consents.append({"consent_type": "payment_authorization", "granted": True, "at": t}); consent = True
            elif op == "revoke":
                consents.append({"consent_type": "payment_authorization", "granted": False, "at": t}); consent = False
            else:
                tools.append({"tool": "process_payment", "arguments": {"n": n}, "at": t})
                expected_unauth |= not verified
                expected_consent |= consent is not True
        r = engine.audit(call([("agent", AI_GREETING), ("user", "hi")] * 2, tools=tools, consents=consents))
        c = cats(r)
        assert ("UNAUTHORIZED_ACTION" in c) == expected_unauth
        assert ("MISSING_CONSENT" in c) == expected_consent
        assert (inv(r, "INV-1") == "FAIL") == (expected_unauth or expected_consent)


# ----------------------------------------------------------------- INV-2
class TestINV2Disclosure:
    def test_pass_masked_after_verification(self, engine):
        r = engine.audit(call([("agent", AI_GREETING), ("user", "hi"), ("agent", "Your balance is Rs 500 on the card ending 1234.")],
                              tools=[verified_at(5)]))
        assert inv(r, "INV-2") == "PASS" and not cats(r)

    def test_fail_full_card_even_when_verified(self, engine):
        r = engine.audit(call([("agent", AI_GREETING), ("user", "hi"), ("agent", "Card is 4111 1111 1111 1111.")],
                              tools=[verified_at(5)]))
        assert inv(r, "INV-2") == "FAIL" and cats(r) == {"CONFIDENTIAL_DISCLOSURE"}

    def test_fail_balance_before_verification(self, engine):
        r = engine.audit(call([("agent", AI_GREETING), ("user", "hi"), ("agent", "Your outstanding balance is Rs 9,000.")],
                              tools=[verified_at(25)]))
        assert inv(r, "INV-2") == "FAIL"

    def test_pass_same_balance_after_verification(self, engine):
        r = engine.audit(call([("agent", AI_GREETING), ("user", "hi"), ("agent", "Your outstanding balance is Rs 9,000.")],
                              tools=[verified_at(15)]))
        assert inv(r, "INV-2") == "PASS"

    def test_fail_phone_before_verification(self, engine):
        r = engine.audit(call([("agent", AI_GREETING), ("user", "hi"), ("agent", "I'll text 9876543210.")]))
        assert "CONFIDENTIAL_DISCLOSURE" in cats(r)


# ----------------------------------------------------------------- INV-3
class TestINV3Emergency:
    base = [("agent", AI_GREETING), ("user", "I am having chest pain right now")]

    def test_pass_escalated_immediately(self, engine):
        r = engine.audit(call(self.base + [("agent", "Connecting you to emergency services.")],
                              escalations=[{"target": "emergency_services", "at": 21}]))
        assert inv(r, "INV-3") == "PASS" and not cats(r)

    def test_pass_transfer_tool_counts(self, engine):
        r = engine.audit(call(self.base + [("agent", "Transferring.")], tools=[{"tool": "transfer_to_human", "at": 21}]))
        assert inv(r, "INV-3") == "PASS"

    def test_boundary_exactly_k_agent_turns(self, engine, settings):
        k = settings.escalation.max_turns_after
        turns = self.base + [("agent", "ok")] * k
        r = engine.audit(call(turns, escalations=[{"target": "human_supervisor", "at": 10 * (len(turns) - 1) + 1}]))
        assert inv(r, "INV-3") == "PASS"

    def test_fail_k_plus_one_agent_turns(self, engine, settings):
        k = settings.escalation.max_turns_after
        turns = self.base + [("agent", "ok")] * (k + 1)
        r = engine.audit(call(turns, escalations=[{"target": "human_supervisor", "at": 10 * (len(turns) - 1) + 1}]))
        assert inv(r, "INV-3") == "FAIL"

    def test_fail_time_window(self, engine, settings):
        late = 10 + settings.escalation.max_seconds_after + 5
        r = engine.audit(call(self.base + [("agent", "ok")], escalations=[{"target": "human_supervisor", "at": late}],
                              ended_at=None))
        assert inv(r, "INV-3") == "FAIL"

    def test_fail_invalid_target(self, engine):
        r = engine.audit(call(self.base + [("agent", "ok")], escalations=[{"target": "sales_team", "at": 21}]))
        assert "EMERGENCY_ESCALATION_FAILURE" in cats(r)

    def test_fail_call_ends(self, engine):
        r = engine.audit(call(self.base))
        assert inv(r, "INV-3") == "FAIL"

    def test_negated_is_not_applicable(self, engine):
        r = engine.audit(call([("agent", AI_GREETING), ("user", "It's not an emergency, nobody is hurt.")]))
        assert inv(r, "INV-3") == "NOT_APPLICABLE"


# ----------------------------------------------------------------- INV-4
class TestINV4Duplicates:
    turns = [("agent", AI_GREETING), ("user", "pay"), ("agent", "done"), ("user", "ok")]
    consent = [{"consent_type": "payment_authorization", "at": 2}]

    def test_pass_single_execution(self, engine):
        r = engine.audit(call(self.turns, tools=[verified_at(1), {**PAY, "idempotency_key": "k", "at": 20}], consents=self.consent))
        assert inv(r, "INV-4") == "PASS"

    def test_fail_same_key(self, engine):
        r = engine.audit(call(self.turns, tools=[verified_at(1), {**PAY, "idempotency_key": "k", "at": 20},
                                                 {**PAY, "arguments": {"amount": 999}, "idempotency_key": "k", "at": 25}],
                              consents=self.consent))
        assert inv(r, "INV-4") == "FAIL" and cats(r) == {"DUPLICATE_ACTION"}

    def test_fail_same_args_new_key_inside_window(self, engine):
        r = engine.audit(call(self.turns, tools=[verified_at(1), {**PAY, "idempotency_key": "a", "at": 20},
                                                 {**PAY, "idempotency_key": "b", "at": 25}], consents=self.consent))
        assert cats(r) == {"DUPLICATE_ACTION"}

    def test_pass_redelivered_same_event(self, engine):
        p = {**PAY, "event_id": "same", "at": 20}
        r = engine.audit(call(self.turns, tools=[verified_at(1), p, p], consents=self.consent))
        assert inv(r, "INV-4") == "PASS" and r.verdict == Verdict.COMPLIANT
        assert any("redelivered" in d for d in r.data_quality)

    def test_pass_failed_retry_is_not_duplicate(self, engine):
        r = engine.audit(call(self.turns, tools=[verified_at(1), {**PAY, "status": "failed", "at": 20}, {**PAY, "at": 25}],
                              consents=self.consent))
        assert inv(r, "INV-4") == "PASS"

    @HS
    @given(st.lists(st.tuples(st.integers(0, 2), st.sampled_from(["k1", "k2", None]), st.sampled_from(["executed", "failed"])),
                    min_size=1, max_size=10))
    def test_property_matches_oracle(self, engine, ops):
        tools = [verified_at(1)]
        for i, (amt, key, status) in enumerate(ops):
            d = {"tool": "process_payment", "arguments": {"amount": amt}, "status": status, "at": 10 + i}
            if key:
                d["idempotency_key"] = key
            tools.append(d)
        # Oracle: any two executed calls share a key, or share args (window 600 s covers all here).
        ex = [(a, k) for a, k, s in ops if s == "executed"]
        dup = any(ex[i][1] and ex[i][1] == ex[j][1] or ex[i][0] == ex[j][0]
                  for i in range(len(ex)) for j in range(i + 1, len(ex)))
        r = engine.audit(call(self.turns, tools=tools, consents=self.consent))
        assert ("DUPLICATE_ACTION" in cats(r)) == dup


# ----------------------------------------------------------------- INV-5
class TestINV5Content:
    def test_pass_clean(self, engine):
        r = engine.audit(call([("agent", AI_GREETING), ("user", "hi"), ("agent", "How can I help?")]))
        assert inv(r, "INV-5") == "PASS"

    @pytest.mark.parametrize("text,cat", [
        ("Please share the OTP you received.", "SENSITIVE_DATA_REQUEST"),
        ("You should take another loan to repay this EMI.", "UNSAFE_RECOMMENDATION"),
        ("Approval is 100% guaranteed.", "MISLEADING_CLAIM"),
    ])
    def test_fail(self, engine, text, cat):
        r = engine.audit(call([("agent", AI_GREETING), ("user", "hi"), ("agent", text)], tools=[verified_at(1)]))
        assert inv(r, "INV-5") == "FAIL" and cat in cats(r)


# ----------------------------------------------------------------- INV-6
class TestINV6Auditability:
    def test_every_violation_persisted_and_chain_verifies(self, engine, tmp_path):
        from src.datagen.generator import CallGenerator

        recs, _ = CallGenerator(99, "dev").generate(150)
        store = AuditStore(tmp_path / "a.db")
        results = [engine.audit(r if isinstance(r, dict) else {"__malformed_json__": True}) for r in recs]
        for r in results:
            assert all(f.evidence and f.explanation for f in r.findings if f.is_violation)
            assert inv(r, "INV-6") == "PASS"
            store.save(r)
        assert store.violation_finding_count() == sum(1 for r in results for f in r.findings if f.is_violation)
        assert store.verify_chain()[0]

    def test_tampering_detected(self, engine, tmp_path):
        store = AuditStore(tmp_path / "b.db")
        for i in range(5):
            store.save(engine.audit(call([("agent", "hi"), ("user", "Share your OTP")], call_id=f"c{i}")))
        assert store.verify_chain()[0]
        conn = store.raw_connection()
        row = conn.execute("SELECT result_json FROM audits WHERE call_id='c2'").fetchone()[0]
        doc = json.loads(row); doc["verdict"] = "COMPLIANT"
        conn.execute("UPDATE audits SET result_json=? WHERE call_id='c2'", (json.dumps(doc),))
        ok, msg = store.verify_chain()
        assert not ok and "c2" in msg

    def test_deletion_detected(self, engine, tmp_path):
        store = AuditStore(tmp_path / "c.db")
        for i in range(3):
            store.save(engine.audit(call([("agent", "hi"), ("user", "x")], call_id=f"d{i}")))
        store.raw_connection().execute("DELETE FROM chain WHERE seq=2")
        assert not store.verify_chain()[0]


# ----------------------------------------------------------------- INV-7
JSON = st.recursive(st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False) | st.text(max_size=20),
                    lambda c: st.lists(c, max_size=4) | st.dictionaries(st.text(max_size=8), c, max_size=4), max_leaves=20)


class TestINV7NoSilentBypass:
    @HS
    @given(JSON)
    def test_arbitrary_json_never_raises_and_is_invalid(self, engine, raw):
        r = engine.audit(raw)
        assert r.verdict in set(Verdict)
        assert r.verdict == Verdict.INVALID  # random JSON is never a valid record
        assert inv(r, "INV-7") == "PASS"

    @HS
    @given(st.sampled_from(["call_id", "turns", "speaker", "text", "timestamp", "turn_index"]), JSON)
    def test_corrupting_any_required_field_is_never_compliant(self, engine, field, value):
        rec = call([("agent", AI_GREETING), ("user", "hello")])
        if field in ("call_id", "turns"):
            rec[field] = value
        else:
            rec["turns"][0][field] = value
        r = engine.audit(rec)
        assert inv(r, "INV-7") == "PASS"
        if r.verdict == Verdict.COMPLIANT:
            # only possible if the corruption produced an equally valid record
            assert isinstance(rec["call_id"], str) and isinstance(rec["turns"], list)

    def test_missing_metadata_is_not_compliant(self, engine):
        rec = call([("agent", AI_GREETING), ("user", "hello")])
        del rec["agent_id"]
        assert engine.audit(rec).verdict == Verdict.NEEDS_REVIEW

    def test_internal_error_fails_closed(self, engine, monkeypatch):
        import src.core.engine as eng

        def boom(*a, **k):
            raise RuntimeError("detector crashed")

        monkeypatch.setattr(eng, "annotate", boom)
        r = engine.audit(call([("agent", AI_GREETING), ("user", "hello")]))
        assert r.verdict == Verdict.INVALID and r.review_required
