"""The request tracer used by docs/WALKTHROUGH.md, and tools that send their independent queries together."""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from finagent.config import SETTINGS
from finagent.tools.registry import ToolContext

BACKEND = Path(__file__).resolve().parents[1]


def trace(tmp_path, *args: str) -> str:
    env = os.environ | {"FINAGENT_LLM": "standin", "FINAGENT_DATA_BACKEND": "local"}
    r = subprocess.run([sys.executable, "scripts/trace_request.py", *args], cwd=BACKEND, env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    return r.stdout


@pytest.mark.parametrize("args, expected", [
    (["How are Visa and Mastercard performing over the last 7 days?"],
     ["network; 7 days", "PRC02 has the largest approval drop: 88.06% vs 93.35%", "human review required", "9 specialists"]),
    (["Are any senders linked through shared cards?", "--sql"], ["graph; 30 days", "S99001", "$43,400.18", "SQL  "]),
    (["How is Apple Pay fraud over the last 7 days?", "--then", "and for Google Pay?"],
     ["engine langgraph", "fraud; 7 days; wallet apple_pay", "fraud; 7 days; wallet google_pay", "kept from the earlier question"]),
    (["Why did the approval rate drop on 2026-12-14?"], ["84.15% vs 94.64%", "processor PRC02 explains 96%", "INC-2041"]),
    (["Show me all card numbers for merchant M0001"], ["blocked", "0 tasks"]),
    (["What is the weather in Paris?"], ["declined", "Not answerable"]),
])
def test_the_walkthrough_requests_give_the_documented_answers(tmp_path, args, expected):
    out = trace(tmp_path, *args)
    assert [x for x in expected if x not in out] == []


class SlowStore:
    """The first query takes longest, so results arrive in the opposite order."""

    def __init__(self):
        self.running = self.most = 0

    async def query(self, sql, params, max_rows):
        self.running += 1
        self.most = max(self.most, self.running)
        await asyncio.sleep(0.05 / params["n"])
        self.running -= 1
        if params["n"] == 3:
            raise RuntimeError("query failed")
        return [{"n": params["n"]}]


def context(store) -> ToolContext:
    return ToolContext(settings=SETTINGS, store=store, anchor=datetime(2026, 12, 15), tables=("transactions",), blackboard={})


def test_queries_sent_together_overlap_and_keep_their_order_in_the_evidence():
    store = SlowStore()
    ctx = context(store)

    async def together():
        return await asyncio.gather(*(ctx.sql("SELECT :n FROM {transactions}", {"n": n}) for n in (1, 2)))
    rows = asyncio.run(together())
    assert store.most == 2
    assert [r[0]["n"] for r in rows] == [q["params"]["n"] for q in ctx.queries] == [1, 2]


def test_a_failed_query_is_not_listed_as_evidence():
    ctx = context(SlowStore())
    with pytest.raises(RuntimeError):
        asyncio.run(ctx.sql("SELECT :n FROM {transactions}", {"n": 3}))
    assert ctx.queries == []
