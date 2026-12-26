"""Model layer. Claude via the Anthropic API (key held in a Databricks secret scope in production), or a
deterministic stand-in so the whole system runs, demos and tests with no model access.

Worker loop implements async tools: a slow tool is answered at once with a `running` result, Claude keeps
working (calls other tools, writes interim findings), and the real result is sent later as a late
tool_result. The `wait` tool lets Claude idle cheaply when it has nothing else to do.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from finagent.config import SETTINGS, anthropic_key
from finagent.tools.presentation import describe_error, render

FALLBACK_BETA = "server-side-fallback-2026-07-01"
MAX_TURNS = 10
MAX_WAIT_SECONDS = 120


@dataclass
class LoopResult:
    text: str
    tool_calls: list[dict] = field(default_factory=list)
    stop_reason: str = "end_turn"
    usage: dict = field(default_factory=dict)


ToolRunner = Callable[[str, dict], Awaitable[dict]]
OnEvent = Callable[[str, dict], Awaitable[None]]


# USD per million tokens (input, output), first-party list prices as of 2026-12-10; check before relying on them. No request here uses prompt caching.
PRICES = {"claude-opus-5-6": (4.0, 20.0), "claude-opus-5-5": (4.0, 20.0), "claude-sonnet-5-6": (2.0, 10.0),
          "claude-sonnet-5-5": (2.0, 10.0), "claude-opus-5": (5.0, 25.0), "claude-opus-4-8": (5.0, 25.0), "claude-sonnet-5": (2.0, 10.0)}


class SpendCapReached(RuntimeError):
    pass


@dataclass
class Ledger:
    """Tokens, cost and failures of every model call made inside `with ledger:`, planner, workers, report and judge alike.

    `failures` matters for measurement: the orchestrator answers with the stand-in when a model call fails, so a run with
    failures is not a Claude result. A child ledger also books into its parent, and the parent's cap applies. The cap is
    checked before each call, so calls already in flight can take the total slightly over it."""
    cap_usd: float | None = None
    parent: "Ledger | None" = None
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    usd: float = 0.0
    models: set[str] = field(default_factory=set)
    failures: list[str] = field(default_factory=list)

    def __enter__(self) -> "Ledger":
        self._token = _LEDGER.set(self)
        return self

    def __exit__(self, *exc) -> None:
        _LEDGER.reset(self._token)

    def check(self, model: str) -> None:
        if self.cap_usd is not None and model not in PRICES:
            raise SpendCapReached(f"no price for {model}, so the spend cap cannot be enforced")
        if self.cap_usd is not None and self.usd >= self.cap_usd:
            raise SpendCapReached(f"spend cap of ${self.cap_usd:.2f} reached")
        if self.parent:
            self.parent.check(model)

    def book(self, model: str, tokens_in: int, tokens_out: int) -> None:
        # an unlisted model can only be a server-side fallback here; book it at the highest listed price, never at zero
        p_in, p_out = PRICES.get(model, max(PRICES.values()))
        self.input_tokens += tokens_in
        self.output_tokens += tokens_out
        self.usd += (tokens_in * p_in + tokens_out * p_out) / 1e6
        self.models.add(model)
        if self.parent:
            self.parent.book(model, tokens_in, tokens_out)

    def fail(self, why: str) -> None:
        self.failures.append(why)
        if self.parent:
            self.parent.fail(why)


_LEDGER: ContextVar[Ledger | None] = ContextVar("finagent_llm_ledger", default=None)


def _client():
    import anthropic

    if os.environ.get("FINAGENT_ANTHROPIC_API_KEY"):  # pin the host: the session's ANTHROPIC_BASE_URL is not FinAgent's
        return anthropic.AsyncAnthropic(api_key=anthropic_key(), max_retries=10,
                                        base_url=os.environ.get("FINAGENT_ANTHROPIC_BASE_URL") or "https://api.anthropic.com")
    return anthropic.AsyncAnthropic(max_retries=10)


async def _create(client, **request):
    """Every model call goes through here, so cost and failures cannot be missed."""
    ledger = _LEDGER.get()
    if ledger is None:
        return await client.beta.messages.create(**request)
    try:
        ledger.check(request["model"])
        resp = await client.beta.messages.create(**request)
    except Exception as e:
        ledger.fail(f"{type(e).__name__}: {e}"[:300])
        raise
    ledger.calls += 1
    # usage.iterations lists every attempt, also one that a safety fallback replaced; top-level usage has only the last
    served = getattr(resp, "model", None) or request["model"]
    for it in getattr(resp.usage, "iterations", None) or [resp.usage]:
        ledger.book(getattr(it, "model", None) or served, it.input_tokens, it.output_tokens)
    if resp.stop_reason not in ("end_turn", "tool_use"):
        ledger.fail(f"stop_reason {resp.stop_reason}")
    return resp


def _dump(blocks) -> list[dict]:
    """The blocks as the API sent them. model_dump() would rename a fallback block's `from` to `from_`, which the API rejects."""
    return [b.to_dict() for b in blocks]


