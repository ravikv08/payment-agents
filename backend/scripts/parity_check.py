"""Local DuckDB vs Unity Catalog parity: run the same fact questions on both stores and compare the answer text.

    FINAGENT_CATALOG=workspace FINAGENT_SCHEMA=finagent python scripts/parity_check.py

Each backend runs in its own process (settings are read once at import). Answers are deterministic in stand-in
mode. Each side starts with an empty state store, because answers mention how many earlier findings are in memory; so any
difference is a data or SQL-dialect difference."""
from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("FINAGENT_TRACING", "0")
IDS = re.compile(r"\b(q_)?[0-9a-f]{12}\b")


async def _answers() -> list[str]:
    from evals.suite import fact_cases
    from finagent.agents.orchestrator import run_question
    from finagent.agents.single import run_single

    out = []
    for kind, q, _ in fact_cases():
        r = await (run_question(q) if kind == "orchestrator" else run_single(q))
        out.append(IDS.sub("<id>", r["answer"]))
    return out


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "--emit":
        print("PARITY_JSON" + json.dumps(asyncio.run(_answers())))
        return 0
    from evals.suite import fact_cases

    res = {}
    for backend in ("local", "databricks"):
        with tempfile.TemporaryDirectory() as state:
            env = {**os.environ, "FINAGENT_DATA_BACKEND": backend, "FINAGENT_SQLITE_PATH": str(Path(state) / "state.db")}
            env.pop("FINAGENT_PG_DSN", None)
            p = subprocess.run([sys.executable, __file__, "--emit"], env=env, capture_output=True, text=True, cwd=ROOT)
        line = next((ln for ln in p.stdout.splitlines() if ln.startswith("PARITY_JSON")), None)
        if line is None:
            print(p.stderr[-2000:])
            return 2
        res[backend] = json.loads(line[len("PARITY_JSON"):])
    qs = [q for _, q, _ in fact_cases()]
    diffs = [{"question": q, "local": a, "unity_catalog": b} for q, a, b in zip(qs, res["local"], res["databricks"]) if a != b]
    out = {"questions": len(qs), "identical": len(qs) - len(diffs), "diffs": diffs}
    (ROOT / "data" / "parity.json").write_text(json.dumps(out, indent=2))
    print(f"identical answers: {out['identical']}/{out['questions']}")
    for d in diffs[:5]:
        print("-", d["question"])
    return 0 if not diffs else 1


if __name__ == "__main__":
    raise SystemExit(main())
