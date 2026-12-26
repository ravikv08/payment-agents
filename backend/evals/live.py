"""Shared by the evals that can run with Claude: the switch to paid calls, sampling, and one minimal call to test the key.

    python -m evals.live            # one tiny call: does the key work, which model answered, what did it cost
"""
from __future__ import annotations

import argparse
import asyncio
import json

from finagent import llm
from finagent.config import SETTINGS, anthropic_key


def use_claude() -> None:
    """The only place where an eval turns on paid calls. Evals run with the stand-in otherwise, even when a key is set."""
    import os
    if not (anthropic_key() or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
        raise SystemExit("--claude needs FINAGENT_ANTHROPIC_API_KEY (or ANTHROPIC_API_KEY). Nothing was run or measured.")
    object.__setattr__(SETTINGS, "llm_provider", "anthropic")


def live_args(ap: argparse.ArgumentParser, max_usd: float) -> argparse.ArgumentParser:
    ap.add_argument("--claude", action="store_true", help="run with Claude (billed)")
    ap.add_argument("--limit", type=int, help="run only this many cases, spread evenly over the set")
    ap.add_argument("--max-usd", type=float, default=max_usd, help="start no further model call once this much is spent (default %(default)s)")
    return ap


def sample(cases: list, limit: int | None) -> list:
    if not limit or limit >= len(cases):
        return list(cases)
    return [cases[i * len(cases) // limit] for i in range(limit)]


async def probe() -> dict:
    with llm.Ledger(cap_usd=0.10) as led:
        out = await llm.claude_json("Reply with the requested JSON.", "Set ok to true.", {
            "type": "object", "additionalProperties": False, "required": ["ok"], "properties": {"ok": {"type": "boolean"}}})
    return {"ok": out["ok"], "models": sorted(led.models), "input_tokens": led.input_tokens, "output_tokens": led.output_tokens,
            "usd": round(led.usd, 6)}


if __name__ == "__main__":
    use_claude()
    try:
        print(json.dumps(asyncio.run(probe())))
    except Exception as e:  # noqa: BLE001 - say what the API said, never the key
        raise SystemExit(f"The key was found but the call failed: {type(e).__name__}: {e}")
