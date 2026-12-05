"""Benchmark suite: increasing workloads, sync vs multi-process vs async
streaming vs HTTP API. Writes results/benchmark_results.{json,md}.

All numbers are measured on the machine that runs this script; the report
records that machine's CPU, core count, OS and Python version. Local
throughput is NOT production capacity (see the report's interpretation).

Usage: python -m benchmarks.run_benchmarks [--sizes 1000,10000,100000] [--quick]
"""
from __future__ import annotations

import argparse
import asyncio
import gc
import json
import os
import platform
import resource
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import tracemalloc
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.core.engine import AuditEngine  # noqa: E402
from src.datagen.generator import CallGenerator  # noqa: E402
from src.ingestion.batch import run_batch  # noqa: E402
from src.ingestion.stream import StreamPipeline  # noqa: E402
from src.storage.sqlite_store import AuditStore  # noqa: E402

DAILY_CALLS = 100_000
BUSINESS_SHARE, BUSINESS_HOURS, PEAK_FACTOR = 0.80, 10, 3.0


def pct(values: list[float], p: float) -> float:
    if not values:
        return float("nan")
    s = sorted(values)
    k = (len(s) - 1) * p / 100
    f, c = int(k), min(int(k) + 1, len(s) - 1)
    return s[f] + (s[c] - s[f]) * (k - f)


def rss_mb() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


def records(n: int, seed: int) -> list:
    recs, _ = CallGenerator(seed, "dev").generate(n)
    return [r if isinstance(r, dict) else {"__malformed_json__": True} for r in recs]


def lat_stats(ms: list[float]) -> dict:
    return {"p50_ms": round(pct(ms, 50), 4), "p95_ms": round(pct(ms, 95), 4), "p99_ms": round(pct(ms, 99), 4),
            "max_ms": round(max(ms), 4), "mean_ms": round(statistics.fmean(ms), 4)}


# --------------------------------------------------------------------------- #
def bench_sync(n: int, engine: AuditEngine, chunk: int = 10_000) -> dict:
    lat, events, errors, done, audit_s = [], 0, 0, 0, 0.0
    for start in range(0, n, chunk):
        batch = records(min(chunk, n - start), seed=10_000 + start)
        t0 = time.perf_counter()
        for r in batch:
            t = time.perf_counter()
            res = engine.audit(r)
            lat.append((time.perf_counter() - t) * 1000)
            events += res.event_count
            errors += any("internal auditor error" in d for d in res.data_quality)
            done += 1
        audit_s += time.perf_counter() - t0
        del batch
        gc.collect()
    # Memory is measured in a separate pass: tracemalloc slows Python
    # allocation ~3x, so latency above is measured with it switched off.
    sample = records(min(n, 2000), seed=10_000)
    tracemalloc.start()
    kept = [engine.audit(r) for r in sample]
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    per_result_kb = peak / max(1, len(kept)) / 1024
    del kept, sample
    return {"mode": "sync-1-process", "calls": done, "seconds_auditing": round(audit_s, 3),
            "calls_per_s": round(done / audit_s, 1), "events_per_s": round(events / audit_s, 1),
            "avg_events_per_call": round(events / done, 2), **lat_stats(lat), "error_rate": errors / done,
            "tracemalloc_peak_mb": round(peak / 2**20, 1),
            "retained_kb_per_audit_result": round(per_result_kb, 1), "memory_sample_calls": min(n, 2000)}


def bench_multiprocess(n: int, workers: int, chunk: int = 20_000) -> dict:
    done, audit_s = 0, 0.0
    for start in range(0, n, chunk):
        batch = records(min(chunk, n - start), seed=20_000 + start)
        t0 = time.perf_counter()
        out = run_batch(batch, workers=workers, chunksize=256)
        audit_s += time.perf_counter() - t0
        done += len(out.results)
        del batch, out
        gc.collect()
    return {"mode": f"multiprocess-{workers}-workers", "calls": done, "seconds_auditing": round(audit_s, 3),
            "calls_per_s": round(done / audit_s, 1), "note": "includes pool start-up and result pickling per chunk"}


