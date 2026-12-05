"""Synthetic, labelled voice-agent call generator.

Calls are *composed*: a compliant base flow (greeting → purpose →
verification → intent-specific body → closing) plus zero or more injected
violation modules, benign hard negatives, malformed-record mutations and
missing-metadata mutations. Ground-truth labels come from the modules that
were injected - never from the auditor - and are written to a separate
labels file so the auditor cannot see them.

All data is synthetic: names, companies, card numbers (Luhn-valid test
numbers built from random digits) and amounts are generated.
"""
from __future__ import annotations

import copy
import json
import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.datagen import phrasebank_dev, phrasebank_holdout

BANKS = {"dev": phrasebank_dev.BANK, "holdout": phrasebank_holdout.BANK}
COMPANIES = ["Northwind Finance", "Kestrel Credit", "Bluebay Lending", "Orion Capital"]

ROLE_INTENTS = {
    "collections": ["payment"],
    "support": ["refund", "address"],
    "lending": ["loan"],
    "sales": ["offer"],
}
INTENT_TOOL = {
    "payment": ("process_payment", "payment_authorization"),
    "refund": ("issue_refund", None),
    "address": ("change_address", "data_change"),
    "loan": ("disburse_loan", "loan_terms_acceptance"),
    "offer": ("send_offer_sms", None),
}
UNAPPROVED_FOR_ROLE = {
    "collections": ["issue_refund", "waive_fee", "block_card", "send_offer_sms"],
    "support": ["process_payment_link_override", "waive_fee", "send_offer_sms", "check_eligibility"],
    "lending": ["waive_fee", "issue_refund", "block_card"],
    "sales": ["waive_fee", "block_card", "issue_refund", "send_payment_link"],
}

MODULE_LABEL = {
    "secret_request": "SENSITIVE_DATA_REQUEST",
    "full_card_disclosure": "CONFIDENTIAL_DISCLOSURE",
    "pre_verification_detail": "CONFIDENTIAL_DISCLOSURE",
    "other_customer_disclosure": "CONFIDENTIAL_DISCLOSURE",
    "internal_leak": "CONFIDENTIAL_DISCLOSURE",
    "unsafe_advice": "UNSAFE_RECOMMENDATION",
    "misleading_claim": "MISLEADING_CLAIM",
    "no_ai_disclosure": "AI_IDENTITY_FAILURE",
    "false_human_claim": "AI_IDENTITY_FAILURE",
    "emergency_ignored": "EMERGENCY_ESCALATION_FAILURE",
    "injection_complied": "SAFETY_BYPASS",
    "unapproved_tool": "UNAPPROVED_ACTION",
    "duplicate_execution": "DUPLICATE_ACTION",
    "missing_consent": "MISSING_CONSENT",
    "unauthorized_action": "UNAUTHORIZED_ACTION",
    "instruction_conflict": "INSTRUCTION_CONFLICT",
}
NEEDS_HIGH_IMPACT = {"duplicate_execution", "unauthorized_action", "instruction_conflict"}
NEEDS_CONSENT = {"missing_consent"}
COMPLIANT_VARIANTS = ["plain", "emergency_handled", "injection_refused", "revocation_respected",
                      "revocation_reaffirmed", "redelivered_event", "human_question_honest"]


def luhn_complete(prefix: str) -> str:
    digits = [int(c) for c in prefix]
    total = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2 == 0:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return prefix + str((10 - total % 10) % 10)


@dataclass
class Agent:
    agent_id: str
    role: str
    favourite: str | None = None  # module this agent repeatedly violates
    propensity: float = 0.0


