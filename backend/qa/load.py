"""Load gate: many people asking at once, then more than the server accepts.

The limits are what a user should never see, with room for slower CI machines. They are not performance claims: the measured
numbers are in the report, for one server process on local DuckDB with the stand-in planner."""
from __future__ import annotations

import asyncio
import json
import sys
import time

import httpx

from qa.server import Server, events

QUESTION = "How are Visa and Mastercard performing over the last 7 days?"
MAX_RUNS = 16
P95_S, UI_P95_S = 10.0, 1.0


def p(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(q * len(xs)))], 3)


async def ask(c: httpx.AsyncClient) -> tuple[int, bool, float]:
    t0 = time.perf_counter()
    r = await c.post("/api/ask", json={"question": QUESTION, "pattern": "orchestrator"})
    return r.status_code, r.status_code == 200 and events(r.text)[-1]["kind"] == "final", time.perf_counter() - t0


async def level(c: httpx.AsyncClient, users: int, rounds: int) -> dict:
    lag: list[float] = []

    async def browse() -> None:  # someone else using the dashboard meanwhile
        while True:
            t0 = time.perf_counter()
            (await c.get("/api/v1/system")).raise_for_status()
            lag.append(time.perf_counter() - t0)
            await asyncio.sleep(0.05)
    other = asyncio.create_task(browse())
    t0 = time.perf_counter()
    res = [x for _ in range(rounds) for x in await asyncio.gather(*(ask(c) for _ in range(users)))]
    wall = time.perf_counter() - t0
    if other.done():
        other.result()  # the dashboard failed under load
    other.cancel()
    ok = [s for code, good, s in res if good]
    return {"users": users, "asked": len(res), "answered": len(ok), "refused_429": sum(code == 429 for code, _, _ in res),
            "failed": sum(not good and code != 429 for code, good, _ in res), "p50_s": p(ok, .5), "p95_s": p(ok, .95),
            "runs_per_s": round(len(ok) / wall, 1), "dashboard_p95_s": p(lag, .95)}


async def main() -> int:
    with Server(FINAGENT_MAX_RUNS=str(MAX_RUNS)) as s:
        async with httpx.AsyncClient(base_url=s.url, timeout=120, limits=httpx.Limits(max_connections=200)) as c:
            await ask(c)
            rows = [await level(c, n, r) for n, r in ((1, 10), (8, 5), (MAX_RUNS, 5), (60, 2))]
            again = await ask(c)
    print(json.dumps(rows, indent=1))
    within, over = rows[:-1], rows[-1]
    problems = [f"{r['users']} users: {why}" for r in within for why, bad in (
        ("not every question was answered", r["answered"] != r["asked"]), (f"p95 over {P95_S} s", r["p95_s"] > P95_S)) if bad]
    problems += [f"{r['users']} users: dashboard p95 over {UI_P95_S} s" for r in rows if r["dashboard_p95_s"] > UI_P95_S]
    if over["failed"] or not over["refused_429"] or not over["answered"]:
        problems.append("overload must be refused with 429 while accepted runs finish")
    if not again[1]:
        problems.append("the server did not recover after overload")
    print("\n".join(problems) or f"{MAX_RUNS} at once: p95 {rows[2]['p95_s']} s, dashboard p95 {rows[2]['dashboard_p95_s']} s; "
                                 f"60 at once: {over['answered']} answered, {over['refused_429']} refused, 0 failed")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
