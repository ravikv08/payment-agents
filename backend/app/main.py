"""FastAPI service: step visualiser UI + streaming agent API. Runs locally (uvicorn) or as a Databricks App.

POST /api/ask      {"question": str, "pattern": "single"|"orchestrator", "slow_motion": float} -> text/event-stream
GET  /api/runs                         -> recent runs (status: running|completed|partial|cancelled|blocked)
GET  /api/runs/{run_id}/tasks          -> durable task records for a run
POST /api/runs/{run_id}/cancel         -> cancel an in-flight run (tasks marked cancelled)
POST /api/runs/{run_id}/resume         -> resume an interrupted orchestrator run from its last checkpoint (SSE)
GET  /api/examples                                          -> example prompts
GET  /api/audit?n=50                                        -> recent audit records (metadata only)
GET  /api/health
"""
from __future__ import annotations

import asyncio
import json
import uuid
from typing import Literal
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from finagent.agents.orchestrator import run_question
from finagent.agents.single import run_single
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
app = FastAPI(title="FinAgent Intelligence", version="0.3.0")


class Ask(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    slow_motion: float = Field(default=0.0, ge=0.0, le=5.0)
    pattern: Literal["single", "orchestrator"] = "single"


def _user(req: Request) -> str:
    # Databricks Apps injects the signed-in user's identity; locally we fall back to a fixed id.
    return req.headers.get("x-forwarded-email") or req.headers.get("x-forwarded-user") or "local-user"


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.get("/api/health")
async def health() -> dict:
    return {"ok": True, "llm": SETTINGS.resolved_llm, "data_backend": SETTINGS.data_backend,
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
    em = Emitter(uuid.uuid4().hex[:12], body.slow_motion)
    user = _user(req)

    async def runner() -> None:
        try:
            fn = run_single if body.pattern == "single" else run_question
            await fn(body.question, em, user=user)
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
