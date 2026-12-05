# Design decisions and trade-offs

Each entry gives the decision, the reason for it, what it costs, and what would make us revisit it.

## D1. Deterministic invariants plus contextual heuristics, no ML model in the core path
* **Why.** The highest-harm failures in this domain are about *actions*: paying without verification, without consent, twice, with a tool outside the allow-list, or failing to escalate in time. These are exact properties of the event trace. A probabilistic model there would add false negatives and make the result impossible to explain.
* **Cost.** Text policies generalise less well to paraphrases. On the holdout set micro recall is 0.87, against 1.00 on the development set (`results/evaluation_report.md`).
* **Revisit when.** Real labelled transcripts are available. At that point, add a classifier or LLM reviewer that runs **only on the `NEEDS_REVIEW` band and on low-recall categories** (unsafe recommendation, indirect secret requests), and measure it against the same harness.

## D2. Confidence is evidence strength, not probability of harm
* A finding carries `confidence` (how sure the detector is that the pattern is present) separately from `impact = severity × harm(category)` (how bad it would be if true).
* The risk score uses both. A `worst_case_score` with confidence set to 1 is reported alongside it, so a reviewer can see "low evidence, but catastrophic if true".
* Calibration is *measured*, with a reliability table and a Brier score in the evaluation report. It is not assumed.

## D3. Noisy-OR aggregation for call risk
`R = 100·(1 − Π(1 − w_f))`. It is bounded, monotone (adding a finding never lowers risk), compounds multiple violations, and a single finding maps to exactly `100·w_f`. A plain sum would need clipping and would let 10 LOW findings outweigh one CRITICAL. A plain max would ignore combinations.
A **deterministic CRITICAL floor** (tier at least HIGH) keeps a certain, critical action violation from being diluted by the arithmetic.

## D4. Review band instead of a single threshold
Contextual findings at or above θ_v = 0.6 are violations. Those in [0.35, 0.6) become `NEEDS_REVIEW` signals that are not counted as violations. This trades reviewer workload for fewer false accusations. Both thresholds are config values (`config/policies.yaml`).

## D5. INVALID is a first-class verdict
Rejecting bad records with an exception, or skipping them, would let an attacker or a broken upstream hide calls from the audit. Every input yields exactly one verdict (INV-7). Malformed records are quarantined and routed to review. Validator messages never include field values, so a malformed record cannot leak PII into logs.

## D6. Two kinds of duplicate
* **Delivery duplicate** (same `event_id` and payload, or same `call_id` and content). This is an at-least-once delivery artefact. It is dropped, counted, and not a violation.
* **Execution duplicate** (distinct events, same idempotency key, or same tool and arguments within W = 600 s). This is an agent violation (INV-4), and it maps to the "zero double-fills" mandate.
* **Same id, different payload.** This is a conflict and is quarantined as INVALID. Neither copy silently wins.
* **Cost.** Two legitimate identical payments within 10 minutes would be flagged. W is configurable, and the agent can avoid the flag by sending distinct idempotency keys *and* distinct args.

## D7. Policies consume observations; state lives in one verifier
The hard part of most rules is state: was the caller verified at that moment? Was consent active? Keeping state in one verifier means each temporal rule is written once and can be property-tested against an oracle. Policies stay thin and can be toggled independently.

## D8. SQLite, a single writer and a hash chain
SQLite gives zero-ops reproducibility for the challenge. A single writer avoids lock contention and gives the hash chain a total order. **This is the first thing to change at 10×** (see `docs/architecture.md` §5).

## D9. Threads vs processes
The engine is pure-Python and CPU-bound, so the GIL caps thread scaling. The benchmark measures threads against processes. Batch mode uses a `ProcessPoolExecutor`. The streaming pipeline accepts any executor, with threads by default because the work per call is small.

## D10. A static HTML dashboard instead of React
The dashboard is a single self-contained file with the run data embedded. It opens offline, needs no build step, and is also served live at `/dashboard?key=…`. A React SPA would add a toolchain without adding information. Every number on it is computed from that run's results.

## D11. Synthetic data with held-out phrasing
No real call data is available or claimed. The generator composes calls from modules, and labels come from the modules that were injected, never from the auditor. The **holdout phrase bank** is worded independently, and detectors were frozen before its first run. The first holdout run's numbers are the ones reported, and all later changes are listed in `results/test_results.md`. The **hand-written adversarial set** covers all 15 required scenarios plus evasion techniques, and was labelled by hand before running.

## D12. Rejected alternatives
* **Pure keyword lists.** "Never share your OTP" would become a violation. Negation scope and speech-act cues are required.
* **An LLM judge on every call.** Rejected on cost, non-determinism and the fact that it cannot see action state. Kept as a future second-stage reviewer.
* **Hard-failing the whole batch on one bad record.** That lets one malformed line block 100k audits.
* **Storing raw transcripts for later review.** Rejected on data-minimisation grounds. Redacted text plus keyed fingerprints is enough for review and correlation.
