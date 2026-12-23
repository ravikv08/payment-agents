"""Model layer. Claude via the Anthropic API (key held in a Databricks secret scope in production), or a
deterministic stand-in so the whole system runs, demos and tests with no model access.

Worker loop implements async tools: a slow tool is answered at once with a `running` result, Claude keeps
working (calls other tools, writes interim findings), and the real result is sent later as a late
tool_result. The `wait` tool lets Claude idle cheaply when it has nothing else to do.
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from finagent.config import SETTINGS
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


def _client():
    import anthropic

    return anthropic.AsyncAnthropic(max_retries=10)


def _dump(blocks) -> list[dict]:
    return [b.model_dump(exclude_none=True) for b in blocks]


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
            resp = await client.beta.messages.create(
                model=model, max_tokens=16000, system=system, tools=api_tools, messages=messages,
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
                messages.append({"role": "user", "content": late})
                continue
            others = [b for b in uses if b.name != "wait"]
            waits = [b for b in uses if b.name == "wait"]
            results = list(await asyncio.gather(*(first_result(b) for b in others)))
            for w in waits:
                if running and not others:  # hold the wait until a background job finishes
                    await on_event("waiting", {"jobs": len(running)})
                    await asyncio.wait(running.values(), timeout=MAX_WAIT_SECONDS, return_when=asyncio.FIRST_COMPLETED)
                late = take_finished()
                msg = "A result arrived." if late else ("No call is running." if not running else
                                                        "No news. The wait ended after 0 seconds.")
                results.append({"type": "tool_result", "tool_use_id": w.id, "content": msg})
                results.extend(late)
            if not waits:
                results.extend(take_finished())
            messages.append({"role": "user", "content": results})
        return LoopResult("Stopped: turn limit reached.", calls, "max_turns", usage)
    finally:
        for t in running.values():
            t.cancel()


async def claude_json(system: str, user: str, schema: dict, model: str | None = None, effort: str = "low") -> dict:
    """Single structured-output call (planner, judge)."""
    client = _client()
    resp = await client.beta.messages.create(
        model=model or SETTINGS.orchestrator_model, max_tokens=8000, system=system,
        messages=[{"role": "user", "content": user}], thinking={"type": "adaptive"},
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        betas=[FALLBACK_BETA], fallbacks="default")
    if resp.stop_reason == "refusal":
        raise RuntimeError("model refused")
    return json.loads(_text(resp.content))


def _text(blocks) -> str:
    return "\n".join(b.text for b in blocks if getattr(b, "type", "") == "text").strip()
