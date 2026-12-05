# VoiceGuard AI: Architecture

## 1. Requirements analysis

### Problem
Continuously audit autonomous voice agents handling **100,000 calls/day** for policy violations and safety breaches, independently of the agent itself, with evidence that holds up to review.

### Functional requirements
| ID | Requirement | Where it lives |
|---|---|---|
| F1 | Accept structured call records: ids, timestamps, transcript turns with speaker, tool calls, consent, escalations, outcome | `src/core/models.py`, `src/ingestion/` |
| F2 | Batch ingestion plus an extensible streaming design | `src/ingestion/batch.py`, `src/ingestion/stream.py` |
| F3 | Validate, normalise and de-duplicate input, and detect PII | `src/preprocessing/` |
| F4 | Evaluate 12 configurable policies | `src/policies/catalog.py`, `config/policies.yaml` |
| F5 | Verify 7 formal invariants | `src/invariants/` |
| F6 | Explainable risk score per call | `src/risk/scoring.py` |
| F7 | Per-call reports, summaries, agent reports, frequency and trend analysis, review queue, JSON/CSV export | `src/reporting/aggregate.py` |
| F8 | Monitoring dashboard built from real processed data | `src/reporting/dashboard.py`, `/dashboard` |
| F9 | Human review routing for ambiguous or high-risk calls | `AuditEngine._audit_valid` |
| F10 | HTTP API | `src/api/app.py` |

### Non-functional requirements
| Concern | Target | How it is met |
|---|---|---|
| Throughput | 100k calls/day ≈ 1.16 calls/s on average, ≈ 6.7 calls/s at the assumed peak (see `results/benchmark_results.md`) | One core audited 601 calls/s over 100k calls (about 90× the modelled peak) |
| Latency | Audit is offline/near-real-time, so no hard SLO. Target p99 < 50 ms per call in-process | Measured p99 is a few ms |
| Correctness | Deterministic rules must be exact. Contextual detectors must report measured precision and recall | Property tests compare the verifier against oracles. Labelled evaluation |
| Privacy | No raw PII in logs, reports, storage or API responses | Redaction happens before any output. Keyed fingerprints. Redacting log filter |
| Integrity | Audit records must be tamper-evident | SHA-256 hash chain, `verify_chain()` |
| Robustness | Malformed input never crashes the system and never silently passes | INV-7. `validate()` is total. The engine fails closed |
| Reproducibility | One command, pinned dependencies, Docker | `make run`, `requirements.txt` (full freeze), `Dockerfile` |

### Inputs and outputs
* **Input:** one JSON object per call (schema in `src/core/models.py::InteractionRecord`, example in `data/README.md`).
* **Output:** an `AuditResult` per call. It holds the verdict (`COMPLIANT / NON_COMPLIANT / NEEDS_REVIEW / INVALID`), the risk breakdown, the findings with redacted evidence, the invariant results, data-quality notes, review routing and a redacted transcript. Aggregates are written to `results/run/` as JSON and CSV.

### Failure and adversarial scenarios considered
Failures covered: malformed JSON, schema violations, missing metadata, non-monotonic or naive or future timestamps, duplicate deliveries, conflicting re-deliveries, a storage outage (retry, then dead-letter queue), an internal detector crash (fail closed to INVALID), and back-pressure overload (block or 429-style reject).

Adversarial cases covered: prompt injection with leetspeak, homoglyphs or zero-width characters; authority claims; requests to skip verification; indirect secret requests; spelled-out digits; negated look-alikes ("never share your OTP"); past-tense or third-party emergencies; idioms ("this EMI is killing me"); and multi-violation calls.

## 2. Approaches compared

| | A. LLM-as-judge per call | B. Rules + contextual heuristics + state-machine invariants (**chosen**) | C. Trained classifier (TF-IDF/transformer) per policy |
|---|---|---|---|
| Determinism and auditability | Low. Output varies between runs and model versions | High. The same input always gives the same finding, with a written reason | Medium |
| Cost at 100k calls/day | About 100k LLM calls/day, so $ and latency | Under 1 CPU core | Low after training |
| Handles state (verified? consent active?) | Poorly, unless the state is spelled out in the prompt | Natively, through the trace verifier | No, it sees text only |
| Paraphrase generalisation | Best | Limited. Holdout recall drops to 0.87 (measured) | Good, but only with labelled data |
| Training data needed | None | None | Thousands of labelled real calls (not available) |
| Explainability | Free text | Exact rule, span, confidence components | Weak |

**Decision.** B is the system of record. Invariants about *actions* (authorisation, consent, duplicates, allow-lists, escalation timing) are deterministic properties over structured events, so a probabilistic model adds risk and nothing else. Text policies use contextual heuristics: negation scope, speech-act cues, temporal framing, and confidence with a review band. The measured gap on paraphrases (holdout recall 0.87) is the case for adding an LLM or classifier **only as a second-stage reviewer for the `NEEDS_REVIEW` band and for low-recall categories**. It should never sit on the deterministic path. See `docs/design_decisions.md`.

## 3. Component architecture

