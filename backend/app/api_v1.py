"""Command Center API (/api/v1). Read-only analytics over the governed gold layer, the alert workflow, the executive
briefing and the live-ingestion simulator controls.

Every number comes from a query against the gold/silver tables (query ids are returned as evidence). Nothing here
moves money, blocks a merchant or changes a limit: alert status changes are human workflow records, audited.
All data is SYNTHETIC; responses carry `simulated: true` and the UI labels them.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.platform import Question, User, is_operator, not_in_demo, operator, visible_audit
from finagent import analytics
from finagent.agents.monitor import Monitor
from finagent.alerts import investigation_request, list_alerts
from finagent.briefing import daily_briefing
from finagent.config import SETTINGS
from finagent.errors import public
from finagent.genie import EXAMPLES as genie_examples
from finagent.genie import LANE_LABEL, GenieChat, GenieUnavailable
from finagent.security.audit import get_audit

router = APIRouter(prefix="/api/v1")
Period = Literal["24h", "7d", "30d"]
OPS = "ops"  # the always-on persistent monitor that feeds the Command Center


class Runtime:
    """Process-wide state: the live engine (if enabled), the ops monitor lock and a small response cache."""
    engine = None  # finagent.data.live.LiveEngine when FINAGENT_LIVE=1
    lock = asyncio.Lock()
    monitor_ready = False
    monitor_error: str | None = None
    cache: dict = {}

    @classmethod
    def alerts_state(cls) -> str:
        """An empty alert list means "nothing is wrong" only when this is `ready`. Catching up takes seconds locally and
        minutes on a warehouse."""
        return "failed" if cls.monitor_error else "ready" if cls.monitor_ready else "checking"

    @classmethod
    def version(cls) -> int:
        return cls.engine.state.ticks if cls.engine else 0


async def cached(key: tuple, fn, ttl: float = 30.0):
    k = key + (Runtime.version(),)
    hit = Runtime.cache.get(k)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    val = await fn()
    if len(Runtime.cache) > 256:
        Runtime.cache.clear()
    Runtime.cache[k] = (time.time(), val)
    return val


def _label(d: dict) -> dict:
    return {"simulated": True, "data_label": "SYNTHETIC DATA: illustrative only, not real client or network data", **d}


# --------------------------------------------------------------------------- startup wiring
async def start_runtime() -> None:
    """Batch mode: replay the ops monitor over the last 14 days so the alert centre has history.
    Live mode (FINAGENT_LIVE=1): private DB copy + simulator; each landed batch triggers the monitor."""
    try:
        if os.environ.get("FINAGENT_LIVE") == "1" and SETTINGS.data_backend == "local":
            from pathlib import Path

            from finagent.data.live import LiveEngine, prepare_live_db
            from finagent.data.store import LocalDuckDBStore, set_store

            path = prepare_live_db(SETTINGS.local_db_path, Path(SETTINGS.local_db_path).parent / "live")
            set_store(LocalDuckDBStore(str(path), writable=True))
            eng = LiveEngine(__import__("finagent.data.store", fromlist=["get_store"]).get_store())
            Monitor(OPS).reset()
            await _catch_up()
            await eng.warm_up()
            await _catch_up()

            async def on_batch(summary: dict) -> list[dict]:
                async with Runtime.lock:
                    m = Monitor(OPS)
                    before = {a["dedup_key"] for a in m.alerts()}
                    await m.run_until(None, escalate=True)
                    return [{"id": a["dedup_key"], "rule": a["rule"], "entity": a["entity"]}
                            for a in m.alerts() if a["dedup_key"] not in before]

            eng.on_batch = on_batch
            Runtime.engine = eng
            if os.environ.get("FINAGENT_LIVE_AUTOSTART", "1") == "1":
                eng.start()
        else:
            await _catch_up()
        Runtime.monitor_ready = True
    except Exception as e:  # noqa: BLE001 - surface in /system, never crash the app
        Runtime.monitor_error = public(e, "alert monitor start")
        Runtime.monitor_ready = True


async def _catch_up() -> None:
    async with Runtime.lock:
        m = Monitor(OPS)
        await m.init(lookback_days=14)
        await m.run_until(None)


async def stop_runtime() -> None:
    if Runtime.engine:
        Runtime.engine.pause()


# --------------------------------------------------------------------------- system
@router.get("/system")
async def system(who: User) -> dict:
    m = Monitor(OPS)
    eng = Runtime.engine
    return _label({"mode": "live-simulated" if eng else "batch", "llm": SETTINGS.resolved_llm,
                   "data_backend": SETTINGS.data_backend, "demo": SETTINGS.auth == "demo", "operator": is_operator(who), "as_of": (await analytics.now()).isoformat(),
                   "monitor": {"id": OPS, "ready": Runtime.monitor_ready, "error": Runtime.monitor_error, **m.state()},
                   "live": eng.snapshot() if eng else None})


# --------------------------------------------------------------------------- dashboards
@router.get("/overview")
async def overview(period: Period = "24h") -> dict:
    return _label(await cached(("overview", period), lambda: analytics.overview(period)))


@router.get("/trend")
async def trend(metric: Literal["approval_rate", "decline_rate", "txns", "approved_minor", "fraud_rate_bps", "net_revenue_minor",
                              "net_margin_rate", "take_rate_bps"] = "approval_rate",
                days: int = Query(default=30, ge=1, le=90), grain: Literal["hour", "day"] = "day") -> dict:
    return _label(await cached(("trend", metric, days, grain), lambda: analytics.trend(metric, days, grain)))


@router.get("/networks")
async def networks(period: Period = "7d") -> dict:
    return _label(await cached(("networks", period), lambda: analytics.networks(period)))


@router.get("/merchants")
async def merchants(period: Period = "7d") -> dict:
    return _label(await cached(("merchants", period), lambda: analytics.merchants(period)))


@router.get("/merchants/{merchant_id}")
async def merchant(merchant_id: str, period: Period = "7d") -> dict:
    if not (len(merchant_id) == 5 and merchant_id[0] == "M" and merchant_id[1:].isdigit()):
        raise HTTPException(422, "merchant_id must look like M0123")
    try:
        r = await cached(("merchant", merchant_id, period), lambda: analytics.merchant_profile(merchant_id, period))
    except KeyError:
        raise HTTPException(404, "unknown merchant") from None
    return _label(r)


@router.get("/fraud")
async def fraud(period: Period = "7d") -> dict:
    return _label(await cached(("fraud", period), lambda: analytics.fraud(period)))


@router.get("/settlement")
async def settlement(period: Period = "7d") -> dict:
    return _label(await cached(("settlement", period), lambda: analytics.settlement_view(period)))


@router.get("/live")
async def live(hours: int = 24) -> dict:
    hours = max(1, min(hours, 72))
    return _label(await cached(("live", hours), lambda: analytics.live(hours), ttl=5))


@router.get("/market-context")
async def market_context() -> dict:
    return analytics.MARKET_CONTEXT


# --------------------------------------------------------------------------- alerts
@router.get("/alerts")
async def alerts(include_resolved: bool = False) -> dict:
    return _label({**await list_alerts(Monitor(OPS), include_resolved), "alerts_state": Runtime.alerts_state()})


async def _alert(alert_id: str) -> dict:
    for a in (await list_alerts(Monitor(OPS), True))["alerts"]:
        if a["id"] == alert_id:
            return a
    raise HTTPException(404, "unknown alert")


@router.get("/alerts/{alert_id}")
async def alert(alert_id: str) -> dict:
    return _label(await _alert(alert_id))


class StatusChange(BaseModel):
    status: Literal["investigating", "mitigated", "resolved"]
    note: str = Field(default="", max_length=500)


@router.post("/alerts/{alert_id}/status", dependencies=[Depends(not_in_demo)])
async def alert_status(alert_id: str, body: StatusChange, who: User) -> dict:
    try:
        return Monitor(OPS).set_status(alert_id, body.status, who, body.note)
    except KeyError:
        raise HTTPException(404, "unknown alert") from None
    except ValueError as e:
        raise HTTPException(409, str(e)) from None


@router.get("/alerts/{alert_id}/investigation")
async def alert_investigation(alert_id: str, mode: Literal["recursive", "multi"] = "recursive") -> dict:
    """The prompt and pattern for launching an investigation from an alert. The UI streams it via POST /api/ask
    with `alert_id`, which links the run so its findings become the alert's root-cause evidence."""
    return {**investigation_request(await _alert(alert_id), mode), "alert_id": alert_id}


