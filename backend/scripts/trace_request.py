"""Follow one question through every component: guardrail, plan, routing, specialists, tools and queries, checks, answer.

    python scripts/trace_request.py "How are Visa and Mastercard performing over the last 7 days?"
    python scripts/trace_request.py "How is Apple Pay fraud this week?" --then "and for Google Pay?"      # LangGraph conversation
    FINAGENT_DATA_BACKEND=databricks python scripts/trace_request.py "..." --sql                          # on the SQL warehouse

It runs the real code and prints what each part recorded. Run history goes to a temporary folder."""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import tempfile
import uuid
from pathlib import Path

STATE = tempfile.TemporaryDirectory()
os.environ |= {"FINAGENT_SQLITE_PATH": f"{STATE.name}/runs.db", "FINAGENT_AUDIT_LOG": f"{STATE.name}/audit.jsonl"}
os.environ.setdefault("FINAGENT_TRACING", "0")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from finagent.agents.orchestrator import run_question  # noqa: E402
from finagent.config import SETTINGS  # noqa: E402
from finagent.data.store import get_store  # noqa: E402
from finagent.errors import UserError  # noqa: E402
from finagent.events import Emitter  # noqa: E402
from finagent.runtime.checkpoints import get_checkpoints  # noqa: E402
from finagent.runtime.tasks import TaskStore  # noqa: E402
from finagent.security.audit import get_audit  # noqa: E402

CHECKS = ("data_quality", "rubric", "policy_review", "judge")


def say(t: float, who: str, text: str) -> None:
    print(f"{t * 1000:7.0f} ms  {who:<15} {text}")


async def trace(question: str, engine: str, thread_id: str | None) -> dict:
    em = Emitter(uuid.uuid4().hex[:12], persist=True)
    out = await run_question(question, em, engine=engine, thread_id=thread_id)
    print(f"\nQUESTION  {question}\nRUN       {em.run_id}  engine {engine}, planner {SETTINGS.resolved_llm}, data {SETTINGS.data_backend}\n")
    t0, skipped = em.log[0]["t"], 0
    for e in em.log:
        t, node, kind = e["t"] - t0, e.get("node", ""), e["kind"]
        if kind == "plan":
            say(t, "plan", f"{', '.join(e['agents']) or 'nobody'}; {e['days']} days; wallet {e['wallet']}")
            say(t, "", e["rationale"])
        elif kind == "tool_call":
            say(t, node, f"-> {e['tool']}({', '.join(f'{k}={v}' for k, v in e['args'].items())})")
        elif kind == "tool_result":
            say(t, node, f"<- {e['tool']}: {e['preview']}")
        elif kind == "node" and e["status"] == "skipped":
            skipped += 1
        elif kind == "node" and (node in CHECKS or e["status"] in ("error", "retrying", "blocked", "needs_review")) and e["status"] != "running":
            say(t, node, f"{e['status']}: {e['detail']}")
        elif kind == "node" and node not in ("user", "orchestrator", "summary", "report") and e["status"] in ("running", "done"):
            say(t, node, f"{'starts' if e['status'] == 'running' else 'done'}: {e['detail']}")
    calls = [r for r in get_audit().tail(500) if r.get("run_id") == em.run_id and r["event"] == "tool_call"]
    print(f"\nSKIPPED   {skipped} specialists, each with a recorded reason")
    print("AUDIT     " + "\n          ".join(f"{c['agent']}.{c['tool']} {c['outcome']}, {c['ms']:.0f} ms, reads {', '.join(c.get('tables', []))}: "
                                               f"{', '.join(q['query_id'] for q in c.get('queries', []))}" for c in calls))
    tasks = TaskStore(get_checkpoints()).for_run(em.run_id)
    print(f"STATE     {len(tasks)} tasks ({', '.join(sorted({x['status'] for x in tasks})) or 'none'}), {len(get_checkpoints().events(em.run_id))} events saved")
    print(f"RESULT    {out.get('status', 'blocked' if out.get('blocked') else 'done')}, confidence {out['confidence']:.0%}, {out.get('latency_ms', 0):.0f} ms\n\n{out['answer']}\n")
    return out


def show_sql() -> None:
    cls = type(get_store())
    plain = cls.query

    async def query(self, sql, params, max_rows):
        rows = await plain(self, sql, params, max_rows)
        print(f"SQL  {' '.join(sql.split())}\n     {params} -> {len(rows)} rows")
        return rows
    cls.query = query


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("question")
    ap.add_argument("--then", help="a follow-up question in the same conversation (uses LangGraph)")
    ap.add_argument("--engine", choices=("custom", "langgraph"), default=SETTINGS.orchestrator)
    ap.add_argument("--sql", action="store_true", help="print every query with its bound values")
    a = ap.parse_args()
    if a.sql:
        show_sql()
    first = await trace(a.question, "langgraph" if a.then else a.engine, None)
    if a.then:
        await trace(a.then, "langgraph", first["thread_id"])


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except UserError as e:
        sys.exit(str(e))
