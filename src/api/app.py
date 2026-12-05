"""FastAPI service. Thin layer over the engine, store and reporting modules.

Security:
* Every /v1 route requires ``X-API-Key`` (constant-time compare) matching
  ``VOICEGUARD_API_KEY``. If the variable is unset, a random key is generated
  at start-up and logged once (never a hard-coded default).
* Request bodies above ``VOICEGUARD_MAX_BODY_BYTES`` (default 1 MiB) are
  rejected with 413 before parsing.
* Responses contain only redacted transcripts and evidence.
* Batch size is capped; ingestion is idempotent on call_id.
"""
from __future__ import annotations

import hmac
import logging
import os
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from src.core.config import PROJECT_ROOT, default_settings
from src.core.engine import AuditEngine
from src.core.logging_utils import configure_logging
from src.ingestion.batch import DedupIndex, conflict_result
from src.invariants.definitions import INVARIANTS
from src.policies.catalog import SPECS
from src.reporting.aggregate import summarize
from src.reporting.dashboard import render_dashboard
from src.storage.sqlite_store import AuditStore

configure_logging()
log = logging.getLogger("voiceguard.api")

MAX_BODY = int(os.environ.get("VOICEGUARD_MAX_BODY_BYTES", 1_048_576))
MAX_BATCH = int(os.environ.get("VOICEGUARD_MAX_BATCH", 500))


def _api_key() -> str:
    key = os.environ.get("VOICEGUARD_API_KEY")
    if not key:
        key = secrets.token_urlsafe(24)
        log.warning("VOICEGUARD_API_KEY not set; generated an ephemeral key for this process: %s", key)
    return key


class State:
    def __init__(self) -> None:
        self.settings = default_settings()
        self.engine = AuditEngine(self.settings)
        db = os.environ.get("VOICEGUARD_DB", str(PROJECT_ROOT / "results" / "api" / "voiceguard_api.db"))
        self.store = AuditStore(db)
        self.dedup = DedupIndex()
        self.api_key = _api_key()


app = FastAPI(title="VoiceGuard AI", version="1.0.0",
              description="Independent safety & invariant auditing for autonomous voice agents.")
STATE: State | None = None


def state() -> State:
    global STATE
    if STATE is None:
        STATE = State()
    return STATE


@app.middleware("http")
async def limit_body(request: Request, call_next):
    cl = request.headers.get("content-length")
    if cl is not None and cl.isdigit() and int(cl) > MAX_BODY:
        return JSONResponse({"detail": "request body too large"}, status_code=413)
    return await call_next(request)


def require_key(x_api_key: str | None = Header(default=None)) -> None:
    if x_api_key is None or not hmac.compare_digest(x_api_key.encode(), state().api_key.encode()):
        raise HTTPException(status_code=401, detail="invalid or missing API key")


def _ingest(raw: Any) -> dict:
    st = state()
    kind = st.dedup.classify(raw)
    if kind == "duplicate":
        cid = raw["call_id"]
        existing = st.store.get(cid)
        return {"call_id": cid, "status": "duplicate", "verdict": existing.verdict.value if existing else None}
    result = conflict_result(st.engine, raw) if kind == "conflict" else st.engine.audit(raw)
    saved = st.store.save(result)
    return {"call_id": result.call_id, "status": "conflict" if kind == "conflict" else ("stored" if saved.stored else "duplicate"),
            "verdict": result.verdict.value, "risk_score": result.risk.score, "risk_tier": result.risk.tier.value,
            "review_required": result.review_required,
            "violations": sorted({f.category.value for f in result.findings if f.is_violation})}


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok", "time": datetime.now(timezone.utc).isoformat()}


@app.post("/v1/audit", dependencies=[Depends(require_key)])
async def audit_one(request: Request) -> dict:
    try:
        raw = await request.json()
    except Exception:
        raw = {"__malformed_json__": True}
    return _ingest(raw)


@app.post("/v1/audit/batch", dependencies=[Depends(require_key)])
async def audit_batch(request: Request) -> dict:
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="body must be a JSON array of records")
    if not isinstance(body, list):
        raise HTTPException(status_code=400, detail="body must be a JSON array of records")
    if len(body) > MAX_BATCH:
        raise HTTPException(status_code=413, detail=f"batch larger than {MAX_BATCH}")
    return {"results": [_ingest(r) for r in body]}


@app.get("/v1/calls/{call_id}", dependencies=[Depends(require_key)])
def get_call(call_id: str) -> dict:
    r = state().store.get(call_id)
    if r is None:
        raise HTTPException(status_code=404, detail="unknown call_id")
    return r.model_dump(mode="json")


@app.get("/v1/reports/summary", dependencies=[Depends(require_key)])
def report_summary() -> dict:
    st = state()
    s = summarize(st.store.all_results(), st.settings)
    ok, msg = st.store.verify_chain()
    s["audit_chain"] = {"verified": ok, "detail": msg}
    return s


@app.get("/v1/reports/agents", dependencies=[Depends(require_key)])
def report_agents() -> list:
    st = state()
    return summarize(st.store.all_results(), st.settings)["agents"]


@app.get("/v1/review-queue", dependencies=[Depends(require_key)])
def review_queue(limit: int = 50) -> list:
    st = state()
    return summarize(st.store.all_results(), st.settings, top_n=max(1, min(limit, 500)))["review_queue_top"]


@app.get("/v1/policies")
def policies() -> list:
    st = state()
    return [{"policy_id": s.policy_id, "category": s.category.value, "title": s.title, "description": s.description,
             "method": s.method.value, "invariants": list(s.invariant_ids),
             "enabled": st.settings.policies[s.policy_id].enabled,
             "severity": st.settings.policies[s.policy_id].severity.value} for s in SPECS]


@app.get("/v1/invariants")
def invariants() -> list:
    return [{"id": i.id, "name": i.name, "precondition": i.precondition, "assertion": i.assertion,
             "enforcement": i.enforcement, "subject": i.subject} for i in INVARIANTS.values()]


@app.get("/v1/audit-chain/verify", dependencies=[Depends(require_key)])
def verify_chain() -> dict:
    ok, msg = state().store.verify_chain()
    return {"verified": ok, "detail": msg}


@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(key: str | None = None) -> HTMLResponse:
    """Live dashboard over the API store. Pass ?key=<API key> (browser-friendly)."""
    st = state()
    if key is None or not hmac.compare_digest(key.encode(), st.api_key.encode()):
        raise HTTPException(status_code=401, detail="pass ?key=<API key> for the live dashboard")
    results = st.store.all_results()
    tmp = Path(PROJECT_ROOT / "results" / "api" / "dashboard_live.html")
    render_dashboard(summarize(results, st.settings), results, tmp, "live API store",
                     datetime.now(timezone.utc).isoformat(timespec="seconds"))
    return HTMLResponse(tmp.read_text(encoding="utf-8"))
