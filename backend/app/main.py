"""FastAPI service: step visualiser UI + streaming agent API. Runs locally (uvicorn) or as a Databricks App.

POST /api/ask      {"question": str, "pattern": "single"|"orchestrator", "slow_motion": float} -> text/event-stream
GET  /api/runs                         -> recent runs (status: running|completed|partial|cancelled|blocked)
GET  /api/runs/{run_id}/tasks          -> durable task records for a run
GET  /api/runs/{run_id}/events         -> recorded event log (replay; never re-executes)
POST /api/runs/{run_id}/cancel         -> cancel an in-flight run (tasks marked cancelled)
POST /api/runs/{run_id}/resume         -> resume an interrupted orchestrator run from its last checkpoint (SSE)
GET  /api/examples                                          -> example prompts
GET  /api/audit?n=50                                        -> recent audit records (metadata only)
GET  /api/health
"""
from __future__ import annotations

import asyncio
import json
import re
import uuid
from typing import Literal
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from app import api_v1
from finagent.security.principals import revoke_all
from finagent.agents.investigator import investigate
from finagent.agents.monitor import Monitor
from finagent.agents.orchestrator import run_question
from finagent.agents.single import run_single
from finagent import tracing
from finagent.config import SETTINGS
from finagent.events import Emitter
from finagent.runtime.checkpoints import get_checkpoints
from finagent.runtime.tasks import TaskStore
from finagent.security.audit import get_audit, verify_chain

STATIC = Path(__file__).parent / "static"
EXAMPLES = [
    "Give me a full end-to-end Apple Wallet health report for the last 7 days",
    "How is fraud performing and are we missing any fraudulent transactions?",
    "What is our chargeback rate and which reasons drive it?",
    "Show transaction volume and top merchants",
]

SETTINGS.check_production_safety()
app = FastAPI(title="FinAgent Intelligence", version="0.4.0")
app.include_router(api_v1.router)


@app.on_event("startup")
async def _startup() -> None:
    asyncio.get_event_loop().create_task(api_v1.start_runtime())


@app.on_event("shutdown")
async def _shutdown() -> None:
    await api_v1.stop_runtime()
    await asyncio.to_thread(revoke_all)