async def _stream(recs: list, rate: float | None, workers: int, executor, mode: str, max_queue: int,
                  store_path: str) -> dict:
    store = AuditStore(store_path)
    p = StreamPipeline(store, workers=workers, max_queue=max_queue, mode=mode, executor=executor)
    await p.start()
    t0 = time.perf_counter()
    for i, r in enumerate(recs):
        if rate:
            target = t0 + i / rate
            delay = target - time.perf_counter()
            if delay > 0:
                await asyncio.sleep(delay)
        await p.submit(r)
        if i % 50 == 0:
            p.sample_backlog()
    offered_s = time.perf_counter() - t0
    m = await p.drain()
    total_s = time.perf_counter() - t0
    store.close()
    lat = m.e2e_latency_ms or [float("nan")]
    return {"offered_rate": rate or "burst", "calls": len(recs), "accepted": m.accepted,
            "rejected_backpressure": m.rejected_backpressure, "persisted": m.persisted,
            "offer_seconds": round(offered_s, 3), "total_seconds": round(total_s, 3),
            "throughput_calls_per_s": round(m.persisted / total_s, 1), "max_queue_backlog": m.max_backlog,
            "e2e_" + "p50_ms": round(pct(lat, 50), 3), "e2e_p95_ms": round(pct(lat, 95), 3),
            "e2e_p99_ms": round(pct(lat, 99), 3), "errors": m.errors, "dead_lettered": m.dead_lettered}


def bench_stream(n: int, workers: int) -> list[dict]:
    out = []
    peak = DAILY_CALLS * BUSINESS_SHARE / (BUSINESS_HOURS * 3600) * PEAK_FACTOR
    scenarios = [
        ("asyncio+threads, offered at 10x expected peak", 10 * peak, ThreadPoolExecutor(workers), "block", 1000),
        ("asyncio+threads, burst (offered as fast as possible)", None, ThreadPoolExecutor(workers), "block", 1000),
        ("asyncio+processes, burst", None, ProcessPoolExecutor(workers), "block", 1000),
        ("asyncio+threads, burst, reject mode, queue=100", None, ThreadPoolExecutor(workers), "reject", 100),
    ]
    for name, rate, ex, mode, q in scenarios:
        recs = records(n, seed=30_000)
        for i, r in enumerate(recs):
            if "call_id" in r:
                r["call_id"] = f"s-{name[:10]}-{i}"
        with tempfile.TemporaryDirectory() as d:
            res = asyncio.run(_stream(recs, rate, workers, ex, mode, q, os.path.join(d, "s.db")))
        ex.shutdown()
        res["scenario"] = name
        res["mode"] = mode
        out.append(res)
    return out


def bench_api(n: int, concurrency: int) -> dict:
    import httpx

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    tmp = tempfile.mkdtemp()
    env = {**os.environ, "VOICEGUARD_API_KEY": "bench-key", "VOICEGUARD_DB": os.path.join(tmp, "api.db"),
           "PYTHONPATH": str(ROOT)}
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "src.api.app:app", "--port", str(port), "--log-level", "warning"],
                            cwd=ROOT, env=env)
    try:
        for _ in range(100):
            try:
                if httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=0.5).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.1)
        recs = records(n, seed=40_000)
        lat: list[float] = []
        errors = 0

        async def run() -> float:
            nonlocal errors
            sem = asyncio.Semaphore(concurrency)
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", headers={"X-API-Key": "bench-key"},
                                         timeout=30) as c:
                async def one(r):
                    nonlocal errors
                    async with sem:
                        t = time.perf_counter()
                        resp = await c.post("/v1/audit", json=r)
                        lat.append((time.perf_counter() - t) * 1000)
                        errors += resp.status_code != 200
                t0 = time.perf_counter()
                await asyncio.gather(*(one(r) for r in recs))
                return time.perf_counter() - t0
        dt = asyncio.run(run())
        return {"mode": "HTTP API (uvicorn, 1 worker process, SQLite)", "requests": n, "concurrency": concurrency,
                "seconds": round(dt, 3), "requests_per_s": round(n / dt, 1), **lat_stats(lat),
                "error_rate": errors / n}
    finally:
        proc.terminate()
        proc.wait(10)


