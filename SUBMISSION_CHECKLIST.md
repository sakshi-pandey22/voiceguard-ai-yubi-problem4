# Final submission checklist

Status as delivered in the ZIP. `[x]` means verified in the build environment (see `results/test_results.md` for the evidence). `[ ]` means the candidate still has to do it.

## Official mandates (guidelines PDF)
- [x] `README.md` with architecture, execution flow and run commands
- [x] `SUBMISSION.md` follows the template; word count checked with `scripts/count_words.py` (≤ 800)
- [x] `Dockerfile` builds and runs (verified; see test_results.md for the note about the build sandbox's proxy)
- [x] `src/` is modular; `tests/` covers unit, edge-case and invariant conditions
- [x] One-command execution: `make run` runs end to end on sample data in well under 3 minutes
- [x] Strict dependency pinning: `requirements.txt` is a full `pip freeze`; the base image is `python:3.12-slim`
- [x] Invariant verification test suites (`tests/invariants/`), including zero duplicate execution (INV-4)
- [x] Generalisation: no lookup tables or per-record outputs; held-out phrasing set; hand-labelled adversarial set; unseen-seed test
- [ ] **Push to the public GitHub repo** (GITHUB_PUBLISHING.md steps 1–8)
- [ ] **Fill in the real repository URL and commit SHA in SUBMISSION.md** (step 9) and re-run the word count
- [ ] **Freeze the branch** before Sunday 5:00 PM IST (step 10); push nothing after the cutoff
- [ ] Submit the Google Form (GOOGLE_FORM_ANSWERS.md) and send the coordinator the name, roll number, problem id, URL and SHA

## Before pushing (recommended)
- [ ] On your own machine: `make clean && make run && make test` (Python 3.12 required)
- [ ] Optional: `docker build -t voiceguard-ai . && docker run --rm voiceguard-ai`
- [ ] Open `results/dashboard.html` once in a browser
- [ ] Read `SUBMISSION.md` §8 (AI audit log) and `TECHNICAL_DEFENSE.md` until you can explain each item in your own words
- [ ] Check that `git status` shows no `.venv/`, `*.db` or `results/run/` files staged

## Defense preparation
- [ ] Be able to run `make run` live and walk through one call report and one invariant test
- [ ] Know the headline numbers: dev vs holdout vs adversarial F1, per-core throughput, p99 latency, peak calls/s assumption
- [ ] Be ready to explain the holdout recall gap and why it is reported instead of tuned away