class Ask(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    slow_motion: float = Field(default=0.0, ge=0.0, le=5.0)
    pattern: Literal["single", "orchestrator", "investigator"] = "single"
    alert_id: str | None = Field(default=None, max_length=200)
    engine: Literal["custom", "langgraph"] | None = None  # orchestrator only; default FINAGENT_ORCHESTRATOR
    thread_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{12}$")  # continue a LangGraph conversation


def _user(req: Request) -> str:
    # Databricks Apps injects the signed-in user's identity; locally we fall back to a fixed id.
    return req.headers.get("x-forwarded-email") or req.headers.get("x-forwarded-user") or "local-user"


@app.get("/classic")
async def classic() -> FileResponse:
    """Phase 1-3 step visualiser, kept for the pattern demos."""
    return FileResponse(STATIC / "index.html")


@app.get("/api/health")
async def health() -> dict:
    return {"ok": True, "llm": SETTINGS.resolved_llm, "data_backend": SETTINGS.data_backend,
            "agent_identity": SETTINGS.agent_identity, "ontology": SETTINGS.ontology, "orchestrator": SETTINGS.orchestrator,
            "tracing": await asyncio.to_thread(tracing.status),
            "mode_label": ("LOCAL MODE: DuckDB + deterministic stand-in (no live Databricks or Claude calls)"
                           if SETTINGS.resolved_llm == "standin" and SETTINGS.data_backend == "local" else
                           f"data={SETTINGS.data_backend}, llm={SETTINGS.resolved_llm}")}


@app.get("/api/examples")
async def examples() -> list[str]:
    return EXAMPLES


@app.get("/api/audit")
async def audit(n: int = 50) -> JSONResponse:
    a = get_audit()
    ok, count = verify_chain(a.path) if a.path.exists() else (True, 0)
    return JSONResponse({"chain_valid": ok, "records_checked": count, "records": a.tail(min(n, 500))})


@app.post("/api/ask")
async def ask(body: Ask, req: Request) -> StreamingResponse:
    em = Emitter(uuid.uuid4().hex[:12], body.slow_motion, persist=True)
    user = _user(req)

    async def runner() -> None:
        try:
            if body.alert_id:  # launched from an alert: link the run so its findings become the alert's evidence
                Monitor(api_v1.OPS).link_run(body.alert_id, em.run_id, user)
            if body.pattern == "investigator":
                day = re.search(r"\b(20\d\d-\d\d-\d\d)\b", body.question)
                await investigate(body.question, day=day.group(1) if day else None, emitter=em, user=user)
            else:
                if body.pattern == "single":
                    await run_single(body.question, em, user=user)
                else:
                    await run_question(body.question, em, user=user, engine=body.engine, thread_id=body.thread_id)
        except asyncio.CancelledError:
            await em.emit("error", message="run cancelled")
        except Exception as e:  # noqa: BLE001
            await em.emit("error", message=f"{type(e).__name__}: {e}")
        finally:
            await em.close()

    async def stream():
        task = asyncio.create_task(runner())
        LIVE[em.run_id] = task
        try:
            while True:
                ev = await em.queue.get()
                if ev is None:
                    break
                yield f"data: {json.dumps(ev, default=str)}\n\n"
        finally:
            LIVE.pop(em.run_id, None)
            if not task.done():
                task.cancel()

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


LIVE: dict[str, asyncio.Task] = {}


@app.get("/api/runs")
async def runs(limit: int = 20) -> list[dict]:
    return get_checkpoints().list_runs(min(limit, 200))


@app.get("/api/runs/{run_id}/events")
async def run_events(run_id: str) -> JSONResponse:
    """Recorded execution log for replay. Replay re-renders these events; it never re-runs agents or queries."""
    if not re.fullmatch(r"[0-9a-f]{12}", run_id):
        return JSONResponse({"error": "invalid run id"}, status_code=400)
    cp = get_checkpoints()
    info = cp.run_info(run_id)
    evs = cp.events(run_id)
    if not info and not evs:
        return JSONResponse({"error": "unknown run"}, status_code=404)
    return JSONResponse({"run": info, "recorded": True, "events": evs})


@app.get("/api/runs/{run_id}/tasks")
async def run_tasks(run_id: str) -> list[dict]:
    return [{k: v for k, v in t.items() if k != "result_json"} for t in TaskStore(get_checkpoints()).for_run(run_id)]


@app.post("/api/runs/{run_id}/cancel")
async def cancel(run_id: str) -> dict:
    t = LIVE.get(run_id)
    if not t:
        return {"run_id": run_id, "cancelled": False, "reason": "not running in this process"}
    t.cancel()
    return {"run_id": run_id, "cancelled": True}


@app.post("/api/runs/{run_id}/resume")
async def resume(run_id: str, req: Request) -> StreamingResponse:
    info = get_checkpoints().run_info(run_id)
    if not info or info["pattern"] != "orchestrator":
        return JSONResponse({"error": "unknown orchestrator run"}, status_code=404)
    em = Emitter(run_id)

    async def runner() -> None:
        try:
            await run_question(info["question"], em, user=_user(req), run_id=run_id, resume=True)
        except Exception as e:  # noqa: BLE001
            await em.emit("error", message=f"{type(e).__name__}: {e}")
        finally:
            await em.close()

    async def stream():
        task = asyncio.create_task(runner())
        LIVE[run_id] = task
        try:
            while (ev := await em.queue.get()) is not None:
                yield f"data: {json.dumps(ev, default=str)}\n\n"
        finally:
            LIVE.pop(run_id, None)

    return StreamingResponse(stream(), media_type="text/event-stream")


# --------------------------------------------------------------------------- persistent monitor (pattern 4)
MON_LOCK = asyncio.Lock()


class Advance(BaseModel):
    up_to: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2})?$")
    max_ticks: int = Field(default=24, ge=1, le=24 * 31)
    escalate: bool = False


@app.get("/api/monitor/{monitor_id}")
async def monitor_state(monitor_id: str) -> dict:
    m = Monitor(monitor_id)
    return {"state": await m.init(), "alerts": m.alerts()}


@app.post("/api/monitor/{monitor_id}/advance")
async def monitor_advance(monitor_id: str, body: Advance) -> dict:
    """Event trigger (batch_landed) or manual catch-up. Serialised so two triggers never evaluate the same window at once."""
    from datetime import datetime

    async with MON_LOCK:
        m = Monitor(monitor_id)
        r = await m.run_until(datetime.fromisoformat(body.up_to) if body.up_to else None, max_ticks=body.max_ticks,
                              escalate=body.escalate)
    return {"result": r, "alerts": m.alerts()}


@app.post("/api/monitor/{monitor_id}/pause")
async def monitor_pause(monitor_id: str) -> dict:
    return Monitor(monitor_id).pause()


@app.post("/api/monitor/{monitor_id}/resume")
async def monitor_resume(monitor_id: str) -> dict:
    return Monitor(monitor_id).resume()


@app.post("/api/monitor/{monitor_id}/alerts/{dedup_key}/ack")
async def monitor_ack(monitor_id: str, dedup_key: str, req: Request) -> dict:
    Monitor(monitor_id).acknowledge(dedup_key, _user(req))
    return {"acknowledged": dedup_key}


@app.get("/api/memory/findings")
async def memory_findings(entity: str) -> list[dict]:
    """Episodic memory lookup. Results are labelled prior_unverified: hints, never a source for numbers."""
    from finagent.memory.store import Memory

    return Memory(get_checkpoints()).recall(entity, k=10)


# --------------------------------------------------------------------------- Command Center UI (static Next.js export)
UI = Path(__file__).resolve().parents[2] / "frontend" / "out"
if UI.exists():
    from fastapi.staticfiles import StaticFiles

    app.mount("/", StaticFiles(directory=UI, html=True), name="ui")
else:
    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")
