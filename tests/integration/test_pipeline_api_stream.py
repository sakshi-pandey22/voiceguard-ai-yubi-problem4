import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from src.core.models import Verdict
from src.datagen.generator import CallGenerator
from src.ingestion.batch import read_jsonl, run_batch
from src.ingestion.stream import StreamPipeline
from src.reporting.aggregate import export_all, summarize
from src.reporting.evaluation import evaluate
from src.storage.sqlite_store import AuditStore
from tests.helpers import AI_GREETING, call


@pytest.fixture(scope="module")
def dataset():
    return CallGenerator(4242, "dev").generate(300)


class TestPipeline:
    def test_batch_parallel_equals_sequential(self, engine, dataset):
        recs, _ = dataset
        seq = run_batch(recs, workers=1, engine=engine).results
        par = run_batch(recs, workers=2, engine=engine, chunksize=16).results
        strip = lambda r: (r.call_id, r.verdict, r.risk.score, sorted(f.finding_id for f in r.findings))  # noqa: E731
        assert [strip(r) for r in seq] == [strip(r) for r in par]

    def test_unseen_seed_deterministic_categories_exact(self, engine, dataset):
        """Generalisation check on a seed never used in development: deterministic categories must be exact."""
        recs, labels = dataset
        ev = evaluate(run_batch(recs, engine=engine).results, labels)
        for c in ("MISSING_CONSENT", "UNAPPROVED_ACTION", "DUPLICATE_ACTION", "UNAUTHORIZED_ACTION"):
            v = ev["per_category"][c]
            if v["support"]:
                assert v["fp"] == 0 and v["fn"] == 0, (c, v)
        assert ev["verdict_confusion"]["INVALID"]["INVALID"] == sum(1 for lab in labels if lab["expected_verdict"] == "INVALID")

    def test_reports_export_without_raw_pii(self, engine, tmp_path):
        rec = call([("agent", AI_GREETING), ("user", "my card is 4111 1111 1111 1111"),
                    ("agent", "Card 4111 1111 1111 1111 noted. Share the OTP please.")])
        r = engine.audit(rec)
        from src.core.config import default_settings
        paths = export_all([r], summarize([r], default_settings()), tmp_path)
        for p in tmp_path.rglob("*"):
            if p.is_file():
                assert "4111 1111" not in p.read_text(), p
        assert paths["findings_csv"]

    def test_call_level_dedup_and_conflict(self, engine):
        rec = call([("agent", AI_GREETING), ("user", "hi")], call_id="dup")
        changed = json.loads(json.dumps(rec)); changed["turns"][1]["text"] = "different"
        out = run_batch([rec, rec, changed], engine=engine)
        assert out.redelivered == 1 and out.conflicts == 1
        assert sum(1 for r in out.results if r.verdict == Verdict.INVALID) == 1

    def test_read_jsonl_malformed_line(self, tmp_path, engine):
        p = tmp_path / "x.jsonl"
        p.write_text(json.dumps(call([("agent", AI_GREETING), ("user", "hi")])) + "\n{broken\n")
        res = run_batch(read_jsonl(p), engine=engine).results
        assert [r.verdict for r in res] == [Verdict.COMPLIANT, Verdict.INVALID]


