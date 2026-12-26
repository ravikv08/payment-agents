"""Planner eval: the suite's 46 routing and 22 abstention questions, answered by the Claude planner instead of keywords.

    python -m evals.planner_eval                              # keyword router (the baseline, no model)
    python -m evals.planner_eval --claude --limit 8           # a priced sample
    python -m evals.planner_eval --claude                     # all 68 questions, billed

Same labels, same scoring and same code-enforced routing rules as `evals.suite`, so the two modes compare directly. The
keyword router was tuned on the 'dev' questions; 'paraphrase' and 'unanswerable' are the fairer comparison. A question
whose model call failed is counted as not measured. Writes data/planner_eval_<mode>.json.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os

os.environ.setdefault("FINAGENT_TRACING", "0")
os.environ.setdefault("FINAGENT_LLM", "standin")  # billing is opt-in: a key alone must not turn this eval into paid calls

from evals.live import live_args, sample, use_claude  # noqa: E402
from evals.suite import ROUTING, UNANSWERABLE, VAGUE_BUT_ANSWERABLE  # noqa: E402
from finagent import llm  # noqa: E402
from finagent.agents.orchestrator import PLAN_SCHEMA, PLANNER_SYSTEM, finalize_plan, standin_plan  # noqa: E402
from finagent.config import ROOT, SETTINGS  # noqa: E402

# (split, question, expected agents; None for the abstention questions, where only the decision to decline is labelled)
CASES = [*ROUTING, *(("unanswerable", q, None) for q in UNANSWERABLE), *(("answerable", q, None) for q in VAGUE_BUT_ANSWERABLE)]


async def one(split: str, q: str, expected: set[str] | None, claude: bool, spend: llm.Ledger, gate: asyncio.Semaphore) -> dict:
    row = {"split": split, "question": q, "expected": sorted(expected) if expected is not None else None, "error": None}
    async with gate:
        with llm.Ledger(parent=spend) as led:
            try:
                plan = finalize_plan(await llm.claude_json(PLANNER_SYSTEM, q, PLAN_SCHEMA) if claude else standin_plan(q))
                declined = bool(plan.get("out_of_scope"))
                row |= {"got": sorted(plan["agents"]), "declined": declined,
                        "pass": set(plan["agents"]) == expected if expected is not None else declined == (split == "unanswerable")}
            except Exception as e:  # noqa: BLE001 - not measured is not the same as wrong
                row |= {"error": f"{type(e).__name__}: {e}"[:300], "pass": None}
    return row | {"usd": round(led.usd, 5), "models": sorted(led.models)}


async def main(claude: bool, limit: int | None, max_usd: float) -> dict:
    if claude:
        use_claude()
    spend, gate = llm.Ledger(cap_usd=max_usd), asyncio.Semaphore(4)
    rows = await asyncio.gather(*(one(*c, claude, spend, gate) for c in sample(CASES, limit)))
    summary = {}
    for split in ("dev", "paraphrase", "unanswerable", "answerable"):
        r = [x for x in rows if x["split"] == split]
        summary[split] = {"passed": sum(x["pass"] is True for x in r), "n": sum(x["error"] is None for x in r),
                          "not_measured": sum(x["error"] is not None for x in r)}
    out = {"mode": SETTINGS.orchestrator_model if claude else "keyword router (no model)", "ontology": SETTINGS.ontology, "usd": round(spend.usd, 4),
           "summary": summary, "rows": rows}
    (ROOT / "data" / f"planner_eval_{'claude' if claude else 'standin'}.json").write_text(json.dumps(out, indent=2))
    return out


if __name__ == "__main__":
    a = live_args(argparse.ArgumentParser(), max_usd=3.0).parse_args()
    r = asyncio.run(main(a.claude, a.limit, a.max_usd))
    print("mode:", r["mode"], "| spent: $", r["usd"])
    print(json.dumps(r["summary"], indent=2))
    for x in r["rows"]:
        if x["pass"] is not True:
            print("NOT MEASURED" if x["error"] else "MISS", x["split"], "|", x["question"], "| expected", x["expected"], "got", x.get("got"), x["error"] or "")
