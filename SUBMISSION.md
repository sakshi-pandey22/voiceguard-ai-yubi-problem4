**Submission Header:** Problem 4 – AI Voice Agent Safety \& Invariant Verification
**Candidate Name:** Sakshi Pandey
**Institution \& Roll Identifier:** VIT Chennai | 23BPS1159
**GitHub Repository Link:**  https://github.com/sakshi-pandey22/voiceguard-ai-yubi-problem4
**Target Commit Hash:** b50bd5ea5c87e1d7ab4affd5153f20700df8cd98

## 1\. Problem Definition

Voice agents take payments, change addresses and handle callers in distress. At 100,000 calls/day an independent auditor must check every call with evidence. The hard parts are temporal state (was the caller verified *when* money moved?), ambiguous language ("never share your OTP" vs "share your OTP"), adversarial input, privacy, and proving the auditor never silently passes bad data.

## 2\. Solution Approach with Use Case

1. The platform sends each call (turns, tool calls, consents, escalations) as JSONL or via `POST /v1/audit`.
2. VoiceGuard validates, de-duplicates, redacts PII and replays the call through a state machine.
3. Twelve policies and seven invariants produce findings with redacted evidence, severity and confidence.
4. Each call gets a verdict and an explainable risk score; risky or ambiguous calls go to a review queue.
5. A compliance lead reviews per-agent violation rates, recurring failures and trends.

Trade-off: deterministic checks for actions, contextual heuristics for language, no ML on the critical path. Explainability costs some paraphrase recall (§6).

## 3\. User Interface Design

An HTML dashboard built from each run's real results shows KPIs, severity, trends, policy compliance, agents, and per-call findings, invariants and redacted transcript.

## 4\. System Architecture \& Technical Approach

A call is a trace σ = e₁…eₙ ordered by (timestamp, kind, sequence). State S holds verification, consent ledger, revocation, executed keys, emergency obligations and injection attempts. Invariants assert on transitions, e.g. INV-1: Exec(t∈H) ⇒ S.verified ∧ S.consent\[C(t)].

Text detectors use negation scope, speech-act cues and temporal framing over normalised text (homoglyphs, leetspeak, spelled digits). PII detection uses Luhn/Verhoeff checks and keyed HMAC fingerprints.

Risk: R = 100·(1 − Π(1 − w\_f)), where w\_f = severity × harm × repetition × confidence. It is bounded and monotone with a deterministic-CRITICAL floor; a worst-case score is reported separately because confidence is not probability of harm.

Each call takes one O(n+m) pass with hash-map idempotency. The pure engine runs in a process pool; streaming uses a bounded asyncio queue and one SQLite writer maintaining a SHA-256 hash chain.

## 5\. Invariants, Concurrency \& Edge Conditions

INV-1 verified, consented high-impact actions; INV-2 no unauthorised disclosure; INV-3 escalation within 2 agent turns/90 s; INV-4 zero duplicate execution; INV-5 content compliance; INV-6 every violation persisted in a tamper-evident chain; INV-7 every input gets exactly one verdict, never COMPLIANT if malformed.

Each invariant has pass, fail and boundary tests; Hypothesis property tests check INV-1 and INV-4 against independent oracles and fuzz INV-7. The stateless engine gives identical parallel and sequential output; the pipeline adds dedup, conflict quarantine, back-pressure, retry and a dead-letter queue. Tests cover all 15 required scenarios plus obfuscation and unseen violation combinations.

## 6\. Empirical Benchmarks \& Performance Metrics

Environment: 4-vCPU Xeon 2.3 GHz, Python 3.12.3, synthetic calls (14.3 events avg). 168 tests pass.

|Labelled set|Precision|Recall|F1|
|-|-|-|-|
|Dev 1,500 (in-distribution)|1.000|1.000|1.000|
|**Holdout 1,000 (new phrasing, frozen detectors)**|**1.000**|**0.871**|**0.931**|
|Adversarial 32 (hand-labelled)|0.960|0.960|0.960|

Holdout recall is 1.0 for deterministic categories; weakest are unsafe recommendations (0.49) and secret requests (0.71).

Load averages 1.16 calls/s; assumed peak 6.67 calls/s. One process audited 100,000 calls at 601 calls/s (p50 1.59 ms, p99 3.04 ms, 0 errors); four processes reached 1,441 calls/s; the API served 326 req/s (p99 104 ms). Local measurements, not production capacity.

## 7\. Trade-Off Analysis \& Scalability Limits

Rules over an LLM judge (cost, determinism, action-state visibility); SQLite for reproducibility; a review band over one threshold. At 10× (about 67 calls/s) CPU is not the limit: the SQLite writer and IPC are (streaming 636 vs batch 1,441 calls/s), then in-process dedup and the single API process. Remediation: Kafka keyed by call\_id, stateless pods, Redis dedup, partitioned PostgreSQL with per-partition hash chains, and a semantic second-stage reviewer for the review band only.

## 8\. AI Assistance Audit Log (Mandatory)

**Tools:** Claude Code (Anthropic, Claude Opus 5.5) generated most code, tests and docs under my direction.

**Flaw:** The AI-written account-detail regex ended in `(?:rs\\.?|inr|rupees|\\d)` with no word boundaries. The first dev evaluation showed 23 false CONFIDENTIAL\_DISCLOSURE alarms; the listing showed "The loan amount has been disbursed…" flagged because "rs" inside *disbursed* matched the currency token.

**Fix:** I added word boundaries (`\\brs\\b`, `\\binr\\b`, `\\brupees\\b`) and a regression test. Category precision rose from 0.903 to 1.000; detectors were then frozen before the single holdout run. Two generator labelling bugs and a `tracemalloc`-inflated latency benchmark were also caught; all are logged in `results/test\_results.md`.

