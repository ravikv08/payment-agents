"""What every request passes through: who the user is, what they may see, capacity limits, headers, logs and metrics."""
from __future__ import annotations

import contextlib
import hashlib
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
    if SETTINGS.auth == "demo":  # set by RequestLog; identity headers are ignored, because anyone can send them
        return req.scope["finagent.visitor"]
    who = req.headers.get("x-forwarded-email") or req.headers.get("x-forwarded-user")
    if not who:
        raise HTTPException(401, "sign in required")
    return who


def is_operator(who: str) -> bool:
    """Operators see every run and the whole audit log, and control the monitor and simulator. Local mode has one user, who is one."""
    if SETTINGS.auth == "demo":
        return False
    return SETTINGS.auth == "local" or who.lower() in {x.strip().lower() for x in SETTINGS.operators.split(",") if x.strip()}


def operator(who: Annotated[str, Depends(user)]) -> str:
    if not is_operator(who):
        raise HTTPException(403, "operators only")
    return who


User = Annotated[str, Depends(user)]
OperatorUser = Annotated[str, Depends(operator)]
# A card number, SSN or email typed into a question is masked here, before it can reach a log, a table, a trace or a model
Question = Annotated[str, Field(min_length=1, max_length=2000), AfterValidator(lambda q: redact(q)[0])]


def not_in_demo() -> None:
    """Changes that every visitor would see, such as an alert's status and note."""
    if SETTINGS.auth == "demo":
        raise HTTPException(403, "The public demo is shared, so this change is switched off. It works when you run FinAgent yourself.")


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


class Throttle:
    """Public demo: requests per address and minute. A visitor can drop the cookie, so the address is what counts."""

    def __init__(self) -> None:
        self.minute, self.seen = 0, Tally()

    def full(self, address: str, kind: str, limit: int) -> bool:
        now = int(time.time() // 60)
        if now != self.minute:
            self.minute, self.seen = now, Tally()
        self.seen[address, kind] += 1
        return self.seen[address, kind] > limit


THROTTLE = Throttle()
VISITOR = re.compile(r"(?:^|;\s*)finagent_visitor=([0-9a-f]{32})(?:;|$)")


def demo_visitor(scope: dict, headers: dict[bytes, bytes]) -> bytes | None:
    """Name this browser and return the cookie to set when it is new. Only a hash of the cookie reaches run records and logs."""
    known = VISITOR.search(headers.get(b"cookie", b"").decode("latin-1"))
    token = known[1] if known else uuid.uuid4().hex
    scope["finagent.visitor"] = "visitor-" + hashlib.sha256(token.encode()).hexdigest()[:12]
    secure = "; Secure" if headers.get(b"x-forwarded-proto", b"").startswith(b"https") else ""
    return None if known else f"finagent_visitor={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age=86400{secure}".encode()


def demo_refusal(scope: dict, headers: dict[bytes, bytes]) -> str | None:
    if not scope["path"].startswith("/api/"):
        return None
    # The host puts the caller's address first in X-Forwarded-For and replaces whatever the caller sent
    address = headers.get(b"x-forwarded-for", b"").decode("latin-1").split(",")[0].strip() or (scope.get("client") or ("",))[0]
    if scope["method"] == "POST" and THROTTLE.full(address, "run", SETTINGS.demo_runs_per_minute):
        REJECTED.labels("demo").inc()
        return "This public demo allows a few questions per minute. Try again in a minute."
    if THROTTLE.full(address, "any", SETTINGS.demo_requests_per_minute):
        return "Too many requests. Try again in a minute."
    return None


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
        demo = SETTINGS.auth == "demo"
        cookie = demo_visitor(scope, headers) if demo else None

        async def out(msg):
            nonlocal status
            if msg["type"] == "http.response.start":
                status = msg["status"]
                msg["headers"] = [*msg.get("headers", []), *HEADERS, (b"x-request-id", rid.encode())]
                if cookie:
                    msg["headers"].append((b"set-cookie", cookie))
            await send(msg)
        try:
            if scope["method"] not in ("GET", "HEAD", "OPTIONS") and headers.get(b"sec-fetch-site") == b"cross-site":
                await JSONResponse({"detail": "cross-site request refused"}, 403)(scope, receive, out)  # another website's form
            elif demo and (refusal := demo_refusal(scope, headers)):
                await JSONResponse({"detail": refusal}, 429, headers={"Retry-After": "60"})(scope, receive, out)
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
