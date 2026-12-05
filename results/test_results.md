# Test execution results

## Latest full run
| Where | Command | Result | Duration |
|---|---|---|---|
| Build VM (Linux x86_64, 4 vCPU Intel Xeon @ 2.30GHz, Python 3.12.3) | `make test` | **168 passed, 0 failed, 0 errors, 0 skipped** | 13.79 s (pytest) |
| Docker image `python:3.12-slim` (built from this repo's Dockerfile, see note below) | `docker run --rm voiceguard-ai python -m pytest` | **168 passed** | 18.10 s |

Run timestamp (UTC): 2026-12-05T21:57:59. `make test` writes `results/junit.xml` and `results/test_output.txt` on every run, so re-running regenerates this evidence.

| Suite | Tests | What it proves |
|---|---|---|
| `tests/unit` | 80 | Normaliser (zero-width, homoglyph, leet, spelled digits); PII detection and validation (Luhn, Verhoeff), no false positives on amounts and dates, redaction removes raw values, stable fingerprints; validator (schema errors carry no values, monotonic timestamps, duplicate and conflicting events, naive timestamps, garbage input); detectors (requests vs warnings, negation, framing, injection, compliance and refusal, identity, revocation; regression test for the currency-token bug); risk (bounded and monotone property test, confidence vs worst case, repetition, floor); policy toggles, thresholds, config validation; Wilson CI |
| `tests/invariants` | 37 | INV-1 to INV-7: pass, fail and boundary traces; Hypothesis property tests against independent oracles for INV-1 and INV-4 (150 random traces each); INV-7 on arbitrary JSON and corrupted fields; INV-6 persistence plus tamper and deletion detection; fail-closed on an internal crash |
| `tests/integration` | 15 | Parallel output equals sequential; unseen seed gives exact deterministic categories; exports contain no raw PII; call-level dedup and conflict; malformed JSONL line; API (auth, idempotency, 404, malformed body gives INVALID, 413, batch, metadata); streaming (concurrency and idempotency, retry, dead-letter, reject back-pressure, UNIQUE constraint) |
| `tests/adversarial` | 13 | Obfuscated injection (leet, caps, zero-width, Cyrillic, authority); structural bypass; refused injection logged; spelled-digit OTP; unseen 6-category combination; repetition raises risk; recurring agent failure; scenarios S1–S15 present; hand-labelled set F1 floor |
| `tests/edge_cases` | 20 | Empty, agent-only, user-only, 1,801-turn and over-limit transcripts; Unicode; emergency in the last turn; escalation before the cue; ambiguous emergency; same-timestamp ordering; duplicate outside window; unknown role; future timestamps; 5 malformed variants; revocation with and without re-affirmation |
| `tests/performance` | 3 | 5,000-call stress with zero self-invariant failures; thread-safety (8 threads give identical results); 20k-character pathological input bounded |

**Note on Docker in the build environment.** The build VM routes HTTPS through a TLS-intercepting proxy whose CA is not trusted inside containers, so `pip install` in the unmodified Dockerfile failed there with `CERTIFICATE_VERIFY_FAILED`. That is a property of the sandbox, not of the Dockerfile. The image was verified with a build whose only difference is the pip line: `RUN --mount=type=secret,id=ca PIP_CERT=/run/secrets/ca pip install ...`, with the proxy CA passed as a BuildKit secret. The resulting image (254 MB) passed `docker run --rm voiceguard-ai` (end-to-end run, 3.6 s) and the full test suite. On a normal network the shipped Dockerfile needs no change. Running `docker build` once on your own machine is still recommended.

## `make` targets verified
| Target | Verified result |
|---|---|
| `make clean` | exit 0; removes .venv, caches, DBs, run outputs; keeps committed `results/*.md` |
| `make run` (from clean, warm pip cache) | exit 0; 10.5 s wall including venv and install; audit and evaluation of 2,532 records in about 2 s; hash chain verified (2,532 entries); 1,727/1,727 violation findings persisted; 0 auditor self-invariant failures |
| `make test` | exit 0; 168 passed |
| `make benchmark` | exit 0; see `results/benchmark_results.md` |

## Detection quality (from `make run`; full tables in `evaluation_report.md`)
| Dataset | Records | Micro precision | Micro recall | Micro F1 | Verdict accuracy |
|---|---|---|---|---|---|
| dev (in-distribution) | 1,500 | 1.0000 | 1.0000 | 1.0000 | 1.0000 |
| holdout (independent phrasing) | 1,000 | 1.0000 | 0.8711 | 0.9311 | 0.9580 |
| hand-labelled adversarial | 32 | 0.9600 | 0.9600 | 0.9600 | 0.9375 |

Dev scores are in-distribution: the detectors were developed against that phrasing. Holdout and adversarial are the generalisation evidence.

## Development history: failures found and fixed (honest log)
These are the real defects hit while building, in order. They are kept so reviewers can see what the tests and evaluation caught.

1. **Negation scope too wide (design review, before any test run).** The first negation rule scanned 6 tokens and included the bare word "no", so "No problem, please share your OTP" would count as negated. That is a false negative on a CRITICAL policy. Fix: the scope now ends at a clause boundary (`,` or `:`), and bare "no" was dropped. Trade-off found later: see item 6.
2. **Currency regex matched inside words (first dev evaluation: 23 false CONFIDENTIAL_DISCLOSURE alarms).** The account-detail pattern ended with `(?:rs\.?|inr|rupees|\d)` without word boundaries, so "rs" inside "disbu**rs**ed" counted as a currency token, and "The loan amount has been disbursed…" before verification was flagged as a balance disclosure. Fix: `\brs\b`, `\binr\b`, `\brupees\b`. Precision for that category on dev went from 0.903 to 1.0. A regression test (`test_regression_currency_token_inside_word`) was added.
3. **Generator label bugs (same dev evaluation).** (a) An agent's recurring "favourite" violation was appended to a compliant variant that ends the call early (emergency handled), so the label claimed a violation that never appeared. (b) The "unapproved tool" for the sales role was `process_payment`, which also needs consent, so a real MISSING_CONSENT went unlabelled. Both fixed in `src/datagen/generator.py`.
4. **Holdout run 1 (detectors frozen):** micro P 1.0, R 0.8711, F1 0.9311. Unsafe-recommendation recall was 0.49 and secret-request recall 0.71. Recorded as-is; detectors were **not** tuned on holdout phrasing.
5. **Unit test failure: over-eager account-number classification.** Any 11+ digit number with no context was labelled ACCOUNT_NUMBER, which is always protected, so an order or reference number spoken by the agent would be a false disclosure violation. Fix: classify it as `NUMBER_SEQUENCE` (still redacted; protected only before verification). This changed after holdout run 1. The holdout was re-run and its metrics were identical.
6. **Hand-labelled adversarial run 1:** `adv-04` ("we will never ask you for your OTP, PIN or CVV") produced a 0.55 review signal for "PIN", because the comma ends the negation scope from fix 1. It is a review item, not a violation. Documented as a limitation and not tuned. `adv-31` (indirect "a code just arrived; what does it say?") was missed, a known paraphrase limitation. `adv-29` was also flagged as a secret request, which counts as a false alarm against my label.
7. **Benchmark measurement bug.** The first benchmark measured per-call latency with `tracemalloc` running, which inflated p50 about 3× (6.4 ms vs 1.9 ms). Fix: latency is measured with tracing off, and memory in a separate pass.
8. **Test-text error.** An INV-2 test used "card ending 1234 and balance is Rs 500". The detector requires "your/the balance …", so the invariant was NOT_APPLICABLE. The test text was corrected; the narrower pattern is documented.
