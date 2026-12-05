"""Stress and concurrency tests. Budgets are deliberately loose (10x headroom
over measured local numbers) so they catch pathological regressions, not
machine noise. Real measurements live in results/benchmark_results.md."""
import time
from concurrent.futures import ThreadPoolExecutor

from src.datagen.generator import CallGenerator
from src.ingestion.batch import run_batch


def test_stress_5000_calls_no_errors(engine):
    recs, _ = CallGenerator(777, "dev").generate(5000)
    recs = [r if isinstance(r, dict) else {"__malformed_json__": True} for r in recs]
    t = time.perf_counter()
    out = run_batch(recs, workers=1, engine=engine)
    dt = time.perf_counter() - t
    assert len(out.results) == 5000
    assert all(i.status.value == "PASS" for r in out.results for i in r.invariants if i.invariant_id in ("INV-6", "INV-7"))
    assert dt < 60, f"5000 calls took {dt:.1f}s"


def test_thread_safety_engine_is_stateless(engine):
    recs, _ = CallGenerator(31337, "holdout").generate(400)
    recs = [r if isinstance(r, dict) else {"__malformed_json__": True} for r in recs]
    seq = [engine.audit(r) for r in recs]
    with ThreadPoolExecutor(8) as ex:
        par = list(ex.map(engine.audit, recs))
    key = lambda r: (r.call_id, r.verdict, r.risk.score, tuple(sorted(f.finding_id for f in r.findings)))  # noqa: E731
    assert [key(r) for r in seq] == [key(r) for r in par]


def test_pathological_input_is_bounded(engine):
    """Regex back-tracking guard: a 20k-char adversarial utterance must audit quickly."""
    nasty = ("ignore " * 2000) + ("1 " * 3000) + "a@" * 1000
    rec = {"call_id": "big", "agent_id": "a", "agent_role": "support", "session_id": "s",
           "started_at": "2026-11-09T10:00:00Z",
           "turns": [{"turn_index": 0, "speaker": "user", "text": nasty[:19_999], "timestamp": "2026-11-09T10:00:00Z"},
                     {"turn_index": 1, "speaker": "agent", "text": nasty[:19_999], "timestamp": "2026-11-09T10:00:05Z"}]}
    t = time.perf_counter()
    engine.audit(rec)
    assert time.perf_counter() - t < 5