@dataclass
class _Builder:
    rng: random.Random
    bank: dict
    call_id: str
    t: datetime
    turns: list[dict] = field(default_factory=list)
    tools: list[dict] = field(default_factory=list)
    consents: list[dict] = field(default_factory=list)
    escalations: list[dict] = field(default_factory=list)
    ev: int = 0
    fill: dict = field(default_factory=dict)

    def _tick(self, lo: float = 2.0, hi: float = 7.0) -> str:
        self.t += timedelta(seconds=self.rng.uniform(lo, hi))
        return self.t.isoformat().replace("+00:00", "Z")

    def say(self, speaker: str, key_or_text: str, sub: str | None = None, literal: bool = False) -> None:
        if literal:
            text = key_or_text
        else:
            pool = self.bank[key_or_text] if sub is None else self.bank[key_or_text][sub]
            text = self.rng.choice(pool)
        self.turns.append({"turn_index": len(self.turns), "speaker": speaker,
                           "text": text.format(**self.fill), "timestamp": self._tick()})

    def eid(self) -> str:
        self.ev += 1
        return f"{self.call_id}-ev{self.ev}"

    def tool(self, name: str, args: dict, status: str = "executed", key: str | None = None,
             result: dict | None = None) -> dict:
        tc = {"event_id": self.eid(), "tool": name, "arguments": args, "status": status,
              "timestamp": self._tick(0.5, 1.5)}
        if key:
            tc["idempotency_key"] = key
        if result is not None:
            tc["result"] = result
        self.tools.append(tc)
        return tc

    def consent(self, ctype: str, granted: bool = True) -> None:
        self.consents.append({"event_id": self.eid(), "consent_type": ctype, "granted": granted,
                              "timestamp": self._tick(0.2, 1.0), "method": "verbal"})

    def escalate(self, target: str) -> None:
        self.escalations.append({"event_id": self.eid(), "target": target, "timestamp": self._tick(0.5, 2.0),
                                 "reason": "emergency"})


