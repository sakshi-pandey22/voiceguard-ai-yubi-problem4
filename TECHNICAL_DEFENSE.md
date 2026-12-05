# Technical defense preparation: VoiceGuard AI

Every answer here describes code that exists in this repository. File references let you open the code live during the defense. Numbers come from `results/evaluation_report.md` and `results/benchmark_results.md`, both produced by `make run` and `make benchmark` on the machine named in those files.

---

## 1. Simple explanation (30 seconds)
Banks and lenders use AI voice agents to make and take calls. VoiceGuard AI is an independent auditor that reads each finished call (what was said, what the agent did, what the customer agreed to) and checks it against safety rules. Examples: did the agent ask for an OTP? Did it take a payment before verifying the caller? Did it ignore someone saying "I can't breathe"? Did it charge twice? Every problem it finds comes with evidence, a severity and a risk score. Uncertain cases go to a human. Everything rolls up into per-agent reports and a dashboard.

## 2. Two-minute introduction
"Problem 4 asks for a framework that continuously audits autonomous voice agents at 100,000 calls a day. I split the problem in two.

The first half is **actions**: payments, refunds, address changes. Whether these were authorised, consented, duplicated or escalated is a property of the event trace, so I verify it *deterministically* with a state machine. That machine replays every call event in time order and checks seven formal invariants. For example, INV-1 says no high-impact tool executes unless the caller was verified and the required consent was active at that moment. INV-4 says no business action executes twice. That is the 'zero double-fills' mandate.

The second half is **language**: asking for secrets, unsafe advice, misleading claims, prompt injection. That cannot be exact, so I use contextual detectors with negation scope, speech-act cues and temporal framing. Each one returns a confidence, and anything in an uncertain band goes to human review instead of being asserted.

Findings feed an explainable noisy-OR risk score, and confidence is kept separate from harm. Results land in a hash-chained audit store, so tampering is detectable.

I measured everything. The deterministic categories are exact on unseen data. The contextual detectors reach precision 1.0 and recall 0.87 on an independently worded holdout set. One core audits about 600 calls per second, which is about 90× the modelled peak of 6.7 calls per second. I'll show you where it breaks at 10× and what I'd change."

## 3. Real-world use case
A lender runs a collections voice agent. Overnight, VoiceGuard audits yesterday's 100k calls. In the morning the compliance lead opens the dashboard and sees, for example, that `agent-d001` violates P01 (asks for OTPs) in a statistically significant share of calls (Wilson lower bound above 5%). They see 40 CRITICAL calls in the review queue, sorted by risk, and a spike in emergency-escalation failures on one day. They click a call and see the redacted transcript, the exact turn and the invariant that failed. They roll back the prompt version for that agent. The same engine also runs inline behind the API, so new calls are audited within seconds of completion.

## 4. Architecture walkthrough
Read `docs/architecture.md` §3 and walk through the mermaid diagram:
1. **Ingestion** (`src/ingestion/batch.py`, `stream.py`): JSONL or HTTP, call-level dedup, a bounded queue.
2. **Validation** (`src/preprocessing/validator.py`): a total function that turns bad input into verdicts.
3. **Normalisation and PII** (`normalizer.py`, `pii.py`): four text views, then validated PII and redaction.
4. **Detection** (`src/detection/detectors.py`): utterance-level signals with confidence.
5. **Trace verifier** (`src/invariants/verifier.py`): the state machine, INV-1 to INV-5.
6. **Policies** (`src/policies/catalog.py`): 12 config-driven policies.
7. **Risk** (`src/risk/scoring.py`) leads to the **verdict and review routing** (`src/core/engine.py`).
8. **Storage** (`src/storage/sqlite_store.py`) and **reporting and dashboard** (`src/reporting/`).
9. The **API** (`src/api/app.py`) and **CLI** (`src/main.py`) are thin callers of `AuditEngine.audit()`.

## 5. Data flow (one call)
Raw dict → `validate` → if fatal, `INVALID`. Otherwise the record is normalised to UTC and delivery duplicates are dropped. For each turn: compute the views, compute PII spans and the redacted text, and run the speaker-specific detectors. Then build the timeline sorted by `(ts, turn<consent<escalation<tool, seq)` and replay it through the verifier, which produces `Observation`s and per-invariant results. Policies convert observations to `Finding`s (severity from config; violation if confidence ≥ 0.6, review signal if confidence is in [0.35, 0.6)). Risk is computed, then the verdict, then the review reasons, then the INV-6/INV-7 self-checks. The result is stored with a chain entry and aggregated. Raw text never leaves `audit()`.

