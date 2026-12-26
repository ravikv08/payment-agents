"""FastAPI service: step visualiser UI + streaming agent API. Runs locally (uvicorn) or as a Databricks App.

POST /api/ask      {"question": str, "pattern": "single"|"orchestrator", "slow_motion": float} -> text/event-stream
GET  /api/runs                         -> recent runs (status: running|completed|partial|cancelled|blocked)
GET  /api/runs/{run_id}/tasks          -> durable task records for a run
GET  /api/runs/{run_id}/events         -> recorded event log (replay; never re-executes)
POST /api/runs/{run_id}/cancel         -> cancel an in-flight run (tasks marked cancelled)
POST /api/runs/{run_id}/resume         -> resume an interrupted orchestrator run from its last checkpoint (SSE)
GET  /api/examples                                          -> example prompts
GET  /api/audit?n=50                                        -> your audit records (operators: everyone's)
GET  /api/health                                            -> the process is up
GET  /api/ready                                             -> it can answer questions (503 when it cannot)
GET  /api/metrics                                           -> Prometheus text (operators)

Runs belong to the user who started them; app/platform.py holds the access rules, limits, headers and logging.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import re
import uuid
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Response
from fastapi import Path as PathParam
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field

from app import api_v1
from app.platform import (AUDIT_LOST, CAPACITY, OperatorUser, Question, RequestLog, User, is_operator, measured, operator,
                          run_access, user, visible_audit)
from finagent.security.principals import revoke_all
from finagent.agents.investigator import investigate
from finagent.agents.monitor import Monitor
from finagent.agents.orchestrator import run_question
from finagent.agents.single import run_single
from finagent import tracing
from finagent.config import SETTINGS
from finagent.data.store import get_store
from finagent.errors import UserError, public
from finagent.events import Emitter
from finagent.runtime.checkpoints import get_checkpoints
from finagent.runtime.tasks import TaskStore, public_task
from finagent.security.audit import get_audit

RunId = Annotated[str, PathParam(pattern=r"^[0-9a-f]{12}$")]
MonitorId = Annotated[str, PathParam(pattern=r"^[\w-]{1,40}$")]
STATIC = Path(__file__).parent / "static"
EXAMPLES = [
    "Give me a full end-to-end Apple Wallet health report for the last 7 days",
    "How is fraud performing and are we missing any fraudulent transactions?",
    "What is our chargeback rate and which reasons drive it?",
    "Show transaction volume and top merchants",
]

SETTINGS.check_production_safety()


@contextlib.asynccontextmanager
async def lifespan(_: FastAPI):
    # Queries run in this pool. Python's default (CPU count + 4) is too small for work that mostly waits on a warehouse.
    asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=32, thread_name_prefix="finagent"))
    warm = asyncio.create_task(api_v1.start_runtime())
    yield
    warm.cancel()
    for t in list(LIVE.values()):  # cancelled runs save their state, so they can be resumed after a restart
        t.cancel()
    await asyncio.gather(*LIVE.values(), return_exceptions=True)
    await api_v1.stop_runtime()
    await asyncio.to_thread(get_audit().flush)
    await asyncio.to_thread(revoke_all)


app = FastAPI(title="FinAgent Intelligence", version="0.5.0", lifespan=lifespan)
app.include_router(api_v1.router, dependencies=[Depends(user)])
app.add_middleware(RequestLog)


class Ask(BaseModel):
    question: Question
    slow_motion: float = Field(default=0.0, ge=0.0, le=5.0)
    pattern: Literal["single", "orchestrator", "investigator"] = "single"
    alert_id: str | None = Field(default=None, max_length=200)
    engine: Literal["custom", "langgraph"] | None = None  # orchestrator only; default FINAGENT_ORCHESTRATOR
    thread_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{12}$")  # continue a LangGraph conversation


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


@app.get("/api/ready")
async def ready() -> JSONResponse:
    """Can this server answer questions? 503 when the data or the run state cannot be reached. `degraded` lists what works
    around a problem that someone should look at. /api/health only says that the process is up."""
    async def check(fn) -> str:
        try:
            await asyncio.wait_for(fn(), 10)
            return "ok"
        except Exception as e:  # noqa: BLE001 - reported by type; the details go to the log
            return public(e, "readiness check")

    checks = {"data": await check(lambda: get_store().query("SELECT 1 AS ok", {}, 1)),
              "run_state": await check(lambda: asyncio.to_thread(get_checkpoints().list_runs, 1))}
    degraded = [what for what, bad in (("alert monitor failed to start", api_v1.Runtime.monitor_error),
                                       ("audit records are not reaching the durable table", get_audit().lost)) if bad]
    ok = all(v == "ok" for v in checks.values())
    return JSONResponse({"ready": ok, "checks": checks, "degraded": degraded}, status_code=200 if ok else 503)


@app.get("/api/metrics", dependencies=[Depends(operator)])
async def metrics() -> Response:
    AUDIT_LOST.set(get_audit().lost)
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/api/audit")
async def audit(who: User, n: int = Query(default=50, ge=1, le=500)) -> dict:
    ok, count = await asyncio.to_thread(get_audit().status)
    return {"chain_valid": ok, "records_checked": count, "records": await asyncio.to_thread(visible_audit, who, n)}


# --------------------------------------------------------------------------- agent runs
LIVE: dict[str, asyncio.Task] = {}


def _stream(em: Emitter, who: str, pattern: str, work: Callable[[], Awaitable[object]]) -> StreamingResponse:
    """Run `work` under the capacity and time limits and stream its events. The caller has already checked access."""
    CAPACITY.take(who)

    async def runner() -> None:
        with measured(pattern) as m:
            try:
                async with asyncio.timeout(SETTINGS.run_timeout_s + 60 * em.slow_motion):
                    await work()
                m["outcome"] = "ok"
            except asyncio.CancelledError:
                m["outcome"] = "cancelled"
                await em.emit("error", message="run cancelled")
            except TimeoutError:
                m["outcome"] = "timed_out"
                await em.emit("error", message=f"The run was stopped after {SETTINGS.run_timeout_s:.0f} seconds. Try a shorter period "
                                               f"or a narrower question. Reference: {em.run_id}")
            except UserError as e:
                m["outcome"] = "rejected"
                await em.emit("error", message=str(e))
            except Exception as e:  # noqa: BLE001 - logged in full under the run id; the user gets the reference
                await em.emit("error", message=f"The run failed ({public(e, f'run {em.run_id}')}). Reference: {em.run_id}")
            finally:
                info = get_checkpoints().run_info(em.run_id) if m["outcome"] != "ok" else None
                if info and info["status"] == "running":  # a run that has ended must not look alive
                    get_checkpoints().finish(em.run_id, "cancelled" if m["outcome"] == "cancelled" else "failed")
                await em.close()

    task = asyncio.create_task(runner())
    LIVE[em.run_id] = task

    def done(_: asyncio.Task) -> None:  # a callback also runs when the task is cancelled before its first step
        CAPACITY.give(who)
        LIVE.pop(em.run_id, None)
        em.queue.put_nowait(None)
    task.add_done_callback(done)

    async def stream():
        try:
            while (ev := await em.queue.get()) is not None:
                yield f"data: {json.dumps(ev, default=str)}\n\n"
        finally:
            task.cancel()  # the reader has gone; no effect on a finished run

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/ask")
async def ask(body: Ask, who: User) -> StreamingResponse:
    if SETTINGS.auth == "demo":  # a visitor's question must not appear on an alert that everyone sees, and pacing holds a slot
        body = body.model_copy(update={"alert_id": None, "slow_motion": min(body.slow_motion, 1.0)})
    em = Emitter(uuid.uuid4().hex[:12], body.slow_motion, persist=True)

    async def work() -> None:
        get_checkpoints().set_owner(em.run_id, who, shared=bool(body.alert_id))
        if body.alert_id:  # launched from an alert: link the run so its findings become the alert's evidence
            Monitor(api_v1.OPS).link_run(body.alert_id, em.run_id, who)
        if body.pattern == "investigator":
            day = re.search(r"\b(20\d\d-\d\d-\d\d)\b", body.question)
            await investigate(body.question, day=day.group(1) if day else None, emitter=em, user=who)
        elif body.pattern == "single":
            await run_single(body.question, em, user=who)
        else:
            await run_question(body.question, em, user=who, engine=body.engine, thread_id=body.thread_id)

    return _stream(em, who, body.pattern, work)


@app.get("/api/runs")
async def runs(who: User, limit: int = Query(default=20, ge=1, le=200)) -> list[dict]:
    return get_checkpoints().list_runs(limit, None if is_operator(who) else who)


@app.get("/api/runs/{run_id}/events")
async def run_events(run_id: RunId, who: User) -> dict:
    """Recorded execution log for replay. Replay re-renders these events; it never re-runs agents or queries."""
    run_access(run_id, who)
    cp = get_checkpoints()
    info, evs = cp.run_info(run_id), cp.events(run_id)
    if not info and not evs:
        raise HTTPException(404, "unknown run")
    return {"run": info, "recorded": True, "events": evs}


@app.get("/api/runs/{run_id}/tasks")
async def run_tasks(run_id: RunId, who: User) -> list[dict]:
    run_access(run_id, who)
    return [public_task(t) for t in TaskStore(get_checkpoints()).for_run(run_id)]


@app.post("/api/runs/{run_id}/cancel")
async def cancel(run_id: RunId, who: User) -> dict:
    run_access(run_id, who, change=True)
    t = LIVE.get(run_id)
    if not t:
        return {"run_id": run_id, "cancelled": False, "reason": "not running in this process"}
    t.cancel()
    return {"run_id": run_id, "cancelled": True}


@app.post("/api/runs/{run_id}/resume")
async def resume(run_id: RunId, who: User) -> StreamingResponse:
    run_access(run_id, who, change=True)
    info = get_checkpoints().run_info(run_id)
    if not info or info["pattern"] != "orchestrator":
        raise HTTPException(404, "unknown orchestrator run")
    if run_id in LIVE:
        raise HTTPException(409, "this run is still in progress")
    em = Emitter(run_id)
    return _stream(em, who, "orchestrator", lambda: run_question(info["question"], em, user=who, run_id=run_id, resume=True))


# --------------------------------------------------------------------------- persistent monitor (pattern 4)
MON_LOCK = asyncio.Lock()


class Advance(BaseModel):
    up_to: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2})?$")
    max_ticks: int = Field(default=24, ge=1, le=24 * 31)
    escalate: bool = False


@app.get("/api/monitor/{monitor_id}", dependencies=[Depends(operator)])
async def monitor_state(monitor_id: MonitorId) -> dict:
    m = Monitor(monitor_id)
    return {"state": await m.init(), "alerts": m.alerts()}


@app.post("/api/monitor/{monitor_id}/advance", dependencies=[Depends(operator)])
async def monitor_advance(monitor_id: MonitorId, body: Advance) -> dict:
    """Event trigger (batch_landed) or manual catch-up. Serialised so two triggers never evaluate the same window at once."""
    from datetime import datetime

    async with MON_LOCK:
        m = Monitor(monitor_id)
        r = await m.run_until(datetime.fromisoformat(body.up_to) if body.up_to else None, max_ticks=body.max_ticks,
                              escalate=body.escalate)
    return {"result": r, "alerts": m.alerts()}


@app.post("/api/monitor/{monitor_id}/pause", dependencies=[Depends(operator)])
async def monitor_pause(monitor_id: MonitorId) -> dict:
    return Monitor(monitor_id).pause()


@app.post("/api/monitor/{monitor_id}/resume", dependencies=[Depends(operator)])
async def monitor_resume(monitor_id: MonitorId) -> dict:
    return Monitor(monitor_id).resume()


@app.post("/api/monitor/{monitor_id}/alerts/{dedup_key}/ack")
async def monitor_ack(monitor_id: MonitorId, dedup_key: str, who: OperatorUser) -> dict:
    Monitor(monitor_id).acknowledge(dedup_key, who)
    return {"acknowledged": dedup_key}


@app.get("/api/memory/findings", dependencies=[Depends(user)])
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
