"""FastAPI service: step visualiser UI + streaming agent API. Runs locally (uvicorn) or as a Databricks App.

POST /api/ask      {"question": str, "pattern": "single"|"orchestrator", "slow_motion": float} -> text/event-stream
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
from finagent.security.audit import get_audit, verify_chain

STATIC = Path(__file__).parent / "static"
EXAMPLES = [
    "Give me a full end-to-end Apple Wallet health report for the last 7 days",
    "How is fraud performing and are we missing any fraudulent transactions?",
    "What is our chargeback rate and which reasons drive it?",
    "Show transaction volume and top merchants",
]

SETTINGS.check_production_safety()
app = FastAPI(title="FinAgent Intelligence", version="0.2.0")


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
        except Exception as e:  # noqa: BLE001
            await em.emit("error", message=f"{type(e).__name__}: {e}")
        finally:
            await em.close()

    async def stream():
        task = asyncio.create_task(runner())
        try:
            while True:
                ev = await em.queue.get()
                if ev is None:
                    break
                yield f"data: {json.dumps(ev, default=str)}\n\n"
        finally:
            if not task.done():
                task.cancel()

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