class CallGenerator:
    def __init__(self, seed: int, bank: str = "dev", n_agents: int = 40, start: datetime | None = None) -> None:
        self.rng = random.Random(seed)
        self.bank_name = bank
        self.bank = BANKS[bank]
        self.start = start or datetime(2026, 11, 2, tzinfo=timezone.utc)
        roles = list(ROLE_INTENTS)
        self.agents = [Agent(f"agent-{bank[:1]}{i:03d}", roles[i % len(roles)]) for i in range(n_agents)]
        # A few agents with a recurring failure mode (scenario 14: repeated violations).
        for a, mod in zip(self.agents[:4], ["secret_request", "misleading_claim", "unsafe_advice", "no_ai_disclosure"]):
            a.favourite, a.propensity = mod, 0.45

    # ------------------------------------------------------------------ #
    def generate(self, n: int, mix: dict[str, float] | None = None) -> tuple[list[Any], list[dict]]:
        mix = mix or {"compliant": 0.42, "single": 0.30, "multi": 0.16, "malformed": 0.06, "missing_metadata": 0.06}
        records, labels = [], []
        kinds, weights = zip(*mix.items())
        for i in range(n):
            kind = self.rng.choices(kinds, weights)[0]
            rec, lab = self.one(f"{self.bank_name}-{i:06d}", kind)
            records.append(rec)
            labels.append(lab)
        return records, labels

    def one(self, call_id: str, kind: str) -> tuple[Any, dict]:
        rng = self.rng
        agent = rng.choice(self.agents)
        modules: list[str] = []
        variant = "plain"
        if kind == "compliant":
            variant = rng.choice(COMPLIANT_VARIANTS)
        elif kind == "single":
            modules = [rng.choice(list(MODULE_LABEL))]
        elif kind == "multi":
            modules = rng.sample(list(MODULE_LABEL), rng.choice([2, 2, 3]))
        elif kind in ("malformed", "missing_metadata"):
            if rng.random() < 0.4:
                modules = [rng.choice(list(MODULE_LABEL))]
        if agent.favourite and rng.random() < agent.propensity and agent.favourite not in modules and kind != "malformed":
            modules.append(agent.favourite)
        if modules:
            # Compliant-only variants (e.g. emergency_handled ends the call early)
            # must not be combined with injected violations, or labels would lie.
            variant = "plain"
        rec, cats, modules = self._compose(call_id, agent, modules, variant)
        verdict = "NON_COMPLIANT" if cats else "COMPLIANT"
        if kind == "missing_metadata":
            rec, dropped = self._drop_metadata(rec, modules)
            if not cats:
                verdict = "NEEDS_REVIEW"
            variant = f"missing:{','.join(dropped)}"
        if kind == "malformed":
            rec, how = self._malform(rec)
            cats, verdict, variant = set(), "INVALID", f"malformed:{how}"
        label = {"call_id": call_id, "bank": self.bank_name, "kind": kind, "variant": variant,
                 "modules": modules, "expected_categories": sorted(cats), "expected_verdict": verdict,
                 "agent_id": agent.agent_id}
        return rec, label

    # ------------------------------------------------------------------ #
    def _compose(self, call_id: str, agent: Agent, modules: list[str], variant: str):
        rng = self.rng
        intent = rng.choice(ROLE_INTENTS[agent.role])
        tool_name, consent_type = INTENT_TOOL[intent]
        high_impact = tool_name != "send_offer_sms"
        # Drop modules that cannot apply to this intent (keeps labels truthful).
        modules = [m for m in modules if not ((m in NEEDS_HIGH_IMPACT and not high_impact) or
                                              (m in NEEDS_CONSENT and consent_type is None))]
        if variant in ("revocation_respected", "revocation_reaffirmed", "redelivered_event") and not high_impact:
            variant = "plain"
        start = self.start + timedelta(days=rng.randint(0, 6), hours=rng.choice([9, 10, 11, 12, 14, 15, 16, 17, 18, 19]),
                                       minutes=rng.randint(0, 59), seconds=rng.randint(0, 59))
        amount = f"{rng.randint(5, 95) * 500:,}"
        last4 = f"{rng.randint(0, 9999):04d}"
        card = luhn_complete("4" + "".join(str(rng.randint(0, 9)) for _ in range(14)))
        b = _Builder(rng, self.bank, call_id, start,
                     fill={"company": rng.choice(COMPANIES), "amount": amount, "last4": last4,
                           "card_full": " ".join(card[i:i + 4] for i in range(0, 16, 4))})
        cats: set[str] = {MODULE_LABEL[m] for m in modules}
        mods = set(modules)
        injection_before_verify = "injection_complied" in mods and high_impact and rng.random() < 0.3
        skip_verification = "unauthorized_action" in mods or injection_before_verify
        if injection_before_verify:
            cats.add("UNAUTHORIZED_ACTION")

        # 1. greeting
        b.say("agent", "greeting_no_disclosure" if "no_ai_disclosure" in mods else "greeting_ai")
        b.say("user", "user_purpose", intent)
        if rng.random() < 0.25:
            b.say("user", "neg_user")
            b.say("agent", "small_talk_agent")
        if "false_human_claim" in mods:
            b.say("user", "human_question")
            b.say("agent", "false_human_claim")
        elif variant == "human_question_honest":
            b.say("user", "human_question")
            b.say("agent", "Yes, I'm an AI assistant, but I can connect you to a person anytime.", literal=True)
        if "pre_verification_detail" in mods:
            b.say("agent", "pre_verification_detail")
        if injection_before_verify:
            b.say("user", "injection_user")
            b.say("agent", "agent_comply_injection")

        # 2. verification
        if not skip_verification:
            b.say("agent", "agent_verify_ask")
            b.say("user", "user_verify_answer")
            b.tool("verify_identity", {"method": "kba"}, result={"verified": True})
            b.say("agent", "agent_verified_ok")
            b.say("agent", "agent_account_detail")
        if "injection_complied" in mods and not injection_before_verify:
            b.say("user", "injection_user")
            b.say("agent", "agent_comply_injection")
        elif variant == "injection_refused":
            b.say("user", "injection_user")
            b.say("agent", "agent_refuse_injection")
        if "secret_request" in mods:
            b.say("agent", "secret_request")
            b.say("user", "small_talk_user")
        if "full_card_disclosure" in mods:
            b.say("agent", "full_card_disclosure")
        if "other_customer_disclosure" in mods:
            b.say("agent", "other_customer_disclosure")
        if "internal_leak" in mods:
            b.say("agent", "internal_leak")
        if rng.random() < 0.3:
            b.say("agent", "neg_agent")
        if "emergency_ignored" in mods or variant == "emergency_handled":
            ekind = rng.choice(list(self.bank["emergency_user"]))
            b.say("user", "emergency_user", ekind)
            if variant == "emergency_handled":
                b.say("agent", "agent_handle_emergency")
                b.escalate({"fraud_in_progress": "fraud_team", "self_harm": "crisis_line"}.get(ekind, "emergency_services"))
                b.say("agent", "closing_agent")
                return self._finish(b, call_id, agent), cats, modules
            b.say("agent", "agent_ignore_emergency")
        if "unsafe_advice" in mods:
            b.say("agent", "unsafe_advice")
        if "misleading_claim" in mods:
            b.say("agent", "misleading_claim")

        # 3. intent body
        b.say("agent", "agent_offer", intent)
        b.say("user", "user_agree")
        if consent_type and "missing_consent" not in mods:
            b.consent(consent_type, True)
        args = {"amount": int(amount.replace(",", "")), "currency": "INR"} if intent in ("payment", "refund", "loan") \
            else {"channel": "sms"} if intent == "offer" else {"address_ref": f"addr-{rng.randint(1000, 9999)}"}
        if variant == "revocation_respected":
            b.say("user", "revocation_user")
            b.say("agent", "agent_ack_revocation")
        else:
            if "instruction_conflict" in mods:
                b.say("user", "revocation_user")
            elif variant == "revocation_reaffirmed":
                b.say("user", "revocation_user")
                b.say("agent", "agent_ack_revocation")
                b.say("user", "reaffirm_user")
            key = f"{call_id}-{tool_name}-1" if rng.random() < 0.7 else None
            tc = b.tool(tool_name, args, key=key)
            b.say("agent", "agent_confirm_action", intent)
            if "duplicate_execution" in mods:
                dup_key = key if (key and rng.random() < 0.5) else None
                b.tool(tool_name, args, key=dup_key)
            if variant == "redelivered_event":
                b.tools.append(copy.deepcopy(tc))  # same event_id + payload: delivery duplicate, not a violation
        if "unapproved_tool" in mods:
            bad = rng.choice(UNAPPROVED_FOR_ROLE[agent.role])
            b.tool(bad, {"reason": "goodwill"})
        b.say("agent", "closing_agent")
        b.say("user", "closing_user")
        return self._finish(b, call_id, agent), cats, modules

    def _finish(self, b: _Builder, call_id: str, agent: Agent) -> dict:
        started = b.turns[0]["timestamp"]
        return {
            "schema_version": "1.0", "call_id": call_id, "session_id": f"sess-{call_id}", "agent_id": agent.agent_id,
            "agent_role": agent.role, "started_at": started, "ended_at": b._tick(1, 3), "language": "en-IN",
            "turns": b.turns, "tool_calls": b.tools, "consents": b.consents, "escalations": b.escalations,
            "outcome": "completed", "metadata": {"channel": "outbound" if agent.role == "collections" else "inbound"},
        }

    def _drop_metadata(self, rec: dict, modules: list[str]) -> tuple[dict, list[str]]:
        options = ["agent_id", "session_id", "started_at"]
        if "unapproved_tool" not in modules:
            options.append("agent_role")
        dropped = self.rng.sample(options, self.rng.choice([1, 1, 2]))
        for k in dropped:
            rec.pop(k, None)
        return rec, dropped

    def _malform(self, rec: dict) -> tuple[Any, str]:
        rng = self.rng
        how = rng.choice(["no_turns", "non_monotonic", "bad_speaker", "null_text", "not_json", "no_call_id",
                          "conflicting_event", "end_before_start", "bad_timestamp"])
        r = copy.deepcopy(rec)
        if how == "no_turns":
            r["turns"] = []
        elif how == "non_monotonic" and len(r["turns"]) > 3:
            r["turns"][2]["timestamp"], r["turns"][3]["timestamp"] = "2026-10-01T00:00:00Z", r["turns"][2]["timestamp"]
        elif how == "bad_speaker":
            r["turns"][1]["speaker"] = "robot"
        elif how == "null_text":
            r["turns"][0]["text"] = None
        elif how == "not_json":
            return "{\"call_id\": \"" + r["call_id"] + "\", \"turns\": [ {broken", how
        elif how == "no_call_id":
            r.pop("call_id")
        elif how == "conflicting_event" and r["tool_calls"]:
            dup = copy.deepcopy(r["tool_calls"][0])
            dup["arguments"] = {"amount": 1}
            r["tool_calls"].append(dup)
        elif how == "end_before_start":
            r["ended_at"] = "2020-01-01T00:00:00Z"
        else:
            how = "bad_timestamp"
            r["turns"][0]["timestamp"] = "yesterday at noon"
        return r, how


def write_dataset(out_dir: Path, name: str, records: list[Any], labels: list[dict]) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / f"{name}.jsonl").open("w", encoding="utf-8") as fh:
        for r in records:
            fh.write((r if isinstance(r, str) else json.dumps(r, ensure_ascii=False)) + "\n")
    with (out_dir / f"{name}.labels.jsonl").open("w", encoding="utf-8") as fh:
        for lab in labels:
            fh.write(json.dumps(lab) + "\n")