# --------------------------------------------------------------------------- briefing
@router.get("/briefing")
async def briefing() -> dict:
    state = Runtime.alerts_state()
    return await cached(("briefing", state), lambda: daily_briefing(Monitor(OPS), state), ttl=15)


# --------------------------------------------------------------------------- monitoring
@router.get("/monitor")
async def monitor() -> dict:
    from finagent.agents.monitor import DAILY_RULES, RULES
    m = Monitor(OPS)
    return {"id": OPS, "state": m.state(), "ready": Runtime.monitor_ready, "error": Runtime.monitor_error,
            "hourly_rules": [{"id": r.id, "group": r.group, "metric": r.metric, "direction": r.direction, "min_n": r.min_n,
                              "threshold": r.abs_threshold, "ratio": r.ratio, "min_z": r.min_z, "description": r.description}
                             for r in RULES],
            "daily_rules": [{"id": k, "description": v} for k, v in DAILY_RULES.items()],
            "alerts": [{k: a[k] for k in ("dedup_key", "rule", "entity", "first_window", "last_window", "occurrences", "status",
                                          "investigation_run_id")} for a in m.alerts()]}


@router.post("/monitor/pause", dependencies=[Depends(operator)])
async def monitor_pause() -> dict:
    return Monitor(OPS).pause()