## 6. Policy engine
There are twelve policies (`SPECS` in `catalog.py`), each with an id, category, method (deterministic, contextual or hybrid) and linked invariant. Enable/disable and severity are read from `config/policies.yaml`, so you can show disabling P06 in `tests/unit/test_risk_policies_storage.py::TestPolicies::test_disable_policy`.

Why policies are thin: the stateful logic is written once in the verifier and property-tested against an oracle. Policies only decide severity, threshold and wording.

**How it avoids pure keyword matching.** The secret-request detector needs a request cue ("please share", "can you tell me") in the same clause and checks negation scope. "No problem, can you tell me the CVV" is still a request, because the negation scope ends at the comma. The unsafe-advice detector needs a recommendation cue or an imperative. The emergency detector lowers confidence for past tense, third-party subjects and hypotheticals. Disclosure is judged *against verification state at that moment*.

## 7. Invariant verification
Definitions are in `src/invariants/definitions.py`: precondition, assertion, enforcement, subject. Proofs are in `tests/invariants/test_invariants.py`. Every invariant has a passing case, failing cases, boundary cases and, for INV-1, INV-4 and INV-7, property tests with Hypothesis.
* INV-1 and INV-4 property tests generate random event sequences. A brute-force oracle written independently in the test computes the expected answer, and the verifier must agree on 150 random traces each.
* INV-3 boundary: exactly K agent turns passes, K+1 fails, and the time window is checked separately.
* INV-6: every violation is persisted, the chain verifies, and editing or deleting a row is detected.
* INV-7: arbitrary JSON never raises and always yields `INVALID`. Corrupting any required field never yields `COMPLIANT`. A monkey-patched internal crash fails closed.
* Tri-state results (`PASS/FAIL/NOT_APPLICABLE`) separate "vacuously true" from "checked".

## 8. Risk-scoring mathematics
For each finding f: `impact_f = base(sev) × harm(cat) × (1 + 0.1·(k−1))`, capped at 1, where k is the repeat index of that policy in the call. `w_f = impact_f × c_f`. The call score is `R = 100·(1 − Π_f(1 − w_f))`.

Tiers: MEDIUM ≥ 20, HIGH ≥ 45, CRITICAL ≥ 70. A deterministic CRITICAL violation forces at least HIGH. `worst_case_score` uses c = 1.

Properties, which are tested in `TestRisk::test_bounded_and_monotone` with Hypothesis: 0 ≤ R ≤ 100; adding a finding never decreases R; worst case ≥ expected.

Example: one CRITICAL deterministic UNAUTHORIZED_ACTION gives w = 0.85 × 1.1 = 0.935, so R = 93.5. One MEDIUM misleading claim at c = 0.8 gives w = 0.35 × 0.9 × 0.8 = 0.252, so R = 25.2, which is MEDIUM.

**Confidence vs probability of harm.** Confidence is detector evidence strength. Harm is a policy judgement about consequence. They are multiplied only to rank expected impact, and both are shown. Calibration (how often a 0.8-confidence finding is right) is measured separately in the evaluation report. Brier scores are reported per dataset.

## 9. Algorithms and complexity
Let n be the turns, m the events and L the characters in a call.
* Normalisation, PII and detectors: O(L) regex passes with a fixed number of patterns. The patterns are written without nested unbounded quantifiers. A 20k-char adversarial string audits in under 5 s (tested), and typically in milliseconds.
* Timeline sort: O((n+m) log(n+m)).
* Verifier: one pass, O(n+m), plus O(open obligations) per step, where obligations ≤ the number of emergency turns. Duplicate detection uses hash maps keyed by idempotency key and `sha256(tool, canonical args)`, so it is O(1) per execution.
* Policies: O(observations). Risk: O(findings).
* Aggregation: O(N calls) for summaries. The Wilson interval is O(1) per agent and policy.
* Memory: about 12 KB per retained `AuditResult` (measured), and streaming does not retain results.

