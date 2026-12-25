"""What every request passes through: who the user is, what they may see, capacity limits, headers, logs and metrics."""
from __future__ import annotations

import contextlib
import json
import logging
import re
import time
import uuid
from collections import Counter as Tally
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from prometheus_client import Counter, Gauge, Histogram
from pydantic import AfterValidator, Field

from finagent.config import SETTINGS
from finagent.errors import without_detail
from finagent.runtime.checkpoints import get_checkpoints
from finagent.security.audit import get_audit
from finagent.security.guardrails import redact

log = logging.getLogger("finagent.access")
REQUESTS = Counter("finagent_http_requests_total", "HTTP requests", ["method", "route", "status"])
LATENCY = Histogram("finagent_http_seconds", "Time to the last byte", ["route"], buckets=(.01, .05, .1, .25, .5, 1, 2.5, 5, 10, 30, 60, 300))
RUNS = Counter("finagent_agent_runs_total", "Agent runs by outcome", ["pattern", "outcome"])
RUN_SECONDS = Histogram("finagent_agent_run_seconds", "Agent run time", ["pattern"], buckets=(.05, .1, .25, .5, 1, 2.5, 5, 10, 30, 60, 120, 300))
ACTIVE = Gauge("finagent_agent_runs_active", "Agent runs in progress")
REJECTED = Counter("finagent_agent_runs_rejected_total", "Runs refused because a limit was reached", ["limit"])
AUDIT_LOST = Gauge("finagent_audit_records_lost", "Audit records that never reached the durable table")


# ------------------------------------------------------------------ identity and access
def user(req: Request) -> str:
    if SETTINGS.auth == "local":
        return "local-user"
    who = req.headers.get("x-forwarded-email") or req.headers.get("x-forwarded-user")
    if not who:
        raise HTTPException(401, "sign in required")
    return who


def is_operator(who: str) -> bool:
    """Operators see every run and the whole audit log, and control the monitor and simulator. Local mode has one user, who is one."""
    return SETTINGS.auth == "local" or who.lower() in {x.strip().lower() for x in SETTINGS.operators.split(",") if x.strip()}


def operator(who: Annotated[str, Depends(user)]) -> str:
    if not is_operator(who):
        raise HTTPException(403, "operators only")
    return who


User = Annotated[str, Depends(user)]
OperatorUser = Annotated[str, Depends(operator)]
# A card number, SSN or email typed into a question is masked here, before it can reach a log, a table, a trace or a model
Question = Annotated[str, Field(min_length=1, max_length=2000), AfterValidator(lambda q: redact(q)[0])]


def visible_audit(who: str, n: int) -> list[dict]:
    """Operators read everything. Anyone else reads their own records, without internal error text."""
    a = get_audit()
    if is_operator(who):
        return a.tail(n)
    return [r | {"reason": without_detail(r["reason"])} if r.get("reason") else r for r in a.tail(5000) if r.get("user") == who][-n:]


def run_access(run_id: str, who: str, change: bool = False) -> None:
    """404, not 403: another user's run id must not be confirmed. A run with no owner (scripts, evals) is for operators."""
    if is_operator(who):
        return
    o = get_checkpoints().owner(run_id)
    if o and (o["user"] == who or o["shared"] and not change):
        return
    raise HTTPException(404, "unknown run")


# ------------------------------------------------------------------ capacity
class Capacity:
    """Refuse work early instead of letting every run slow down together."""

    def __init__(self) -> None:
        self.by_user: Tally = Tally()

    def take(self, who: str) -> None:
        per_user = SETTINGS.max_runs if SETTINGS.auth == "local" else SETTINGS.max_runs_per_user
        for limit, full in (("user", self.by_user[who] >= per_user), ("server", self.by_user.total() >= SETTINGS.max_runs)):
            if full:
                REJECTED.labels(limit).inc()
                raise HTTPException(429, "Too many questions are running. Try again in a few seconds.", headers={"Retry-After": "5"})
        self.by_user[who] += 1
        ACTIVE.inc()

    def give(self, who: str) -> None:
        self.by_user[who] -= 1
        ACTIVE.dec()
        if not self.by_user[who]:
            del self.by_user[who]


CAPACITY = Capacity()


# ------------------------------------------------------------------ headers, access log, metrics
HEADERS = [(b"x-content-type-options", b"nosniff"), (b"x-frame-options", b"DENY"), (b"referrer-policy", b"same-origin"),
           (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
           # The static export starts from inline scripts, so 'unsafe-inline' stays; no other origin can load or receive anything
           (b"content-security-policy", b"default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                                        b"img-src 'self' data:; font-src 'self' data:; object-src 'none'; base-uri 'self'; form-action 'self'; "
                                        b"frame-ancestors 'none'")]
_ID = re.compile(r"[\w-]{8,64}")


class RequestLog:
    """Plain ASGI, so event streams pass through unbuffered. The log has no question text and no user name."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = dict(scope["headers"])
        given = headers.get(b"x-request-id", b"").decode("latin-1")
        rid = given if _ID.fullmatch(given) else uuid.uuid4().hex[:16]
        t0, status = time.perf_counter(), 500

        async def out(msg):
            nonlocal status
            if msg["type"] == "http.response.start":
                status = msg["status"]
                msg["headers"] = [*msg.get("headers", []), *HEADERS, (b"x-request-id", rid.encode())]
            await send(msg)
        try:
            if scope["method"] not in ("GET", "HEAD", "OPTIONS") and headers.get(b"sec-fetch-site") == b"cross-site":
                await JSONResponse({"detail": "cross-site request refused"}, 403)(scope, receive, out)  # another website's form
            else:
                await self.app(scope, receive, out)
        finally:
            route = getattr(scope.get("route"), "path", None) or "static"  # the template: ids must not become metric labels
            s = time.perf_counter() - t0
            REQUESTS.labels(scope["method"], route, status).inc()
            LATENCY.labels(route).observe(s)
            if route.startswith("/api"):
                log.info(json.dumps({"request_id": rid, "method": scope["method"], "route": route, "status": status, "ms": round(1000 * s)}))


@contextlib.contextmanager
def measured(pattern: str):
    """Count a run's outcome and duration. Set `box["outcome"]` before leaving."""
    t0, box = time.perf_counter(), {"outcome": "failed"}
    try:
        yield box
    finally:
        RUNS.labels(pattern, box["outcome"]).inc()
        RUN_SECONDS.labels(pattern).observe(time.perf_counter() - t0)
