# Final build audit (2026-12-05, build VM)

## Implemented
* An audit engine covering validation, normalisation, PII detection and redaction, contextual detectors, a trace state machine, 12 policies, 7 invariants, risk scoring, verdicts and review routing.
* Batch ingestion (multiprocess), async streaming (bounded queue, block or reject back-pressure, retry, dead-letter queue), and a FastAPI service with API-key auth and size caps.
* A SQLite audit store with a SHA-256 hash chain, plus `verify_chain`.
* Reports in JSON and CSV: per call, summary, policy compliance, agents with Wilson CIs, recurring failures, trends, co-occurrence and review queue. Also a static and live HTML dashboard.
* A synthetic generator with dev and holdout phrase banks, a hand-labelled adversarial set, and an evaluation harness covering P/R/F1/FPR/FNR, confusion matrices, coverage and calibration.
* A benchmark suite covering sync, multiprocess, async streaming and HTTP at 1k, 10k and 100k calls.

## Verified commands
| Command | Result |
|---|---|
| `make clean` | exit 0 |
| `make run` | exit 0; about 10 s from clean with a warm pip cache; 2,532 audits; chain verified; INV-6 1,727/1,727 |
| `make test` | 168 passed |
| `make benchmark` | exit 0; 6 min 10 s |
| Docker | Image built and verified. `docker run` end to end OK, and 168 tests passed in the container. In the build sandbox, pip inside Docker needed the sandbox proxy CA, passed as a BuildKit secret. The shipped Dockerfile itself is unchanged. See `results/test_results.md` |

## Headline measurements
* Holdout (independent phrasing): micro P 1.000, R 0.871, F1 0.931. Adversarial (32 hand-labelled): F1 0.960. Dev (in-distribution): 1.000.
* One process: 601 calls/s over 100,000 calls, p50 1.59 ms, p99 3.04 ms, 0 errors. Four processes: 1,441 calls/s. HTTP API: 326 req/s, p99 104 ms.

## Not done / pending (candidate actions)
* **GitHub:** nothing has been pushed. No repository URL or commit SHA exists yet. Follow `GITHUB_PUBLISHING.md`.
* Fill `[PENDING-VERIFIED-URL]` and `[PENDING-COMMIT-SHA]` in `SUBMISSION.md`, then re-run `python3 scripts/count_words.py SUBMISSION.md`.
* Check that the AI-assistance statement in SUBMISSION.md §8 accurately describes how *you* used the tool.
* Submit the Google Form (`GOOGLE_FORM_ANSWERS.md`) before Sunday 5:00 PM IST, and freeze the branch.
