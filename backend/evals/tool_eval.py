"""Tool-use eval, following Anthropic's "Writing effective tools for agents" (see docs/TOOL_DESIGN.md).

    python -m evals.tool_eval            # offline: context size, facts kept, error quality, task check. No model needed
    python -m evals.tool_eval --claude   # runs the tasks with Claude and records the article's metrics (costs money)
    python -m evals.tool_eval --claude --limit 3 --max-usd 2   # a priced sample first

Offline part (deterministic, no model):
- context: characters of tool definitions and results per specialist for its standard plan, concise vs detailed
- facts:   planted ground-truth facts that must survive in the concise view of the tool that finds them
- errors:  malformed calls; the message itself must name the argument and say what is accepted (the appended example is
           not counted for that), and the example must work
- tasks:   the stand-in answers every task, which shows the tasks are answerable with the tools, NOT how well Claude does

Claude part: accuracy, tool calls, repeated calls, tool errors, tokens and runtime per task, split into dev and held_out.
Tune descriptions on dev only. `expected_tools` is reported as coverage, never scored: several routes can be right.
Writes data/tool_eval.json. Tasks and labels are builder-written on synthetic data.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import time
from collections import Counter

os.environ.setdefault("FINAGENT_TRACING", "0")
os.environ.setdefault("FINAGENT_LLM", "standin")  # billing is opt-in: a key alone must not turn this eval into paid calls

from evals.live import live_args, sample, use_claude  # noqa: E402
from finagent import analytics  # noqa: E402
from finagent.agents.base import Runtime, Task  # noqa: E402
from finagent.agents.specialists import SPECIALISTS, TRANSACTION_INTEL  # noqa: E402
from finagent.config import ROOT, SETTINGS  # noqa: E402
from finagent.data.store import get_store  # noqa: E402
from finagent.events import Emitter  # noqa: E402
from finagent.llm import Ledger  # noqa: E402
from finagent.security.gateway import AGENT_POLICY, RunScope, ToolGateway  # noqa: E402
from finagent.security.identity import issue_token  # noqa: E402
from finagent.tools.presentation import describe_error, model_view, render  # noqa: E402
from finagent.tools.registry import TOOLS  # noqa: E402

GT = json.loads((ROOT / "data" / "ground_truth.json").read_text())
AGENTS = {**SPECIALISTS, "transaction_intel": TRANSACTION_INTEL}

# (split, agent, question, days, wallet, facts the answer must contain (a tuple means any one of them), tools a good run is likely to use)
TASKS: list[tuple[str, str, str, int, str, list[str | tuple[str, ...]], set[str]]] = [
    ("dev", "transaction_intel", "Our approval rate dipped this week. Which day, what was behind it, and is there a record that "
     "confirms it?", 7, "any", [GT["processor_outage_date"], GT["outage_processor"], GT["outage_incident_id"]],
     {"metric_daily", "segment_breakdown", "incident_log"}),
    ("dev", "transaction_intel", "Apple Pay approvals looked weak this week. Is it one issuer, and is that confirmed?", 7, "apple_pay",
     [GT["apple_pay_incident_date"], GT["outage_issuer"]], {"metric_daily", "segment_breakdown", "incident_log"}),
    ("dev", "fraud", "Where is the fraud model weakest, and does card-token age matter?", 30, "any",
     [GT["missed_fraud_top_type"], "0-2d"], {"missed_fraud_breakdown", "deep_scan_missed_fraud"}),
    ("dev", "chargeback", "One merchant's disputes jumped. Who is it and which reason code dominates?", 30, "any",
     [GT["chargeback_spike_merchant"], GT["dispute_spike_merchant_top_reason"]], {"chargeback_merchants"}),
    ("dev", "settlement", "Finance says a client was paid less than expected. Which one?", 14, "any", [GT["short_pay_merchant"]],
     {"settlement_exceptions"}),
    ("dev", "network", "Is a processor misbehaving this week, and does an incident explain it?", 7, "any",
     [GT["outage_processor"], GT["outage_incident_id"]], {"processor_performance", "incident_log"}),
    ("dev", "graph", "How is sender S99001 connected to sender S99004?", 30, "any", [tuple(GT["ring_cards"])], {"graph_path"}),
    ("held_out", "transactions", "Which decline code grew the most on our worst day this week?", 7, "any",
     [GT["processor_outage_date"], (f"code {GT['outage_decline_code']}", "system malfunction", "system_malfunction")], {"metric_daily", "segment_breakdown"}),
    ("held_out", "fraud", "Someone may be testing stolen cards at one of our merchants. Which merchant?", 30, "any",
     [GT["card_testing_merchant"]], {"fraud_hotspot_merchants"}),
    ("held_out", "compliance", "Is anyone keeping transfers just under the review limit?", 30, "any", [GT["structuring_sender"]],
     {"structuring_candidates"}),
    ("held_out", "graph", "Is there a group of senders passing the same cards around?", 30, "any", GT["ring_senders"],
     {"shared_card_rings"}),
    ("held_out", "graph", "Who was affected by INC-2041?", 30, "any", [GT["outage_processor"]], {"incident_blast_radius"}),
]

# (agent, tool, malformed arguments, the argument the message must name, an accepted value it must show)
BAD_CALLS: list[tuple[str, str, dict, str, str]] = [
    ("fraud", "fraud_model_performance", {"days": 45, "wallet": "any"}, "days", "30"),
    ("fraud", "fraud_model_performance", {"days": "30", "wallet": "any"}, "days", "30"),
    ("fraud", "fraud_model_performance", {"days": 30, "wallet": "applepay"}, "wallet", "apple_pay"),
    ("fraud", "fraud_model_performance", {"days": 30}, "wallet", "any"),
    ("transactions", "top_merchants", {"days": 7, "wallet": "any", "limit": 5, "segment": "gaming"}, "segment", "limit"),
    ("transactions", "metric_daily", {"metric": "approvals", "days": 7, "filters": []}, "metric", "approval_rate"),
    ("transactions", "segment_breakdown", {"metric": "approval_rate", "day": "Dec 14", "baseline_days": 7,
                                            "dimension": "processor_id", "filters": []}, "day", "YYYY-MM-DD"),
    ("transactions", "segment_breakdown", {"metric": "approval_rate", "day": "2026-12-14", "baseline_days": 7,
                                            "dimension": "processor", "filters": []}, "dimension", "processor_id"),
    ("transactions", "metric_daily", {"metric": "approval_rate", "days": 7, "filters": [{"dimension": "wallet"}]}, "filters[0].value", "Copy it exactly"),
    ("graph", "graph_neighbourhood", {"entity_type": "sender", "entity_id": "sender:S99003", "hops": 1, "limit": 5}, "entity_id", "S00123"),
    ("graph", "incident_blast_radius", {"incident_id": "2041", "limit": 5}, "incident_id", "INC-1987"),
    ("transactions", "segment_breakdown", {"metric": "approval_rate", "day": "2026-02-30", "baseline_days": 7,
                                            "dimension": "wallet", "filters": []}, "day", "YYYY-MM-DD"),
]


def gateway() -> ToolGateway:
    return ToolGateway(get_store())


async def call(agent: str, tool: str, args: dict, blackboard: dict | None = None) -> dict:
    tok = issue_token(agent, "tool-eval", AGENT_POLICY[agent]["tools"])
    return await gateway().invoke(tok.raw, tool, args, RunScope("tool-eval", "eval", blackboard or {}, await analytics.now()))


async def run_task(agent: str, question: str, days: int, wallet: str, provider: str):
    em = Emitter("tool-eval")
    rt = Runtime(gateway(), RunScope("tool-eval", "eval", {}, await analytics.now()), em, provider)
    t0 = time.perf_counter()
    res = await AGENTS[agent].run(Task(question, days, wallet, "Answer the question directly."), rt)
    return res, round(time.perf_counter() - t0, 2)


async def context_size() -> list[dict]:
    """Definitions plus results that enter the model's context when each specialist runs its standard plan."""
    rows = []
    for name, agent in AGENTS.items():
        if name == "data_analysis":  # its inputs are other agents' findings
            continue
        res, _ = await run_task(name, "health check", 30, "any", "standin")
        size = {f: sum(len(render(model_view(TOOLS[k.split("#")[0]], v, f))) for k, v in res.findings.items())
                for f in ("concise", "detailed")}
        rows.append({"agent": name, "calls": len(res.findings), "definitions": len(json.dumps([t.api_schema() for t in agent.tools])),
                     "results_concise": size["concise"], "results_detailed": size["detailed"]})
    return rows