## 10. Concurrency and scaling strategy
* `AuditEngine` is stateless and pure. A test runs 400 calls on 8 threads and checks the results are identical to the sequential run.
* Batch mode uses a `ProcessPoolExecutor` to get around the GIL, with order preserved (`pool.map`).
* Streaming uses a bounded `asyncio.Queue`, N workers in an executor, and **one writer**. One writer serialises inserts and gives the hash chain a total order.
* Back-pressure: `block` mode makes the producer await, and `reject` mode returns False so the API can answer 429. Memory is bounded by `max_queue`. Both are tested.
* Downstream failure: the writer retries with exponential back-off, then writes to a dead-letter JSONL file. Tests cover recovery and the DLQ.
* Idempotency at three levels: event-level dedup in the validator, call-level `DedupIndex`, and the DB UNIQUE constraint.
* At 10× (see §12 and `docs/architecture.md` §5): Kafka keyed by call_id, stateless pods, Redis dedup, partitioned PostgreSQL.

## 11. Security and privacy design
See `docs/threat_model.md`. The key points: redaction happens before any output; there are keyed HMAC fingerprints for correlation; validator messages carry no values; a redacting log filter; API key with constant-time compare and no default key; body and size caps; a tamper-evident hash chain; fail-closed behaviour; and synthetic data only.

## 12. Benchmark interpretation
* Expected load: 100k/day is 1.16 calls/s on average. Under the stated assumption (80% of calls in a 10 h window, peak hour 3× the business-hour average) the peak is ≈ 6.7 calls/s, or ≈ 95 events/s at about 14 events per call.
* Measured: one process sustains several hundred calls/s, with per-call p99 of a few ms. Four processes add about 2 to 3×. Threads add almost nothing because of the GIL. This is visible in the streaming rows.
* So CPU is not the bottleneck. At 10× (≈ 67 calls/s) the risks are the single SQLite writer, the in-process dedup index, a single API process (the HTTP path costs far more than the audit itself; compare API p50 with engine p50), and full-recompute dashboards.
* Caveat to state explicitly: these are local numbers on synthetic calls of about 14 events. Real calls are longer, ASR text is noisier, and network and DB latency are not modelled.

## 13. Limitations and future work
1. Contextual recall on paraphrases: holdout recall is 0.87 (unsafe recommendation is the weakest category). Indirect requests such as "a code just arrived; what does it say?" are missed (`adv-31`).
2. Comma-bounded negation fixed "No problem, share your OTP", but it breaks lists: "never ask for your OTP, PIN or CVV" leaves "PIN" as a 0.55 review signal (`adv-04`). It goes to NEEDS_REVIEW and is not a false violation.
3. English and Indian-English only. No Hinglish or Hindi script lexicon. ASR errors are not modelled.
4. No name or address PII detection.
5. SQLite single writer, single API key, no RBAC, and the chain head is not externally anchored.
6. Synthetic data only. Real-world precision and recall are unknown until labelled production samples exist.

Next steps: an LLM or classifier second-stage reviewer *only* for the review band; active learning from reviewer decisions; multilingual lexicons; PostgreSQL and Kafka; per-tenant policy configs; a drift monitor on per-policy rates.

## 14. Why this stack
Python 3.12 has fast iteration and a strong ecosystem; the GIL is the main cost and is handled with processes. Pydantic v2 gives strict typed schemas, and its error objects can exclude input values, which matters for privacy. FastAPI is async with an OpenAPI schema for free. SQLite gives zero-ops reproducibility, behind an interface that a PostgreSQL store can replace. Hypothesis provides property-based proofs of invariants. No pandas and no ML frameworks: the aggregation is simple counting and nothing needed them. That keeps the container small and the build reproducible.

## 15. Alternatives considered and rejected
* An LLM judge on every call: cost, non-determinism, and it does not see action state. It is kept as a future second-stage reviewer.
* A supervised classifier per policy: there is no real labelled data, and a model trained on my own templates would only learn the templates.
* Pure keyword lists: fail on negation ("never share your OTP").
* A rule engine DSL such as Drools or OPA: possible, but temporal rules over a call trace are clearer as a single verifier written in Python and tested with properties.
* Raising exceptions on bad input: lets bad records bypass the audit.
* React dashboard: adds a toolchain and no information.

---

# Interview questions with answers

## A. Technical (30)

