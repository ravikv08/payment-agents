"""Routing eval: does the orchestrator call only the agents a question needs?

Labels are the builder's (in-sample for the keyword router). The 'paraphrase' split was written afterwards to avoid
the router's trigger words where natural, so it is a harder, more honest check; it is still builder-written.
Measures: exact-set match, precision/recall of selected agents, agents per question vs calling every specialist,
and (end-to-end on a sample) latency, tool calls, completion and grounding. Writes data/routing_eval.json.

    python -m evals.routing_eval            # routing only (fast)
    python -m evals.routing_eval --e2e 12   # plus end-to-end runs on 12 questions
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from pathlib import Path

os.environ.setdefault("FINAGENT_LLM", "standin")  # billing is opt-in: a key alone must not turn this eval into paid calls
from finagent.agents.orchestrator import ALL_AGENTS, WORKERS, finalize_plan, run_question, standin_plan  # noqa: E402
from finagent.config import SETTINGS  # noqa: E402
from finagent.events import Emitter  # noqa: E402

T, F, C, S, CO, N, R, DA, I, G = ("transactions", "fraud", "chargeback", "settlement", "compliance", "network", "revenue",
                                  "data_analysis", "investigator", "graph")
FULL_ANY = {T, F, C, S, CO, N, R, G, DA}  # Phase 5: a full report includes the shared-card ring check
FULL_WALLET = {T, F, C, DA}

CASES: list[tuple[str, str, set[str]]] = [
    # (split, question, expected agents)
    ("dev", "Show transaction volume and top merchants", {T}),
    ("dev", "How many transactions did we process this week?", {T}),
    ("dev", "What is the approval rate over the last 30 days?", {T}),
    ("dev", "Which decline codes are most common?", {T}),
    ("dev", "Who are our busiest merchants by volume?", {T}),
    ("dev", "How is fraud performing and are we missing any fraudulent transactions?", {F}),
    ("dev", "Is there a card-testing attack going on?", {F}),
    ("dev", "What is the fraud model's false positive rate?", {F}),
    ("dev", "What is our chargeback rate and which reasons drive it?", {C}),
    ("dev", "Which merchants have the most disputes?", {C}),
    ("dev", "Are there settlement reconciliation breaks?", {S}),
    ("dev", "Is any merchant funding delayed or short-paid?", {S}),
    ("dev", "Any AML structuring or sanctions screening hits?", {CO}),
    ("dev", "How many OFAC screening alerts did we raise?", {CO}),
    ("dev", "How are Visa and Mastercard performing?", {N}),
    ("dev", "Is any processor having an outage?", {N}),
    ("dev", "What is the p95 authorisation latency by network?", {N}),
    ("dev", "What is our revenue and net margin this month?", {R}),
    ("dev", "Which merchants are least profitable?", {R}),
    ("dev", "What is our take rate by product?", {R}),
    ("dev", "How do fraud and chargebacks connect?", {F, C, DA}),
    ("dev", "Fraud and dispute exposure for Apple Pay", {F, C, DA}),
    ("dev", "Why did the approval rate drop on 2026-12-14?", {I}),
    ("dev", "What caused the decline spike yesterday?", {I}),
    ("dev", "Why did approvals drop on Visa?", {N, I}),
    ("dev", "Give me a full end-to-end Apple Wallet health report for the last 7 days", FULL_WALLET),
    ("dev", "Full business health report for the last 30 days", FULL_ANY),
    ("dev", "Are any senders sharing the same cards?", {G}),
    ("dev", "How is S99001 connected to S99004?", {G}),
    ("dev", "What did incident INC-2041 affect?", {G}),
    ("dev", "Show the neighbourhood of merchant M0042", {G}),
    ("dev", "Executive summary of everything this week", FULL_ANY),
    ("dev", "Google Pay health check", FULL_WALLET),
    ("dev", "Revenue and settlement status for the last 14 days", {R, S}),
    ("paraphrase", "Are customers' cards getting turned down more than usual?", {T}),
    ("paraphrase", "Did anything go wrong with the schemes last week?", {N}),
    ("paraphrase", "Are we making money on our merchant clients?", {R}),
    ("paraphrase", "Did any of the payout batches land late?", {S}),
    ("paraphrase", "Are bad actors getting past our model?", {F}),
    ("paraphrase", "How much are cardholders contesting?", {C}),
    ("paraphrase", "Anyone splitting transfers to stay under the reporting threshold?", {CO}),
    ("paraphrase", "Is the platform slow to respond to authorisations?", {N}),
    ("paraphrase", "Walk me through how the business is doing", FULL_ANY),
    ("paraphrase", "Root cause the approval dip on 2026-12-14", {I}),
    ("paraphrase", "Are wallet pulls on Samsung healthy end to end?", FULL_WALLET),
    ("paraphrase", "What do we keep after paying interchange?", {R}),
]


def score(cases=CASES) -> dict:
    rows = []
    for split, q, exp in cases:
        t0 = time.perf_counter()
        got = set(finalize_plan(standin_plan(q))["agents"])
        rows.append({"split": split, "question": q, "expected": sorted(exp), "got": sorted(got), "exact": got == exp,
                     "tp": len(got & exp), "fp": len(got - exp), "fn": len(exp - got),
                     "route_ms": round(1000 * (time.perf_counter() - t0), 3)})
    out = {}
    for split in ("dev", "paraphrase", "all"):
        r = [x for x in rows if split == "all" or x["split"] == split]
        tp, fp, fn = (sum(x[k] for x in r) for k in ("tp", "fp", "fn"))
        out[split] = {"n": len(r), "exact_match": round(sum(x["exact"] for x in r) / len(r), 3),
                      "precision": round(tp / (tp + fp), 3) if tp + fp else None,
                      "recall": round(tp / (tp + fn), 3) if tp + fn else None,
                      "agents_per_question": round(sum(len(x["got"]) for x in r) / len(r), 2),
                      "expected_agents_per_question": round(sum(len(x["expected"]) for x in r) / len(r), 2)}
    out["call_everything_baseline_agents"] = len(WORKERS) + 1
    out["misses"] = [x for x in rows if not x["exact"]]
    return {"summary": out, "rows": rows}


async def e2e(n: int) -> dict:
    picks = [c for c in CASES if c[0] == "dev"][:: max(1, len([c for c in CASES if c[0] == "dev"]) // n)][:n]
    res = []
    for _, q, _ in picks:
        em = Emitter("eval")
        t0 = time.perf_counter()
        out = await run_question(q, em)
        res.append({"question": q, "agents": out["plan"]["agents"], "status": out["status"],
                    "latency_ms": round(1000 * (time.perf_counter() - t0), 1),
                    "tool_calls": sum(len(a.get("tool_calls", [])) for a in out["agents"].values()),
                    "grounded_summary": out["rubric"]["summary"]["grounded_numbers"],
                    "policy": out["policy_review"]["status"], "data_quality": out["data_quality"]["status"],
                    "skipped_with_reason": len(out["plan"]["skipped"])})
    lat = sorted(r["latency_ms"] for r in res)
    return {"n": len(res), "completed": sum(r["status"] == "completed" for r in res),
            "grounded_1_0": sum(r["grounded_summary"] == 1.0 for r in res),
            "latency_ms_p50": lat[len(lat) // 2], "latency_ms_max": lat[-1],
            "tool_calls_mean": round(sum(r["tool_calls"] for r in res) / len(res), 1),
            "cost_usd": "n/a (deterministic stand-in: no model calls)" if SETTINGS.resolved_llm != "anthropic" else "see traces",
            "runs": res}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--e2e", type=int, default=0)
    a = ap.parse_args()
    out = {"mode": SETTINGS.resolved_llm, "router": "keyword stand-in + code-enforced rules" if SETTINGS.resolved_llm != "anthropic"
           else "Claude planner + code-enforced rules", "labels": "builder-written; dev split is in-sample", **score()}
    if a.e2e:
        out["e2e"] = asyncio.run(e2e(a.e2e))
    p = Path(__file__).resolve().parents[1] / "data" / "routing_eval.json"
    p.write_text(json.dumps(out, indent=2, default=str))
    print(json.dumps({k: v for k, v in out["summary"].items() if k != "misses"}, indent=2))
    for m in out["summary"]["misses"]:
        print("MISS", m["split"], m["question"], "expected", m["expected"], "got", m["got"])
    if a.e2e:
        print(json.dumps({k: v for k, v in out["e2e"].items() if k != "runs"}, indent=2))


if __name__ == "__main__":
    main()
