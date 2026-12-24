"""Run one question through each agent pattern, then read the traces back from the tracking server and check them.

    MLFLOW_TRACKING_URI=databricks python scripts/trace_check.py

Data and model follow the usual settings (local DuckDB and the stand-in unless configured), and each trace is tagged
with both. Exits 1 if a trace is missing, has no uploaded spans, or lacks its agent and tool spans.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


async def runs() -> dict[str, str | None]:
    from finagent.agents.orchestrator import run_question
    from finagent.agents.single import run_single

    return {"single": (await run_single("What was our approval rate in the last 7 days?")).get("trace_id"),
            "orchestrator": (await run_question("Give me a full payment health report for the last 7 days")).get("trace_id")}


def main() -> int:
    from finagent import tracing

    ids = asyncio.run(runs())
    print("tracing:", tracing.status())
    tracing.flush()
    import mlflow

    ok = True
    for pattern, tid in ids.items():
        t = mlflow.get_trace(tid) if tid else None
        kinds = [s.span_type for s in t.data.spans] if t else []
        good = bool(kinds) and "TOOL" in kinds and (pattern == "single" or "AGENT" in kinds)
        ok &= good
        tags = {k: v for k, v in (t.info.tags if t else {}).items() if k.startswith("finagent.")}
        print(f"{'OK ' if good else 'BAD'} {pattern:13s} {tid} | {len(kinds)} spans, {kinds.count('TOOL')} tool calls | {tags}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
