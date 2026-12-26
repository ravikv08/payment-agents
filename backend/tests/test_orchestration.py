"""Phase 2 acceptance: orchestration, durable tasks, concurrency, failure handling, restart recovery, cancellation."""
from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path

import pytest

os.environ.setdefault("FINAGENT_LLM", "standin")
os.environ.setdefault("FINAGENT_TRACING", "0")

from finagent.agents.base import AgentResult  # noqa: E402
from finagent.agents.orchestrator import run_question, standin_plan  # noqa: E402
from finagent.agents.specialists import SPECIALISTS  # noqa: E402
from finagent.config import SETTINGS  # noqa: E402
from finagent.events import Emitter  # noqa: E402
from finagent.runtime import checkpoints as cpmod  # noqa: E402
from finagent.runtime.tasks import RetryPolicy, TaskStore, supervise  # noqa: E402

GT = json.loads((Path(SETTINGS.local_db_path).parent / "ground_truth.json").read_text())
FULL = "Give me a full end-to-end health report for the last 30 days"


def run(c):
    return asyncio.run(c)


class SimulatedCrash(BaseException):
    """Stands in for a process kill: not an Exception, so nothing in the app swallows it."""


def counting(monkeypatch, names):
    calls = {n: 0 for n in names}
    for n in names:
        orig = SPECIALISTS[n].run

        def make(n=n, orig=orig):
            async def wrapped(task, rt):
                calls[n] += 1
                return await orig(task, rt)
            return wrapped
        monkeypatch.setattr(SPECIALISTS[n], "run", make())
    return calls


# ------------------------------------------------------------------ planning + dependency graph
def test_planner_routes_new_specialists():
    assert standin_plan("Are there settlement reconciliation breaks?")["agents"] == ["settlement"]
    assert standin_plan("Any AML structuring or sanctions screening hits?")["agents"] == ["compliance"]
    full = standin_plan(FULL)["agents"]
    assert full == ["transactions", "fraud", "chargeback", "settlement", "compliance", "network", "revenue", "graph", "data_analysis"]


def test_full_report_runs_all_specialists_with_dependency_gate():
    em = Emitter("full1")
    out = run(run_question(FULL, em))
    assert out["status"] == "completed" and out["rubric"]["summary"]["grounded_numbers"] == 1.0
    a = out["answer"]
    for fact in (GT["short_pay_merchant"], GT["structuring_sender"], GT["chargeback_spike_merchant"], "account_takeover"):
        assert fact in a
    assert {t["agent"]: t["status"] for t in out["tasks"]} == {n: "succeeded" for n in out["plan"]["agents"]}
    order = [(e["node"], e["status"]) for e in em.log if e["kind"] == "node"]
    da = order.index(("data_analysis", "running"))
    assert order.index(("fraud", "done")) < da and order.index(("chargeback", "done")) < da
    assert all(t["idempotency_key"] and t["started_at"] and t["finished_at"] for t in out["tasks"])


# ------------------------------------------------------------------ failure handling
def test_partial_failure_is_reported_not_hidden(monkeypatch):
    async def broken(task, rt):
        raise ValueError("settlement warehouse view missing")
    monkeypatch.setattr(SPECIALISTS["settlement"], "run", broken)
    out = run(run_question(FULL))
    assert out["status"] == "partial"
    t = {x["agent"]: x for x in out["tasks"]}
    assert t["settlement"]["status"] == "failed" and t["settlement"]["attempts"] == 1  # non-transient: no retry
    assert "Partial result: settlement" in out["answer"]
    assert GT["structuring_sender"] in out["answer"]  # other specialists still delivered
    assert out["rubric"]["summary"]["grounded_numbers"] == 1.0


def test_transient_error_is_retried(monkeypatch):
    orig, n = SPECIALISTS["compliance"].run, {"calls": 0}

    async def flaky(task, rt):
        n["calls"] += 1
        if n["calls"] == 1:
            raise ConnectionError("warehouse connection reset")
        return await orig(task, rt)
    monkeypatch.setattr(SPECIALISTS["compliance"], "run", flaky)
    out = run(run_question("Any AML structuring or sanctions screening hits?",
                           policy=RetryPolicy(timeout_s=30, max_attempts=2, backoff_s=0.01)))
    t = out["tasks"][0]
    assert out["status"] == "completed" and t["status"] == "succeeded" and t["attempts"] == 2
    assert "attempt 1: ConnectionError" in (t["error"] or "")