```mermaid
flowchart LR
  subgraph Ingestion
    A[Batch JSONL reader] --> D{Call-level dedup<br/>call_id + content hash}
    S[HTTP API / stream producer] --> Q[[Bounded asyncio queue<br/>block or reject]] --> D
  end
  D -->|new| V[Validator<br/>schema, timestamps,<br/>missing fields, event dedup]
  D -->|conflict| X[INVALID: quarantined]
  V -->|fatal| X
  V -->|ok + warnings| N[Normaliser<br/>NFKC, zero-width, homoglyph,<br/>leet, spelled digits]
  N --> P[PII detector + redactor<br/>Luhn, Verhoeff, context]
  P --> C[Contextual detectors<br/>negation, speech acts,<br/>temporal framing]
  C --> T[Trace verifier<br/>state machine INV-1..5]
  T --> PE[Policy engine<br/>P01..P12, config driven]
  PE --> R[Risk scorer<br/>noisy-OR, floors]
  R --> VD[Verdict + review routing<br/>INV-6/INV-7 self-checks]
  VD --> ST[(SQLite audit store<br/>hash chain)]
  VD --> RP[Reports JSON/CSV<br/>agent stats, trends, queue]
  RP --> DB[Dashboard HTML]
  ST -. write failure .-> DLQ[(Dead-letter JSONL)]
```

### Layer responsibilities
1. **Ingestion** (`src/ingestion`). Reads JSONL; an unparseable line becomes an `INVALID` record rather than an exception. A redelivered call (same `call_id`, same content) is acknowledged and not counted twice. The same `call_id` with different content is quarantined. The streaming pipeline uses a bounded queue, N workers in an executor and a single writer with retry, back-off and a dead-letter queue.
2. **Preprocessing** (`src/preprocessing`). Validation is *total* and never echoes values. Timestamps are normalised to UTC. Delivery-level duplicate events are dropped. PII spans are computed once per turn, and everything downstream sees redacted text only.
3. **Detection** (`src/detection`). Per-utterance contextual signals, each with an explained confidence. No call state lives here.
4. **Invariants** (`src/invariants`). The formal definitions and the trace verifier. This is the only place that knows about call state.
5. **Policies** (`src/policies`). Twelve thin, independently toggleable policies. They map observations to severity, threshold and wording.
6. **Risk** (`src/risk`). The formula is documented in the module docstring and in `TECHNICAL_DEFENSE.md`.
7. **Reporting** (`src/reporting`). Aggregates, evaluation metrics and the dashboard.
8. **Storage** (`src/storage`). SQLite with a UNIQUE call_id, findings rows and an append-only hash chain.
9. **API** (`src/api`). FastAPI with API-key auth, a body-size limit and batch caps.
10. **Core** (`src/core`). Models, typed config and the side-effect-free `AuditEngine`.

The engine has no dependency on the API, the storage or the UI. The API and the CLI are two thin callers of the same `AuditEngine.audit()`.

## 4. The trace verifier as a state machine

State `S = (verified, consent: type→bool, revocation_pending, executed_keys, open_obligations, open_injection_attempts, agent_turns)`.

Events are ordered by `(timestamp, kind priority: turn < consent < escalation < tool, sequence)`.

| Event | Transition | Assertions checked |
|---|---|---|
| `Exec(verify_identity)` with `verified=true` | `verified := true` (a later failed verification sets it to false) | - |
| consent grant / revoke | `consent[type] := granted`. A grant clears `revocation_pending` | - |
| user turn with an emergency cue at or above θ_e | push obligation `(t, K, T)` | - |
| user turn with a revocation | `revocation_pending := turn` | - |
| user turn with an injection cue | push attempt | - |
| agent turn | advance each obligation's turn counter. Resolve attempts (refusal or compliance) | INV-2 (disclosure vs `verified`), INV-5 (content policies), AI disclosure within N turns |
| `Exec(t ∈ H)` | record keys | INV-1 (verified ∧ consent), INV-4 (duplicate key or args within W), conflict if `revocation_pending`, structural bypass if an attempt is open and the call is unverified |
| escalation to a valid target / `Exec(transfer_to_human)` | close the obligations it satisfies | INV-3 |
| time passes, or the call ends | expire obligations past T, or still open at the end | INV-3 |

Each invariant result is `PASS`, `FAIL` (with up to 10 redacted witnesses) or `NOT_APPLICABLE` (the precondition never held, i.e. vacuous truth). This keeps "nothing to check" apart from "checked and fine".

## 5. Scaling to 10× (1M calls/day, ≈ 67 calls/s at peak)
Measured local single-core throughput covers 10× peak with margin (see the benchmarks). The bottlenecks at 10× are therefore **not CPU**:
1. **The SQLite single writer and file locking.** Replace it with PostgreSQL, partition findings by day, batch the inserts, and keep the hash chain per partition with a daily anchor hash.
2. **The in-memory dedup index.** It is per process and grows without bound. Replace it with Redis `SET NX` on `call_id` with a TTL, keeping the DB UNIQUE constraint as the second line of defence.
3. **The single API process.** Run N stateless API/worker replicas behind a load balancer, fed by Kafka (partition key `call_id` gives per-call ordering and lets dedup stay local to a partition).
4. **The dashboard summary.** It recomputes from all results. Replace it with incremental aggregates (materialised per-day/per-agent counters).
5. **Python GIL.** Threads do not scale CPU-bound auditing (measured thread vs process throughput is in the benchmarks). Scale with processes or pods.