async def facts_kept() -> list[dict]:
    cases = [
        ("transactions", "metric_daily", {"metric": "approval_rate", "days": 90, "filters": []}, GT["processor_outage_date"]),
        ("transactions", "segment_breakdown", {"metric": "approval_rate", "day": GT["processor_outage_date"], "baseline_days": 7,
                                                "dimension": "processor_id", "filters": []}, GT["outage_processor"]),
        ("transactions", "incident_log", {"days": 90}, GT["outage_incident_id"]),
        ("fraud", "missed_fraud_breakdown", {"days": 90}, GT["missed_fraud_top_type"]),
        ("fraud", "fraud_hotspot_merchants", {"days": 30, "limit": 5}, GT["card_testing_merchant"]),
        ("chargeback", "chargeback_merchants", {"days": 30, "limit": 5}, GT["chargeback_spike_merchant"]),
        ("settlement", "settlement_exceptions", {"days": 30, "limit": 5}, GT["short_pay_merchant"]),
        ("compliance", "structuring_candidates", {"days": 90}, GT["structuring_sender"]),
        ("network", "processor_performance", {"days": 7}, GT["outage_processor"]),
        *[("graph", "shared_card_rings", {"days": 90, "min_senders": 3, "min_shared_cards": 2}, s) for s in GT["ring_senders"]],
    ]
    return [{"tool": t, "fact": f, "pass": f in render(model_view(TOOLS[t], await call(a, t, args), "concise"))} for a, t, args, f in cases]