@router.post("/monitor/resume", dependencies=[Depends(operator)])
async def monitor_resume() -> dict:
    return Monitor(OPS).resume()


# --------------------------------------------------------------------------- governance
@router.get("/governance")
async def governance(who: User) -> dict:
    from finagent.security.gateway import AGENT_POLICY

    ok, n = await asyncio.to_thread(get_audit().status)
    pol = {k: {"tools": list(v.get("tools", [])), "max_calls": v.get("max_calls")} for k, v in AGENT_POLICY.items()}
    from pathlib import Path
    evals = {}
    for name in ("benchmark", "last_eval", "monitor_eval", "routing_eval"):
        f = Path(SETTINGS.local_db_path).parent / f"{name}.json"
        if f.exists():
            evals[name] = {"measured_at": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(f.stat().st_mtime)),
                           "result": json.loads(f.read_text())}
    return {"audit_chain_valid": ok, "audit_records": n, "agent_policy": pol, "evaluations": evals,
            "controls": ["Typed read-only tools only; no free-form SQL tool",
                         "Authorization enforced by the gateway (scoped HMAC tokens), not by the model",
                         "Retrieved text (merchant names, incident notes) treated as untrusted and sanitised",
                         "No money movement, merchant blocking or limit changes; humans own every action",
                         "Synthetic data only; tokens instead of card numbers; integer minor units"],
            "recent_audit": await asyncio.to_thread(visible_audit, who, 25)}


# --------------------------------------------------------------------------- live simulator
def _engine():
    if not Runtime.engine:
        raise HTTPException(409, "live simulator is off: start the app with FINAGENT_LIVE=1 (make live)")
    return Runtime.engine


class LiveStart(BaseModel):
    step_minutes: int | None = Field(default=None, ge=5, le=240)
    interval_s: float | None = Field(default=None, ge=0.5, le=60)


