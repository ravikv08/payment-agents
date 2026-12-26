"""Run the same questions through both orchestrator engines and compare results, latency and saved state.

    python scripts/compare_orchestrators.py            # local data, stand-in planner; writes data/orchestrator_compare.json

Each run gets an empty state store, because the investigator also reports earlier findings. Engines alternate, so neither
benefits from a warm cache. `--latency-ms` adds a simulated warehouse round trip to every tool call."""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from finagent.agents.orchestrator import run_question  # noqa: E402
from finagent.config import SETTINGS  # noqa: E402
from finagent.runtime import checkpoints as c  # noqa: E402

QUESTIONS = ["Full business health report for the last 30 days", "Give me a full end-to-end Apple Wallet health report for the last 7 days",
             "How is fraud performing?", "How are Visa and Mastercard performing?", "Which merchants are least profitable?",
             "Why did the approval rate drop on 2026-12-14?", "Show transaction volume and top merchants",
             "Are any senders sharing the same cards?", "What did incident INC-2041 affect?", "Are there settlement reconciliation breaks?",
             "Any AML structuring or sanctions screening hits?", "What is the weather in Paris?"]
SAME = ("answer", "confidence", "status", "plan", "judge", "rubric", "abstained")


async def once(q: str, engine: str) -> tuple[dict, int]:
    with tempfile.TemporaryDirectory() as d:
        c.set_checkpoints(c.SQLiteCheckpointStore(Path(d) / "s.db"))
        out = await run_question(q, engine=engine)
        c.get_checkpoints()._con.close()
        return out, sum(f.stat().st_size for f in Path(d).iterdir())


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repeats", type=int, default=5)
    ap.add_argument("--latency-ms", type=int, default=0)
    ap.add_argument("--out", default=str(ROOT / "data" / "orchestrator_compare.json"))
    a = ap.parse_args()
    object.__setattr__(SETTINGS, "sim_tool_latency_ms", a.latency_ms)
    rows = []
    for q in QUESTIONS:
        ms, size, outs = {"custom": [], "langgraph": []}, {}, {}
        for i in range(a.repeats + 1):
            for e in (("custom", "langgraph") if i % 2 else ("langgraph", "custom")):
                outs[e], size[e] = await once(q, e)
                if i:  # the first pass warms the database cache
                    ms[e].append(outs[e].get("latency_ms", 0))
        diff = [k for k in SAME if outs["custom"].get(k) != outs["langgraph"].get(k)]
        tools = {e: sorted(str(t) for r in outs[e].get("agents", {}).values() for t in r.get("tool_calls", [])) for e in outs}
        rows.append({"question": q, "agents": outs["custom"]["plan"]["agents"], "differences": diff, "same_tool_calls": tools["custom"] == tools["langgraph"],
                     "median_ms": {e: statistics.median(v) for e, v in ms.items()}, "state_kb": {e: round(v / 1024) for e, v in size.items()}})
        print(f"{'SAME' if not diff and rows[-1]['same_tool_calls'] else 'DIFF ' + str(diff)} {rows[-1]['median_ms']} {rows[-1]['state_kb']} KB | {q}")
    Path(a.out).write_text(json.dumps({"mode": SETTINGS.resolved_llm, "data": SETTINGS.data_backend, "date": date.today().isoformat(), "repeats": a.repeats,
                                       "simulated_tool_latency_ms": a.latency_ms, "rows": rows}, indent=1) + "\n")
    return int(any(r["differences"] or not r["same_tool_calls"] for r in rows))


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