def test_timeout_is_enforced(monkeypatch):
    async def hung(task, rt):
        await asyncio.sleep(30)
    monkeypatch.setattr(SPECIALISTS["compliance"], "run", hung)
    t0 = time.perf_counter()
    out = run(run_question(FULL, policy=RetryPolicy(timeout_s=0.2, max_attempts=2, backoff_s=0.01)))
    assert time.perf_counter() - t0 < 10
    t = {x["agent"]: x for x in out["tasks"]}
    assert t["compliance"]["status"] == "timed_out" and t["compliance"]["attempts"] == 2
    assert out["status"] == "partial"


# ------------------------------------------------------------------ idempotency + duplicate callbacks
def test_duplicate_callback_is_ignored():
    ts = TaskStore(cpmod.get_checkpoints())
    rec = ts.submit("r-dup", "fraud", {"days": 7})
    assert ts.complete(rec["task_id"], "succeeded", result={"v": 1}) is True
    assert ts.complete(rec["task_id"], "failed", error="late duplicate") is False
    got = ts.get(rec["task_id"])
    assert got["status"] == "succeeded" and json.loads(got["result_json"]) == {"v": 1} and got["duplicate_callbacks"] == 1


def test_same_work_is_not_run_twice():
    ts = TaskStore(cpmod.get_checkpoints())
    calls = {"n": 0}

    async def work():
        calls["n"] += 1
        return {"ok": True}
    a = ts.submit("r-idem", "fraud", {"days": 7})
    run(supervise(ts, a, work))
    b = ts.submit("r-idem", "fraud", {"days": 7})  # e.g. a retried HTTP request or a replayed message
    assert b["task_id"] == a["task_id"] and b["status"] == "succeeded"
    run(supervise(ts, b, work))
    assert calls["n"] == 1


# ------------------------------------------------------------------ restart recovery + cancellation
def test_restart_resumes_from_checkpoint_without_rerunning_finished_agents(monkeypatch):
    calls = counting(monkeypatch, ["transactions", "fraud", "chargeback", "settlement", "compliance", "network", "revenue", "graph"])
    orig_da = SPECIALISTS["data_analysis"].run
    state = {"crash": True, "da_calls": 0}

    async def crashing(task, rt):
        state["da_calls"] += 1
        if state["crash"]:
            while len(cpmod.get_checkpoints().latest("crash1")["completed"]) < len(calls):  # crash once all the others are saved
                await asyncio.sleep(0.01)
            raise SimulatedCrash()
        return await orig_da(task, rt)
    monkeypatch.setattr(SPECIALISTS["data_analysis"], "run", crashing)

    with pytest.raises(SimulatedCrash):
        run(run_question(FULL, run_id="crash1"))
    cp = cpmod.get_checkpoints()
    assert cp.run_info("crash1")["status"] == "running"  # never finished
    assert sorted(cp.latest("crash1")["completed"]) == sorted(calls)
    before = dict(calls)

    state["crash"] = False  # "restart the process"
    out = run(run_question(FULL, run_id="crash1", resume=True))
    assert out["resumed"] and out["status"] == "completed"
    assert calls == before, "finished specialists must not run again after a restart"
    assert state["da_calls"] == 2
    clean = run(run_question(FULL, run_id="clean1"))
    assert out["answer"] == clean["answer"]


def test_cancellation_stops_in_flight_agents(monkeypatch):
    async def slow(task, rt):
        await asyncio.sleep(30)
        return AgentResult("fraud", "done")
    monkeypatch.setattr(SPECIALISTS["fraud"], "run", slow)

    async def go():
        t = asyncio.create_task(run_question(FULL, run_id="cancel1"))
        await asyncio.sleep(0.5)
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
    t0 = time.perf_counter()
    run(go())
    assert time.perf_counter() - t0 < 5
    cp = cpmod.get_checkpoints()
    assert cp.run_info("cancel1")["status"] == "cancelled"
    recs = {r["agent"]: r["status"] for r in TaskStore(cp).for_run("cancel1")}
    assert recs["fraud"] == "cancelled"


# ------------------------------------------------------------------ concurrency
def test_parallel_beats_sequential_under_warehouse_latency(monkeypatch):
    """60 ms simulated warehouse round-trip per tool call, 0.5 s background scan. Same answer either way."""
    old = SETTINGS.slow_scan_seconds
    object.__setattr__(SETTINGS, "sim_tool_latency_ms", 60)
    object.__setattr__(SETTINGS, "slow_scan_seconds", 0.5)
    try:
        par = run(run_question(FULL, run_id="par1", parallel=True))
        seq = run(run_question(FULL, run_id="seq1", parallel=False))
    finally:
        object.__setattr__(SETTINGS, "sim_tool_latency_ms", 0)
        object.__setattr__(SETTINGS, "slow_scan_seconds", old)
    assert par["answer"] == seq["answer"]
    assert par["latency_ms"] < 0.7 * seq["latency_ms"], (par["latency_ms"], seq["latency_ms"])