async def claude_tool_loop(system: str, user: str, tools: list[Any], run_tool: ToolRunner, on_event: OnEvent,
                           model: str | None = None, effort: str | None = None) -> LoopResult:
    """Manual Messages-API loop with async tools (see docs: async tools / wait_20261101)."""
    client = _client()
    model = model or SETTINGS.worker_model
    by_name = {t.name: t for t in tools}
    api_tools: list[dict] = [t.api_schema() for t in tools]
    if any(t.slow for t in tools):
        api_tools.append({"type": "wait_20261101", "name": "wait", "max_wait_seconds": MAX_WAIT_SECONDS})
    messages: list[dict] = [{"role": "user", "content": user}]
    running: dict[str, asyncio.Task] = {}
    names: dict[str, str] = {}  # tool_use_id -> tool name of each background job
    calls: list[dict] = []
    usage = {"input_tokens": 0, "output_tokens": 0}

    def add_results(results: list[dict]) -> None:
        """One result per call in a message, or the API answers 400. A job can end while the other tools of its response run,
        and an empty response leaves the last results unanswered: in both cases the final result replaces the running one."""
        last = messages.pop()["content"] if len(messages) > 1 and messages[-1]["role"] == "user" else []
        messages.append({"role": "user", "content": list({r["tool_use_id"]: r for r in [*last, *results]}.values())})

    def take_finished() -> list[dict]:
        out = []
        for tid, task in list(running.items()):
            if task.done():
                del running[tid]
                err = task.exception()
                out.append({"type": "tool_result", "tool_use_id": tid, "content": describe_error(err, names[tid]), "status": "failed"}
                           if err else {"type": "tool_result", "tool_use_id": tid, "content": render(task.result())})
        return out

    async def first_result(block) -> dict:
        name, args = block.name, dict(block.input)
        calls.append({"tool": name, "args": args})
        await on_event("tool_call", {"tool": name, "args": args})
        if name in by_name and by_name[name].slow:
            names[block.id] = name
            running[block.id] = asyncio.create_task(run_tool(name, args))
            await on_event("tool_async", {"tool": name})
            return {"type": "tool_result", "tool_use_id": block.id, "status": "running",
                    "content": f"{name} started as a background job. It is still running."}
        try:
            res = await run_tool(name, args)
            return {"type": "tool_result", "tool_use_id": block.id, "content": render(res)}
        except Exception as e:  # denied / invalid / failed calls go back to Claude, not up the stack
            return {"type": "tool_result", "tool_use_id": block.id, "status": "failed", "content": describe_error(e, name)}

    try:
        for _ in range(MAX_TURNS):
            resp = await _create(
                client, model=model, max_tokens=16000, system=system, tools=api_tools, messages=messages,
                thinking={"type": "adaptive"}, output_config={"effort": effort or SETTINGS.worker_effort},
                betas=[FALLBACK_BETA], fallbacks="default")
            usage["input_tokens"] += resp.usage.input_tokens
            usage["output_tokens"] += resp.usage.output_tokens
            if resp.stop_reason == "refusal":
                return LoopResult("The model declined this request.", calls, "refusal", usage)
            if resp.stop_reason not in ("tool_use", "end_turn"):
                return LoopResult(_text(resp.content), calls, resp.stop_reason, usage)
            if resp.content:
                messages.append({"role": "assistant", "content": _dump(resp.content)})
            uses = [b for b in resp.content if b.type == "tool_use"]
            if resp.stop_reason == "end_turn" or not uses:
                if not running:
                    return LoopResult(_text(resp.content), calls, "end_turn", usage)
                await asyncio.wait(running.values(), timeout=MAX_WAIT_SECONDS, return_when=asyncio.FIRST_COMPLETED)
                late = take_finished()
                if not late:
                    break
                add_results(late)
                continue
            others = [b for b in uses if b.name != "wait"]
            waits = [b for b in uses if b.name == "wait"]
            results = list(await asyncio.gather(*(first_result(b) for b in others)))
            held = 0
            if waits and running and not others:  # hold the wait until a background job finishes
                await on_event("waiting", {"jobs": len(running)})
                t0 = time.monotonic()
                await asyncio.wait(running.values(), timeout=MAX_WAIT_SECONDS, return_when=asyncio.FIRST_COMPLETED)
                held = int(time.monotonic() - t0)
            late = take_finished()
            msg = ("A result arrived." if late else
                   f"No news. The wait ended after {held} seconds." if running else "No call is running.")
            results += [{"type": "tool_result", "tool_use_id": w.id, "content": msg} for w in waits]
            add_results(results + late)
        return LoopResult("Stopped: turn limit reached.", calls, "max_turns", usage)
    finally:
        for t in running.values():
            t.cancel()


async def claude_json(system: str, user: str, schema: dict, model: str | None = None, effort: str = "low") -> dict:
    """Single structured-output call (planner, judge)."""
    client = _client()
    resp = await _create(
        client, model=model or SETTINGS.orchestrator_model, max_tokens=8000, system=system,
        messages=[{"role": "user", "content": user}], thinking={"type": "adaptive"},
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        betas=[FALLBACK_BETA], fallbacks="default")
    if resp.stop_reason == "refusal":
        raise RuntimeError("model refused")
    if resp.stop_reason != "end_turn":  # max_tokens, schema_enforcement_failed: the text is not the answer
        raise RuntimeError(f"no usable output: {resp.stop_reason}")
    return json.loads(_text(resp.content))


def _text(blocks) -> str:
    return "\n".join(b.text for b in blocks if getattr(b, "type", "") == "text").strip()
