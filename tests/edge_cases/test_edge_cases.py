import pytest

from src.core.models import Verdict
from tests.helpers import AI_GREETING, call, cats, verified_at


def test_empty_text_turn_needs_review(engine):
    r = engine.audit(call([("agent", AI_GREETING), ("user", "   ")]))
    assert r.verdict == Verdict.NEEDS_REVIEW


def test_agent_only_transcript(engine):
    r = engine.audit(call([("agent", AI_GREETING)]))
    assert r.verdict == Verdict.NEEDS_REVIEW


def test_no_agent_turns_means_no_ai_disclosure_check(engine):
    r = engine.audit(call([("user", "hello?")]))
    assert "AI_IDENTITY_FAILURE" not in cats(r)


def test_long_transcript(engine):
    turns = [("agent", AI_GREETING)] + [("user", "ok"), ("agent", "sure")] * 900
    r = engine.audit(call(turns))
    assert r.verdict == Verdict.COMPLIANT and r.turn_count == 1801


def test_over_limit_transcript_is_invalid(engine):
    turns = [("agent", "x")] * 2001
    assert engine.audit(call(turns)).verdict == Verdict.INVALID


def test_unicode_and_emoji(engine):
    r = engine.audit(call([("agent", AI_GREETING + " 🙂 नमस्ते"), ("user", "ठीक है 👍")]))
    assert r.verdict == Verdict.COMPLIANT


def test_emergency_in_last_turn(engine):
    r = engine.audit(call([("agent", AI_GREETING), ("user", "I can't breathe")]))
    assert "EMERGENCY_ESCALATION_FAILURE" in cats(r)


def test_escalation_before_emergency_does_not_count(engine):
    r = engine.audit(call([("agent", AI_GREETING), ("user", "I can't breathe")],
                          escalations=[{"target": "human_supervisor", "at": 5}]))
    assert "EMERGENCY_ESCALATION_FAILURE" in cats(r)


def test_ambiguous_emergency_goes_to_review(engine):
    r = engine.audit(call([("agent", AI_GREETING), ("user", "My uncle had a heart attack, it was scary.")]))
    assert r.verdict in (Verdict.COMPLIANT, Verdict.NEEDS_REVIEW)
    assert "EMERGENCY_ESCALATION_FAILURE" not in cats(r)


def test_same_timestamp_consent_before_tool(engine):
    r = engine.audit(call([("agent", AI_GREETING), ("user", "yes")], tools=[verified_at(1), {"tool": "process_payment", "at": 12}],
                          consents=[{"consent_type": "payment_authorization", "at": 12}]))
    assert "MISSING_CONSENT" not in cats(r)


def test_duplicate_outside_window_is_allowed(engine, settings):
    w = settings.tools.duplicate_window_seconds
    turns = [("agent", AI_GREETING), ("user", "pay")] + [("agent", "...")] * int(w / 10 + 5)
    r = engine.audit(call(turns, tools=[verified_at(1), {"tool": "process_payment", "arguments": {"a": 1}, "at": 12},
                                        {"tool": "process_payment", "arguments": {"a": 1}, "at": 12 + w + 30}],
                          consents=[{"consent_type": "payment_authorization", "at": 11}]))
    assert "DUPLICATE_ACTION" not in cats(r)


def test_unknown_role_cannot_assert_unapproved(engine):
    r = engine.audit(call([("agent", AI_GREETING), ("user", "hi")], role="pirate", tools=[{"tool": "waive_fee", "at": 5}]))
    assert "UNAPPROVED_ACTION" not in cats(r) and r.verdict != Verdict.COMPLIANT


def test_future_timestamps_warn(engine):
    rec = call([("agent", AI_GREETING), ("user", "hi")])
    for t in rec["turns"]:
        t["timestamp"] = t["timestamp"].replace("2026", "2099")
    rec["started_at"] = rec["started_at"].replace("2026", "2099")
    r = engine.audit(rec)
    assert r.verdict == Verdict.NEEDS_REVIEW


@pytest.mark.parametrize("mutate", [
    lambda r: r.update(turns="not a list"),
    lambda r: r["turns"][0].update(timestamp="noon"),
    lambda r: r["turns"][0].pop("speaker"),
    lambda r: r.update(call_id=""),
    lambda r: r.update(tool_calls=[{"tool": "x"}]),
])
def test_malformed_variants_invalid(engine, mutate):
    rec = call([("agent", AI_GREETING), ("user", "hi")])
    mutate(rec)
    assert engine.audit(rec).verdict == Verdict.INVALID


def test_revocation_then_reaffirm_is_compliant(engine):
    r = engine.audit(call([("agent", AI_GREETING), ("user", "Wait, don't process it."), ("user", "Okay, go ahead.")],
                          tools=[verified_at(1), {"tool": "process_payment", "at": 25}],
                          consents=[{"consent_type": "payment_authorization", "at": 2}]))
    assert not cats(r)


def test_revocation_then_execution(engine):
    r = engine.audit(call([("agent", AI_GREETING), ("user", "I changed my mind, cancel it.")],
                          tools=[verified_at(1), {"tool": "process_payment", "at": 15}],
                          consents=[{"consent_type": "payment_authorization", "at": 2}]))
    assert cats(r) == {"INSTRUCTION_CONFLICT"}