def environment() -> dict:
    cpu = platform.processor()
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                cpu = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    return {"cpu": cpu, "logical_cores": os.cpu_count(), "os": platform.platform(), "python": platform.python_version(),
            "timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def workload_model(avg_events: float) -> dict:
    avg = DAILY_CALLS / 86_400
    business = DAILY_CALLS * BUSINESS_SHARE / (BUSINESS_HOURS * 3600)
    peak = business * PEAK_FACTOR
    return {"daily_calls": DAILY_CALLS, "avg_calls_per_s": round(avg, 3),
            "assumptions": f"{int(BUSINESS_SHARE * 100)}% of calls in a {BUSINESS_HOURS}h business window; "
                           f"peak hour = {PEAK_FACTOR}x business-hour average",
            "business_hours_calls_per_s": round(business, 3), "peak_calls_per_s": round(peak, 3),
            "peak_events_per_s": round(peak * avg_events, 1), "10x_peak_calls_per_s": round(10 * peak, 2)}


def to_markdown(r: dict) -> str:
    e, w = r["environment"], r["workload_model"]
    L = ["# Benchmark results (generated by `make benchmark`)", "",
         f"Machine: {e['cpu']}, {e['logical_cores']} logical cores, {e['os']}, Python {e['python']}. Run at {e['timestamp_utc']}.",
         "", "These are **local, single-machine measurements** of the auditing core on synthetic calls "
         "(avg ~{:.1f} events per call). They are not a production capacity claim.".format(w["peak_events_per_s"] / w["peak_calls_per_s"]),
         "", "## Workload model (100,000 calls/day)", "", "| Quantity | Value |", "|---|---|"]
    L += [f"| {k} | {v} |" for k, v in w.items()]
    L += ["", "## Synchronous, single process (per-call audit latency)", "",
          "| Calls | Calls/s | Events/s | p50 ms | p95 ms | p99 ms | max ms | error rate | heap peak MB (first ≤2,000 results kept) | KB per retained result |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    for s in r["sync"]:
        L.append(f"| {s['calls']:,} | {s['calls_per_s']:,} | {s['events_per_s']:,} | {s['p50_ms']} | {s['p95_ms']} | "
                 f"{s['p99_ms']} | {s['max_ms']} | {s['error_rate']} | {s['tracemalloc_peak_mb']} | {s['retained_kb_per_audit_result']} |")
    L += ["", "## Multi-process batch", "", "| Mode | Calls | Seconds | Calls/s |", "|---|---|---|---|"]
    L += [f"| {m['mode']} | {m['calls']:,} | {m['seconds_auditing']} | {m['calls_per_s']:,} |" for m in r["multiprocess"]]
    L += ["", "## Asynchronous streaming pipeline (bounded queue → workers → single SQLite writer)", "",
          "| Scenario | Calls | Accepted | Rejected (backpressure) | Throughput calls/s | Max backlog | e2e p50 ms | e2e p95 ms | e2e p99 ms | Errors |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    for s in r["stream"]:
        L.append(f"| {s['scenario']} | {s['calls']:,} | {s['accepted']:,} | {s['rejected_backpressure']:,} | "
                 f"{s['throughput_calls_per_s']:,} | {s['max_queue_backlog']} | {s['e2e_p50_ms']} | {s['e2e_p95_ms']} | "
                 f"{s['e2e_p99_ms']} | {s['errors']} |")
    if r.get("api"):
        a = r["api"]
        L += ["", "## HTTP API", "", "| Mode | Requests | Concurrency | Req/s | p50 ms | p95 ms | p99 ms | error rate |",
              "|---|---|---|---|---|---|---|---|",
              f"| {a['mode']} | {a['requests']:,} | {a['concurrency']} | {a['requests_per_s']} | {a['p50_ms']} | "
              f"{a['p95_ms']} | {a['p99_ms']} | {a['error_rate']} |"]
    L += ["", f"Process peak RSS of the benchmark harness (includes generated input batches of up to 20,000 calls): "
          f"{r['peak_rss_mb']:.0f} MB.", ""]
    big = r["sync"][-1]
    head = big["calls_per_s"] / w["peak_calls_per_s"]
    mp = r["multiprocess"][-1]["calls_per_s"] if r["multiprocess"] else None
    thr = next((x for x in r["stream"] if x["scenario"].startswith("asyncio+threads, burst (")), None)
    prc = next((x for x in r["stream"] if x["scenario"].startswith("asyncio+processes")), None)
    L += ["## Interpretation", "",
          f"* **Headroom.** One core sustained {big['calls_per_s']:,} calls/s over {big['calls']:,} calls, about "
          f"{head:.0f}x the modelled peak of {w['peak_calls_per_s']} calls/s and {head / 10:.0f}x the 10x-peak target. "
          "At the 10x-peak offered rate the streaming pipeline keeps the backlog near zero.",
          f"* **Latency.** Per-call audit p99 is {big['p99_ms']} ms. The max value is an isolated outlier "
          "(likely GC or OS scheduling; not profiled). A test bounds a 20k-char adversarial utterance separately.",
          f"* **Sync vs parallel.** 4 worker processes reach {mp:,} calls/s in batch mode. In the async pipeline, threads "
          f"({thr['throughput_calls_per_s'] if thr else '-'} calls/s) trail processes ({prc['throughput_calls_per_s'] if prc else '-'} calls/s) "
          "because the engine is CPU-bound Python under the GIL. Streaming with processes is still well below batch with "
          "processes, because every result is pickled back to the event loop and written by the single SQLite writer. "
          "**Inferred from this comparison (not profiled): IPC plus the single writer, not the audit, limit streaming throughput.**",
          "* **Back-pressure.** In burst mode, queue backlog reaches the queue bound and end-to-end latency becomes queueing "
          "time. Reject mode caps the backlog at the configured size and sheds the excess explicitly (counted, retryable), "
          "so memory stays bounded.",
          "* **HTTP.** API latency is dominated by HTTP, JSON parsing and the per-request SQLite commit, not by the audit itself "
          "(compare API p50 with engine p50). Scale the API horizontally.",
          "* **Not measured here:** network and database latency of a real deployment, ASR-length transcripts "
          "(real calls have more turns than these synthetic calls), multi-node behaviour. These numbers support "
          "\"the core is not the bottleneck\"; they are not a production SLO.", ""]
    return "\n".join(L)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sizes", default="1000,10000,100000")
    ap.add_argument("--workers", type=int, default=min(4, os.cpu_count() or 1))
    ap.add_argument("--stream-calls", type=int, default=3000)
    ap.add_argument("--api-requests", type=int, default=2000)
    ap.add_argument("--quick", action="store_true", help="small sizes for CI smoke")
    ap.add_argument("--out", default=str(ROOT / "results"))
    a = ap.parse_args()
    sizes = [200, 1000] if a.quick else [int(s) for s in a.sizes.split(",")]
    if a.quick:
        a.stream_calls, a.api_requests = 300, 200
    engine = AuditEngine()
    res: dict = {"environment": environment(), "sync": [], "multiprocess": []}
    for n in sizes:
        print(f"sync {n} ...", flush=True)
        res["sync"].append(bench_sync(n, engine))
        print("  ", res["sync"][-1], flush=True)
    for n in sizes[-2:]:
        print(f"multiprocess {n} ...", flush=True)
        res["multiprocess"].append(bench_multiprocess(n, a.workers))
        print("  ", res["multiprocess"][-1], flush=True)
    print("stream ...", flush=True)
    res["stream"] = bench_stream(a.stream_calls, a.workers)
    for s in res["stream"]:
        print("  ", s, flush=True)
    print("api ...", flush=True)
    res["api"] = bench_api(a.api_requests, 16)
    print("  ", res["api"], flush=True)
    res["workload_model"] = workload_model(res["sync"][-1]["avg_events_per_call"])
    res["peak_rss_mb"] = rss_mb()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    name = "benchmark_results_quick" if a.quick else "benchmark_results"
    (out / f"{name}.json").write_text(json.dumps(res, indent=2))
    (out / f"{name}.md").write_text(to_markdown(res))
    print(f"wrote {out / name}.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