class TestAPI:
    @pytest.fixture()
    def client(self, tmp_path, monkeypatch):
        monkeypatch.setenv("VOICEGUARD_API_KEY", "test-key")
        monkeypatch.setenv("VOICEGUARD_DB", str(tmp_path / "api.db"))
        import src.api.app as appmod
        appmod.STATE = None
        return TestClient(appmod.app), {"X-API-Key": "test-key"}

    def test_auth_required(self, client):
        c, _ = client
        assert c.post("/v1/audit", json={}).status_code == 401
        assert c.post("/v1/audit", json={}, headers={"X-API-Key": "wrong"}).status_code == 401
        assert c.get("/healthz").status_code == 200

    def test_audit_duplicate_summary_and_review(self, client):
        c, h = client
        rec = call([("agent", AI_GREETING), ("user", "hi"), ("agent", "Share your OTP now.")], call_id="api-1")
        r1 = c.post("/v1/audit", json=rec, headers=h).json()
        assert r1["status"] == "stored" and "SENSITIVE_DATA_REQUEST" in r1["violations"]
        assert c.post("/v1/audit", json=rec, headers=h).json()["status"] == "duplicate"
        s = c.get("/v1/reports/summary", headers=h).json()
        assert s["total_calls"] == 1 and s["audit_chain"]["verified"]
        detail = c.get("/v1/calls/api-1", headers=h).json()
        assert detail["verdict"] == "NON_COMPLIANT"
        assert c.get("/v1/review-queue", headers=h).json()[0]["call_id"] == "api-1"
        assert c.get("/v1/calls/nope", headers=h).status_code == 404

    def test_malformed_body_is_invalid_not_500(self, client):
        c, h = client
        r = c.post("/v1/audit", content=b"{not json", headers={**h, "content-type": "application/json"})
        assert r.status_code == 200 and r.json()["verdict"] == "INVALID"

    def test_body_limit_and_batch(self, client):
        c, h = client
        big = b"x" * (1_048_576 + 10)
        assert c.post("/v1/audit", content=big, headers={**h, "content-type": "application/json"}).status_code == 413
        recs = [call([("agent", AI_GREETING), ("user", "hi")], call_id=f"b{i}") for i in range(5)]
        out = c.post("/v1/audit/batch", json=recs, headers=h).json()
        assert len(out["results"]) == 5
        assert c.post("/v1/audit/batch", json={"a": 1}, headers=h).status_code == 400

    def test_metadata_endpoints(self, client):
        c, _ = client
        assert len(c.get("/v1/policies").json()) == 12
        assert {i["id"] for i in c.get("/v1/invariants").json()} == {f"INV-{i}" for i in range(1, 8)}


class FlakySink:
    def __init__(self, fail_times):
        self.fail_times = fail_times
        self.saved = []

    def save(self, r):
        if self.fail_times > 0:
            self.fail_times -= 1
            raise ConnectionError("db down")
        self.saved.append(r.call_id)


class TestStream:
    def _run(self, pipeline, recs):
        async def go():
            await pipeline.start()
            acks = [await pipeline.submit(r) for r in recs]
            m = await pipeline.drain()
            return acks, m
        return asyncio.run(go())

    def test_concurrent_processing_and_idempotency(self, engine, dataset):
        recs, _ = dataset
        sink = FlakySink(0)
        p = StreamPipeline(sink, engine=engine, workers=4, max_queue=32)
        acks, m = self._run(p, recs[:100] + recs[:20])  # 20 redeliveries
        assert all(acks) and m.duplicates == 20 and len(sink.saved) == 100 == len(set(sink.saved))
        assert m.max_backlog <= 32 and m.errors == 0

    def test_retry_then_success(self, engine):
        sink = FlakySink(2)
        p = StreamPipeline(sink, engine=engine, workers=1, max_retries=3, retry_base_s=0.001)
        _, m = self._run(p, [call([("agent", AI_GREETING), ("user", "hi")])])
        assert sink.saved and m.write_retries == 2 and m.dead_lettered == 0

    def test_dead_letter_when_store_down(self, engine, tmp_path):
        sink = FlakySink(10**9)
        dlq = tmp_path / "dlq.jsonl"
        p = StreamPipeline(sink, engine=engine, workers=2, max_retries=2, retry_base_s=0.001, dlq_path=dlq)
        recs = [call([("agent", AI_GREETING), ("user", "hi")], call_id=f"z{i}") for i in range(5)]
        _, m = self._run(p, recs)
        assert m.dead_lettered == 5 and len(dlq.read_text().splitlines()) == 5

    def test_reject_mode_backpressure(self, engine):
        class SlowSink(FlakySink):
            def save(self, r):
                import time; time.sleep(0.005); super().save(r)

        sink = SlowSink(0)
        p = StreamPipeline(sink, engine=engine, workers=1, max_queue=3, mode="reject")
        recs = [call([("agent", AI_GREETING), ("user", "hi")], call_id=f"r{i}") for i in range(50)]

        async def go():
            await p.start()
            # submit everything without yielding -> queue fills -> rejections
            acks = [await p.submit(r) for r in recs]
            await p.drain()
            return acks
        acks = asyncio.run(go())
        assert p.metrics.rejected_backpressure > 0 and p.metrics.max_backlog <= 3
        assert False in acks

    def test_store_unique_constraint_is_second_line(self, engine, tmp_path):
        s = AuditStore(tmp_path / "u.db")
        r = engine.audit(call([("agent", AI_GREETING), ("user", "hi")]))
        assert s.save(r).stored and not s.save(r).stored and s.count() == 1
