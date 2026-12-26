"""Phase 2 benchmark: (1) single agent vs multi-agent on the same eval questions, (2) parallel vs sequential latency.

    python -m evals.benchmark            # writes data/benchmark.json and prints markdown tables

Local mode numbers measure the system (routing, tools, evidence, concurrency), not model quality. Simulated warehouse
latency is labelled as such in the output.
"""
from __future__ import annotations

import asyncio
import json
import os
import statistics
import uuid

os.environ.setdefault("FINAGENT_TRACING", "0")
os.environ.setdefault("FINAGENT_LLM", "standin")  # billing is opt-in: a key alone must not turn this eval into paid calls
os.environ.setdefault("MLFLOW_DISABLE_TELEMETRY", "true")

from evals.run_eval import dataset  # noqa: E402
from finagent.agents.orchestrator import run_question  # noqa: E402
from finagent.agents.single import run_single  # noqa: E402
from finagent.config import ROOT, SETTINGS  # noqa: E402


def facts_hit(answer: str, facts: list[str]) -> float:
    a = answer.lower()
    return sum(f.lower() in a for f in facts) / len(facts)


async def pattern_comparison() -> list[dict]:
    rows = []
    for case in dataset():
        q, facts = case["inputs"]["question"], case["expectations"]["expected_facts"]
        for pattern, fn in (("single", run_single), ("multi", run_question)):
            out = await fn(q, user="bench")
            rb = out.get("rubric") or {}
            g = (rb.get("answer") or rb.get("summary") or {}).get("grounded_numbers", 1.0 if out.get("blocked") else 0.0)
            tool_calls = len(out.get("tool_calls", [])) if pattern == "single" else \
                sum(len(a.get("tool_calls", [])) for a in out.get("agents", {}).values())
            rows.append({"question": q, "designed_for": case["inputs"]["pattern"], "pattern": pattern,
                         "fact_recall": round(facts_hit(out["answer"], facts), 3), "grounded": g,
                         "latency_ms": out.get("latency_ms") or 0.0, "tool_calls": tool_calls})
    return rows


async def latency_comparison(sim_ms: int, reps: int = 3) -> dict:
    object.__setattr__(SETTINGS, "sim_tool_latency_ms", sim_ms)
    q = "Give me a full end-to-end health report for the last 30 days"
    res = {}
    try:
        for mode in (True, False):
            lat = [(await run_question(q, run_id="bench-" + uuid.uuid4().hex[:8], parallel=mode))["latency_ms"] for _ in range(reps)]
            res["parallel" if mode else "sequential"] = statistics.median(lat)
    finally:
        object.__setattr__(SETTINGS, "sim_tool_latency_ms", 0)
    res["speedup"] = round(res["sequential"] / res["parallel"], 2)
    res["simulated_tool_latency_ms"] = sim_ms
    res["slow_scan_seconds"] = SETTINGS.slow_scan_seconds
    return res


def summarize(rows: list[dict]) -> dict:
    out = {}
    for p in ("single", "multi"):
        r = [x for x in rows if x["pattern"] == p]
        out[p] = {"fact_recall": round(statistics.mean(x["fact_recall"] for x in r), 3),
                  "grounded": round(statistics.mean(x["grounded"] for x in r), 3),
                  "median_latency_ms": statistics.median(x["latency_ms"] for x in r),
                  "mean_tool_calls": round(statistics.mean(x["tool_calls"] for x in r), 1)}
        for d in ("single", "orchestrator"):
            rd = [x for x in r if x["designed_for"] == d]
            out[p][f"fact_recall_on_{d}_questions"] = round(statistics.mean(x["fact_recall"] for x in rd), 3)
    return out


async def main() -> None:
    rows = await pattern_comparison()
    lat = {"local_no_sim": await latency_comparison(0), "sim_60ms": await latency_comparison(60)}
    result = {"mode": SETTINGS.resolved_llm, "data_backend": SETTINGS.data_backend, "patterns": summarize(rows),
              "latency": lat, "cases": rows}
    (ROOT / "data" / "benchmark.json").write_text(json.dumps(result, indent=2))
    print(json.dumps({k: v for k, v in result.items() if k != "cases"}, indent=2))
    print("\n| Question | Built for | Single recall | Multi recall |\n|---|---|---|---|")
    for i in range(0, len(rows), 2):
        s, m = rows[i], rows[i + 1]
        print(f"| {s['question'][:60]} | {s['designed_for']} | {s['fact_recall']:.2f} | {m['fact_recall']:.2f} |")


if __name__ == "__main__":
    asyncio.run(main())