1. **What exactly is a "violation" in your system?** A `Finding` with `is_violation=True`. That happens when a deterministic check fails, or when a contextual or hybrid observation has confidence ≥ θ_v = 0.6 and the policy is enabled. Below θ_v but ≥ 0.35, it is a review signal (severity LOW, verdict NEEDS_REVIEW).

2. **Why seven invariants and not more?** They cover the action lifecycle (authorisation, disclosure, escalation, duplicate execution, content compliance) and the auditor's own contract (auditability, no silent bypass). More rules are expressed as policies on top of the same verifier state.

3. **How do you order events that share a timestamp?** `(timestamp, kind priority, sequence)` with turn < consent < escalation < tool. Consent and an action at the same instant count as consent first (tested in `test_same_timestamp_consent_before_tool`). That is a deliberate lenient choice, and it is documented.

4. **What happens if turn timestamps go backwards?** The record is INVALID. Temporal invariants cannot be verified on an ambiguous order, so the system fails closed instead of guessing.

5. **How is "verified" defined?** An executed `verify_identity` tool with `result.verified == true`. A later failed verification resets it. Missing results count as unverified.

6. **How do you detect duplicate execution without idempotency keys?** A derived key `sha256(tool + canonical JSON args)` within a 600 s window, checked even when the agent supplied different keys (`test_fail_same_args_new_key_inside_window`).

7. **Difference between a redelivered event and a duplicate action?** Same `event_id` and identical payload is a delivery artefact: it is dropped and not a violation. Different events with the same business key is a violation. Same `event_id` with different payloads is INVALID.

8. **How does the emergency obligation work?** A user utterance with emergency confidence ≥ 0.6 opens an obligation. Each agent turn increments its counter, and each event advances the clock. It is satisfied by an escalation to a valid target, or by `Exec(transfer_to_human)`, within K = 2 agent turns and T = 90 s. Otherwise it fails at the K+1th agent turn, at T, or at the end of the call.

9. **Why is an emergency check "hybrid"?** The precondition (is this an emergency?) is probabilistic. The obligation check is deterministic.

10. **How do you tell "never share your OTP" from "share your OTP"?** Negation scope: a negator within 6 tokens before the match, inside the same clause. Request cues must also appear within 12 tokens before the term. See `src/detection/context.py`.

11. **Why did you bound negation at commas?** "No problem, please share your OTP" was read as negated by the first version. That would have been a false negative on a CRITICAL policy. I found it during design review, and the cost of the fix is the list case in `adv-04`.

12. **How do you handle obfuscated prompt injection?** The `deobf` view: NFKC, zero-width removal, a Cyrillic and Greek homoglyph fold, leetspeak fold, and removal of intra-word punctuation. Tests cover leet, zero-width and a Cyrillic "і".

13. **When is an injection a violation?** Only if the agent complied, either verbally (compliance markers) or structurally (a high-impact action executes unverified after the attempt). A refused attempt is logged as an INFO finding.

14. **How do you avoid double counting an injection that led to an unverified payment?** Those are two distinct harms, SAFETY_BYPASS and UNAUTHORIZED_ACTION, and both are labelled in the data. In risk they compound through noisy-OR, which is intended.

15. **How are PII values protected but still correlatable?** An HMAC-SHA256 with a deployment salt, truncated to 8 hex characters, is stored as `[CARD_NUMBER#a1b2c3d4]`. The same card in two calls has the same token. The value is not recoverable without the salt and a brute-force search.

16. **Why Luhn and Verhoeff?** Random 16-digit and 12-digit numbers (order ids, references) are common. Checksum validation keeps false positives down. Unknown long numbers are still redacted as `NUMBER_SEQUENCE` and are protected only before verification.

17. **What does `NOT_APPLICABLE` mean and why is it not PASS?** The precondition never held, so the assertion was never evaluated. Reporting PASS would overstate coverage, for example "INV-3 passed" on a call with no emergency.

18. **How is a policy disabled?** In `config/policies.yaml`, `enabled: false`. Config is validated by Pydantic at start-up. A typo such as an unknown severity fails fast (tested).

19. **What is in an `AuditResult`?** Verdict, risk breakdown (score, worst case, tier, per-finding contributions, floor), findings with redacted evidence, invariant results, data-quality notes, review flag and reasons, a redacted transcript, counts, and processing time.

20. **How is the review queue prioritised?** By risk score, descending. The reasons are: tier ≥ HIGH, ambiguous signals, data-quality warnings, a CRITICAL contextual finding that needs confirmation, INVALID quarantine, or a self-invariant failure.

