r"""Asynchronous streaming pipeline with bounded queue, backpressure,
idempotent ingestion, retry with back-off and a dead-letter file.

    producer --put--> [bounded asyncio.Queue] --N workers--> audit (executor)
                                                       \--> single writer --> AuditStore
                                                                 \--(store down)--> retry --> DLQ

* Backpressure: ``mode="block"`` makes ``submit`` await when the queue is full
  (the caller slows down); ``mode="reject"`` returns False immediately so an
  HTTP front-end can answer 429. Either way memory is bounded by
  ``max_queue``.
* Idempotency: a call_id already accepted is not enqueued again
  (in-memory index + UNIQUE constraint in the store as the second line).
* Downstream failure: the writer retries ``max_retries`` times with
  exponential back-off; then the result is appended to a dead-letter JSONL
  file (redacted content only) so nothing is lost and it can be replayed.

The core engine is CPU-bound pure Python; workers therefore run it in an
executor (threads by default; a ProcessPoolExecutor can be passed in).
"""
from __future__ import annotations

import asyncio
import json
import time
from concurrent.futures import Executor, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from src.core.engine import AuditEngine
from src.core.models import AuditResult
from src.ingestion.batch import DedupIndex, conflict_result


class Sink(Protocol):
    def save(self, r: AuditResult) -> Any: ...


@dataclass(slots=True)
class StreamMetrics:
    submitted: int = 0
    accepted: int = 0
    rejected_backpressure: int = 0
    duplicates: int = 0
    conflicts: int = 0
    processed: int = 0
    persisted: int = 0
    dead_lettered: int = 0
    write_retries: int = 0
    errors: int = 0
    max_backlog: int = 0
    backlog_samples: list[tuple[float, int]] = field(default_factory=list)
    e2e_latency_ms: list[float] = field(default_factory=list)


class StreamPipeline:
    def __init__(self, sink: Sink, engine: AuditEngine | None = None, workers: int = 4, max_queue: int = 1000,
                 mode: str = "block", executor: Executor | None = None, max_retries: int = 3,
                 retry_base_s: float = 0.01, dlq_path: str | Path | None = None) -> None:
        assert mode in ("block", "reject")
        self.engine = engine or AuditEngine()
        self.sink = sink
        self.workers = workers
        self.mode = mode
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=max_queue)
        self.out: asyncio.Queue = asyncio.Queue(maxsize=max_queue)
        self.executor = executor or ThreadPoolExecutor(max_workers=workers)
        self.max_retries = max_retries
        self.retry_base_s = retry_base_s
        self.dlq_path = Path(dlq_path) if dlq_path else None
        self.metrics = StreamMetrics()
        self.dedup = DedupIndex()
        self._tasks: list[asyncio.Task] = []
        self._t0 = time.perf_counter()

    # ------------------------------------------------------------------ #
    async def start(self) -> None:
        self._t0 = time.perf_counter()
        self._tasks = [asyncio.create_task(self._worker()) for _ in range(self.workers)]
        self._tasks.append(asyncio.create_task(self._writer()))

    async def submit(self, raw: Any) -> bool:
        m = self.metrics
        m.submitted += 1
        kind = self.dedup.classify(raw)
        if kind == "duplicate":
            m.duplicates += 1
            return True  # idempotent: acknowledged, not re-processed
        if kind == "conflict":
            m.conflicts += 1
            await self.out.put((time.perf_counter(), conflict_result(self.engine, raw)))
            return True
        item = (time.perf_counter(), raw)
        if self.mode == "reject":
            try:
                self.queue.put_nowait(item)
            except asyncio.QueueFull:
                m.rejected_backpressure += 1
                # allow a later retry of the same call_id
                if isinstance(raw, dict) and isinstance(raw.get("call_id"), str):
                    self.dedup.seen.pop(raw["call_id"], None)
                return False
        else:
            await self.queue.put(item)
        m.accepted += 1
        qs = self.queue.qsize()
        if qs > m.max_backlog:
            m.max_backlog = qs
        return True

    async def drain(self) -> StreamMetrics:
        await self.queue.join()
        await self.out.join()
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        return self.metrics

    def sample_backlog(self) -> None:
        self.metrics.backlog_samples.append((round(time.perf_counter() - self._t0, 3), self.queue.qsize()))

    # ------------------------------------------------------------------ #
    async def _worker(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            t_in, raw = await self.queue.get()
            try:
                result = await loop.run_in_executor(self.executor, self.engine.audit, raw)
                self.metrics.processed += 1
                await self.out.put((t_in, result))
            except Exception:  # engine.audit is total; this guards executor failures
                self.metrics.errors += 1
            finally:
                self.queue.task_done()

    async def _writer(self) -> None:
        while True:
            t_in, result = await self.out.get()
            try:
                await self._persist(result)
                self.metrics.e2e_latency_ms.append((time.perf_counter() - t_in) * 1000)
            finally:
                self.out.task_done()

    async def _persist(self, result: AuditResult) -> None:
        for attempt in range(self.max_retries + 1):
            try:
                self.sink.save(result)
                self.metrics.persisted += 1
                return
            except Exception:
                if attempt < self.max_retries:
                    self.metrics.write_retries += 1
                    await asyncio.sleep(self.retry_base_s * (2 ** attempt))
        self.metrics.dead_lettered += 1
        if self.dlq_path:
            self.dlq_path.parent.mkdir(parents=True, exist_ok=True)
            with self.dlq_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(json.loads(result.model_dump_json())) + "\n")