async def error_quality() -> list[dict]:
    rows = []
    for agent, tool, args, names, accepted in BAD_CALLS:
        try:
            await call(agent, tool, args)
            msg = ""
        except ValueError as e:
            msg = describe_error(e, tool)
        explanation, _, example = msg.partition("Example of a valid call: ")
        if example:
            await call(agent, tool, json.loads(example))  # raises if the example is wrong
        rows.append({"tool": tool, "args": args, "message": msg, "pass": names in explanation and accepted in explanation})
    return rows


def states(answer: str, fact: str | tuple[str, ...]) -> bool:
    """The answer states the fact as a whole word or number: '96' is not found in '96.1%' or '1,096'."""
    text = re.sub(r"[*`]", "", answer)
    return any(re.search(rf"(?<![\w.,-]){re.escape(f)}(?![\w%-]|[.,]\d)", text, re.IGNORECASE)
               for f in ((fact,) if isinstance(fact, str) else fact))


async def tasks(provider: str, limit: int | None = None, spend: Ledger | None = None) -> list[dict]:
    rows = []
    for split, agent, q, days, wallet, facts, expected in sample(TASKS, limit):
        with Ledger(parent=spend) as led:
            res, secs = await run_task(agent, q, days, wallet, provider)
        used = Counter(json.dumps([c["tool"], c["args"]], sort_keys=True) for c in res.tool_calls)
        missing = [f for f in facts if not states(res.summary, f)]
        rows.append({"split": split, "agent": agent, "question": q, "pass": res.status == "done" and not missing, "missing": missing,
                     "tool_calls": sum(used.values()), "repeated_calls": sum(n - 1 for n in used.values()),
                     "tool_errors": res.tool_errors, "expected_tools_used": round(len(expected & {c["tool"] for c in res.tool_calls}) / len(expected), 2),
                     "tokens": sum(res.usage.values()), "usd": round(led.usd, 4), "models": sorted(led.models), "call_failures": led.failures,
                     "seconds": secs, "error": res.error, "answer": res.summary})
    return rows


def summarise(rows: list[dict]) -> dict:
    out = {}
    for split in ("dev", "held_out"):
        ran = [x for x in rows if x["split"] == split]
        r = [x for x in ran if not x["call_failures"]]  # an API failure is not a wrong answer: count it apart
        out[split] = {"n": len(r), "not_measured": len(ran) - len(r), "passed": sum(x["pass"] for x in r),
                      **{k: round(sum(x[k] for x in r) / len(r), 4) if r else None for k in ("tool_calls", "repeated_calls", "tool_errors", "tokens", "usd", "seconds")}}
    return out


async def main(claude: bool, limit: int | None = None, max_usd: float = 5.0) -> dict:
    if claude:
        use_claude()
    spend = Ledger(cap_usd=max_usd)
    t = await tasks("anthropic" if claude else "standin", limit, spend)
    out = {"mode": SETTINGS.worker_model if claude else "standin (no model: task numbers check the tasks, not Claude)",
           "context_chars": await context_size(), "facts_kept": await facts_kept(), "errors": await error_quality(),
           "usd": round(spend.usd, 4), "tasks_summary": summarise(t), "tasks": t}
    (ROOT / "data" / "tool_eval.json").write_text(json.dumps(out, indent=2, default=str))
    return out


if __name__ == "__main__":
    a = live_args(argparse.ArgumentParser(), max_usd=5.0).parse_args()
    r = asyncio.run(main(a.claude, a.limit, a.max_usd))
    print("mode:", r["mode"], "| spent: $", r["usd"])
    for x in r["context_chars"]:
        print(f"  {x['agent']:18} calls {x['calls']:2}  definitions {x['definitions']:6}  results concise {x['results_concise']:6}  detailed {x['results_detailed']:6}")
    for k in ("facts_kept", "errors"):
        print(f"{k}: {sum(x['pass'] for x in r[k])}/{len(r[k])}")
        for x in r[k]:
            if not x["pass"]:
                print("  FAIL", x)
    print("tasks:", json.dumps(r["tasks_summary"]))
    for x in r["tasks"]:
        if not x["pass"]:
            print("  FAIL", x["split"], x["question"], x["missing"], x["error"])