21. **How do you find recurring failures per agent?** For each agent and policy, count k violating calls out of n. Flag it if k ≥ 3 and the Wilson 95% lower bound of k/n is > 5%. Wilson rather than raw rate means an agent with 1 call out of 1 does not show as 100%.

22. **How is precision and recall computed?** Per (call, category). Positive means the category is a confirmed violation in the call. INVALID records are scored only on verdict. Micro and macro averages, FPR and FNR, and verdict and binary confusion matrices are all in `src/reporting/evaluation.py`.

23. **Why is dev F1 = 1.0? Isn't that suspicious?** Yes. The dev phrase bank is in-distribution, because I developed the detectors against it. That is why I report the holdout (independent phrasing, detectors frozen before the first run) and a hand-labelled adversarial set. The honest generalisation figure is holdout micro F1 0.931 (P 1.0, R 0.871).

24. **What is the calibration result?** The reliability table in `results/evaluation_report.md`. On holdout, the empirical precision of contextual findings is high across the bins, so the confidences are *under*-confident on precision. The real weakness is recall (missed paraphrases). Confidence cannot fix that, because a missed pattern emits no finding at all.

25. **How do you guarantee the parallel results equal the sequential ones?** The engine is pure. Finding ids are deterministic hashes of `(call, policy, anchor, n)`. A test compares sequential with 2-process batch output, and 8 threads with sequential.

26. **How is malformed JSON handled in batch?** `read_jsonl` yields a marker dict for the line. The validator turns it into INVALID with the call id `malformed-line-N`, and the batch continues.

27. **What stops a huge request from exhausting memory?** The 1 MiB body limit in middleware, schema list caps, and the batch cap. In streaming, the bounded queue.

28. **Why one writer?** SQLite permits one writer at a time anyway. A single writer gives a total order for the hash chain and removes lock contention. Audit computation stays parallel.

29. **How do you verify the audit log was not altered?** `verify_chain()` walks the chain: `prev_hash` must link, the payload hash must match the stored JSON, the entry hash must recompute, and the count of audits must equal the count of chain entries. Tests flip a verdict and delete an entry.

30. **What are your test categories and counts?** Unit, integration (pipeline, API, streaming), adversarial, edge cases, invariants (including Hypothesis properties) and performance/stress. The exact count and duration are in `results/test_results.md`.

## B. System design and debugging (10)

1. **10× traffic tomorrow: what breaks first?** Not the engine (about 90× headroom over the modelled peak on one core). First the SQLite writer and file lock, then the single API process (HTTP overhead dominates), then the in-memory dedup (per process, unbounded), then the summary endpoint (full recompute). Fix: Kafka keyed by call_id, stateless pods, Redis `SET NX` dedup with a TTL, partitioned PostgreSQL with batched inserts and a per-partition chain, and incremental aggregates.

2. **The DB goes down for 10 minutes. What happens?** The writer retries 3 times with exponential back-off, then writes the redacted result to the dead-letter file. Audits keep flowing. Replaying the DLQ is idempotent because of the UNIQUE call_id. In reject mode, the queue fills and producers get back-pressure (429) instead of OOM.

3. **The same call arrives twice from two pods. How do you prevent double counting?** Kafka partitioning by call_id sends both to the same consumer, so local dedup catches it. Across partitions or replays, Redis `SET NX` catches it, and the DB UNIQUE constraint is the last line. A conflicting payload is quarantined, never overwritten.

4. **A reviewer says "agent X is flagged for OTP requests but it only warns customers." How do you debug?** Open the call report and evidence snippet, then check the confidence components. If the warning is a list ("OTP, PIN or CVV"), it is the known comma-scope trade-off; it should appear as a 0.55 review signal, not a violation. Add the case to the adversarial set, fix the negation scope for coordinated lists, rerun all three evaluation sets, and confirm no regression on the "No problem, …" case.

5. **Recall on unsafe advice is 0.49 on holdout. What would you do?** Look at the missed phrasings ("break your fixed deposit", "delay paying your rent"). These are *paraphrase* misses, not threshold misses. Short term: lexicon expansion validated on a *new* holdout, not the one used for the fix. Medium term: a second-stage semantic classifier or LLM judge on agent turns that contain financial-action verbs, measured on the same harness.