class ScenarioIn(BaseModel):
    type: Literal["processor_outage", "network_outage", "fraud_spike", "merchant_incident", "settlement_discrepancy"]
    target: str | None = Field(default=None, pattern=r"^(PRC\d{2}|M\d{4}|visa|mastercard|amex|discover)$")
    hours: float = Field(default=3.0, ge=0.5, le=24)


class ChatIn(BaseModel):
    question: Question
    conversation_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")


class Chat:
    client: GenieChat | None = None
    owner: dict[str, str] = {}  # conversation id -> user, so one user cannot read or continue another's conversation

    @classmethod
    def get(cls) -> GenieChat:
        if cls.client is None:
            cls.client = GenieChat.from_settings()
        return cls.client


async def _genie(fn, *args):
    try:
        client = await asyncio.to_thread(Chat.get)
        return await asyncio.to_thread(fn, client, *args)
    except GenieUnavailable as e:
        raise HTTPException(503, str(e)) from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # noqa: BLE001 - the SDK's message can carry workspace details, so only its type is returned
        raise HTTPException(502, f"Genie did not answer ({type(e).__name__}). The SQL warehouse may be stopped.") from e


@router.get("/data-chat")
async def data_chat_info() -> dict:
    return {"configured": bool(os.environ.get("FINAGENT_GENIE_SPACE_ID", "").strip()), "label": LANE_LABEL,
            "examples": [q for q, _ in genie_examples]}


@router.post("/data-chat")
async def data_chat_send(body: ChatIn, who: User) -> dict:
    if body.conversation_id and Chat.owner.get(body.conversation_id) != who:
        raise HTTPException(404, "conversation not found")
    out = await _genie(GenieChat.send, body.question, body.conversation_id)
    if len(Chat.owner) > 5000:
        Chat.owner.clear()
    Chat.owner[out["conversation_id"]] = who
    get_audit().write("genie_question", user=who, question=body.question, **out)
    return out


@router.get("/data-chat/{conversation_id}/{message_id}")
async def data_chat_poll(conversation_id: str, message_id: str, who: User) -> dict:
    if Chat.owner.get(conversation_id) != who:
        raise HTTPException(404, "conversation not found")
    out = await _genie(GenieChat.poll, conversation_id, message_id)
    if out["done"]:
        get_audit().write("genie_answer", user=who, conversation_id=conversation_id, message_id=message_id,
                          status=out["status"], sql=[p["sql"] for p in out.get("parts", []) if p["kind"] == "query"])
    return out


@router.get("/live/state")
async def live_state() -> dict:
    return Runtime.engine.snapshot() if Runtime.engine else {"simulated": True, "enabled": False}


@router.post("/live/start", dependencies=[Depends(operator)])
async def live_start(body: LiveStart) -> dict:
    eng = _engine()
    eng.start(body.step_minutes, body.interval_s)
    return eng.snapshot()


@router.post("/live/pause", dependencies=[Depends(operator)])
async def live_pause() -> dict:
    eng = _engine()
    eng.pause()
    return eng.snapshot()


@router.post("/live/tick", dependencies=[Depends(operator)])
async def live_tick() -> dict:
    eng = _engine()
    if eng.state.running:
        raise HTTPException(409, "pause the simulator before stepping manually")
    return await eng.tick()


@router.post("/live/scenario", dependencies=[Depends(operator)])
async def live_scenario(body: ScenarioIn, who: User) -> dict:
    eng = _engine()
    try:
        sc = eng.add_scenario(body.type, body.target, body.hours)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    get_audit().write("live_scenario", user=who, scenario=sc.type, target=sc.target, hours=body.hours)
    return eng.snapshot()


@router.get("/live/stream")
async def live_stream() -> StreamingResponse:
    eng = _engine()
    q: asyncio.Queue = asyncio.Queue()
    eng.subscribers.add(q)

    async def gen():
        try:
            yield f"data: {json.dumps({'kind': 'hello', **eng.snapshot()}, default=str)}\n\n"
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15)
                    yield f"data: {json.dumps(ev, default=str)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            eng.subscribers.discard(q)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