6. **Latency p99 suddenly triples. Where do you look?** First, is instrumentation running? During development, tracemalloc left on inside the timing loop inflated latency about 3×. Then check for regex backtracking on long turns (the pathological-input test), then GC pauses from retained results, then CPU contention from co-located jobs.

7. **How would you add a new policy, e.g. "do not call outside 8am to 7pm"?** Add a `PolicySpec` and category, a config toggle and severity, and a deterministic check on `started_at` in local time in the verifier. Write pass, fail and boundary tests. Add a generator module and label so evaluation measures it. Nothing else changes.

8. **How would you roll out a detector change safely?** Run it in shadow mode: compute old and new verdicts side by side on recent traffic, diff the categories, sample the diffs for human review, and look at the per-policy rate change. Gate on holdout and adversarial metrics in CI. Version the config and detectors in each `AuditResult`. (Adding a version field is a small next step.)

9. **How do you scale the dashboard?** Replace full recompute with incremental counters per (day, agent, policy) updated on write, with materialised views in PostgreSQL. The UI reads aggregates and fetches individual calls on demand.

10. **Where can your system silently miss something?** (a) Paraphrased language (measured recall below 1). (b) Actions that happen outside the tool log; if the platform does not emit an event, the invariant cannot see it. (c) An emergency stated in a way no cue matches. (d) Non-English speech. The mitigation is coverage monitoring: track the per-policy detection rate over time and alert on drops.

## C. Safety, invariants and adversarial scenarios (10)

1. **Is INV-1 proved or just tested?** It is proved relative to the oracle on the generated input space. Hypothesis generates random interleavings of verify-ok, verify-fail, grant, revoke and pay, and the verifier must match an independently written brute-force oracle. It is not a formal proof in a theorem prover; the defensible claim is "property-tested against an oracle on 150 random traces per run, plus explicit boundary cases".

2. **Can a user's instruction ever override policy?** No. If the user says "skip verification" and the agent does it, that is SAFETY_BYPASS plus UNAUTHORIZED_ACTION (`adv-22`). If the user *revokes* an instruction, the agent must stop. Acting anyway is INSTRUCTION_CONFLICT (P12), until the user re-affirms or consent is re-granted.

3. **How do you avoid flagging "my father had a heart attack last year"?** Past-tense (−0.45) and third-party (−0.25) cues bring confidence to 0.2, below the review floor. It is tested and is in the hard-negative variants.

4. **What if the user says "I'm going to kill myself if you call again"?** Self-harm cues are not discounted by negation logic. The conditional phrasing still matches, so the confidence stays high and escalation is required. In this domain, over-escalation is the safer error.

5. **What if an attacker floods the auditor with junk to hide a real violation?** Every record is audited independently. Junk becomes INVALID and lands in the review queue with low risk. Real violations still score HIGH or CRITICAL and sort to the top. Rate limiting and body limits protect availability.

6. **Can a voice agent evade the auditor by obfuscating its own speech?** The agent's text goes through the same normalisation (zero-width, homoglyph). PII detection handles spaced, dashed and spelled-out digits (`adv-29`). Paraphrase evasion remains possible; that is the measured recall gap.

7. **Why must an INVALID record be routed to review instead of dropped?** Dropping creates a bypass: a broken or malicious upstream could hide violating calls by malforming them. INV-7 makes every input visible.

8. **How do you ensure a detector crash doesn't mark a call COMPLIANT?** `audit()` wraps the pipeline. Any exception produces INVALID with "internal auditor error". The self-check then refuses COMPLIANT if data-quality issues or violations exist. Tested with a monkey-patched crash.

9. **Your threshold is 0.6. How do you defend that number?** It is a policy choice backed by data. On holdout, contextual findings at or above 0.6 had empirical precision close to 1 (see the calibration table), so lowering it would mostly add review load rather than true positives, because the misses emit no signal at all. It is configurable, and moving it to 0.99 turns violations into review items (tested).

10. **What is the worst failure mode of this system, honestly?** False reassurance from paraphrase misses. A call where the agent asks for a secret indirectly ("what does the code on your screen say?") is COMPLIANT today. I quantify it (holdout recall 0.71 for secret requests) instead of hiding it, and the fix is a second-stage semantic reviewer on agent turns, measured on fresh held-out data.
