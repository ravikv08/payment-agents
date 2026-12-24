"""Measure ontologies as text-to-SQL context: same model, same questions, different context.

    python scripts/auto_ontology/compare.py --repeats 3          # needs DATABRICKS_HOST / DATABRICKS_TOKEN

Arms: schema only; schema + curated ontology; schema + NVIDIA Auto Ontology; schema + curated ontology + governed metric
definitions. The last arm is reported apart, because the reference SQL follows those definitions. An offline experiment:
no agent gets model-written SQL. Queries run on a read-only local copy with file and network access turned off."""
from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(Path(__file__).parent)]
from finagent.config import SETTINGS  # noqa: E402
from finagent.data.metrics import CATALOG  # noqa: E402
from finagent.ontology import ENTITIES, RELATIONSHIPS  # noqa: E402
from load_source import source_tables  # noqa: E402
from questions import QUESTIONS  # noqa: E402

MODEL = "databricks-gpt-oss-120b"
SYSTEM = ("You write one DuckDB SELECT statement that answers the question, using only the tables given. Return only the SQL. "
          "Amounts ending in _minor are cents. \"Last 7 days\" means later than the latest txn_ts minus INTERVAL 7 DAY. If the question "
          "names no period, use all the data. "
          "Return just the columns asked for.")


@lru_cache(1)
def connect() -> duckdb.DuckDBPyConnection:
    """One locked connection per process: DuckDB shares the database instance, so its settings can be locked only once."""
    con = duckdb.connect(SETTINGS.local_db_path, read_only=True)
    con.execute("SET enable_external_access = false")
    con.execute("SET lock_configuration = true")
    return con


def schema_block(con) -> str:
    return "Tables:\n" + "\n".join(f"{t}(" + ", ".join(f"{r[0]} {r[1]}" for r in con.execute(f'DESCRIBE "{t}"').fetchall()) + ")"
                                   for t in source_tables(con))


def curated_block() -> str:
    out = ["Ontology:"]
    for n, e in ENTITIES.items():
        out.append(f"- {n} = {e['source']['table']}.{e['source']['key']}: {e['description']} Also called: {', '.join(e['synonyms'])}.")
    out += [f"- {r['from']} {r['name']} {r['to']}: {r['meaning']} SQL: {r['sql']}" for r in RELATIONSHIPS]
    return "\n".join(out)


def metrics_block() -> str:
    return "Metric definitions:\n" + "\n".join(
        f"- {k}: numerator {m.numerator}; denominator {m.denominator}; eligibility {m.eligibility}; source {m.source}"
        for k, m in CATALOG.items())


def norm(v):
    if isinstance(v, bool) or v is None:
        return v
    return float(v) if isinstance(v, (int, float, Decimal)) else str(v)


def same(a, b, rel: float = 1e-6) -> bool:
    """Numbers must agree to two decimals. The overall and card approval rates differ by only 0.08 points, so no looser."""
    if isinstance(a, float) and isinstance(b, float):
        return math.isclose(a, b, rel_tol=rel, abs_tol=6e-3)
    return a == b


def matches(ref: list[tuple], got: list[tuple], rel: float = 1e-6) -> bool:
    """Every reference row is present (extra columns allowed); extra rows are allowed only when their numbers are all zero."""
    left = [[norm(v) for v in r] for r in got]
    for r in ref:
        want = [norm(v) for v in r]
        hit = next((g for g in left if all(any(same(w, x, rel) for x in g) for w in want)), None)
        if hit is None:
            return False
        left.remove(hit)
    return all(not any(isinstance(x, float) and x for x in g) for g in left)


def run_sql(sql: str, seconds: float = 20.0) -> list[tuple]:
    con = connect().cursor()
    timer = threading.Timer(seconds, con.interrupt)
    timer.start()
    try:
        return con.execute(sql).fetchmany(1000)
    finally:
        timer.cancel()
        con.close()


def extract(text: str) -> str:
    m = re.search(r"```(?:sql)?\s*(.*?)```", text, re.S)
    return (m.group(1) if m else text).strip().rstrip(";")


def main() -> None:
    from databricks.sdk import WorkspaceClient
    from model_proxy import flatten, make_call

    from finagent.ontology.nvidia import prompt_block as auto_block

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--rescore", action="store_true", help="reuse the saved SQL; call the model only where the call failed")
    ap.add_argument("--out", default=str(ROOT / "data" / "ontology_compare.json"))
    a = ap.parse_args()
    call, con = make_call(WorkspaceClient().config), connect()
    schema = schema_block(con)
    arms = {"schema": schema, "curated": f"{schema}\n\n{curated_block()}", "auto_ontology": f"{schema}\n\n{auto_block()}",
            "curated_metrics": f"{schema}\n\n{curated_block()}\n\n{metrics_block()}"}
    refs = [con.execute(q[2]).fetchall() for q in QUESTIONS]

    old = json.loads(Path(a.out).read_text())["records"] if a.rescore else []
    saved = {(r["arm"], r["question"], r["rep"]): r for r in old if not r.get("call_failed")}

    def score(rec):
        try:
            got = run_sql(rec["sql"])
            return rec | {"ok": matches(refs[rec["q"]], got, 5e-3 if "percentile" in rec["question"] else 1e-6), "rows": [[str(v) for v in r] for r in got[:3]]}
        except Exception as e:  # noqa: BLE001 - SQL that does not run is a wrong answer
            return rec | {"error": str(e)[:300]}

    def one(job):
        arm, qi, rep = job
        kind, q, _ = QUESTIONS[qi]
        rec = {"arm": arm, "q": qi, "kind": kind, "rep": rep, "question": q, "ok": False}
        try:
            if (prev := saved.get((arm, q, rep))):
                return score(rec | {"sql": prev["sql"], "prompt_tokens": prev["prompt_tokens"]})
            resp = flatten(call(MODEL, {"messages": [{"role": "system", "content": f"{SYSTEM}\n\n{arms[arm]}"},
                                                     {"role": "user", "content": q}], "temperature": 0, "max_tokens": 4000}))
            rec |= {"sql": extract(resp["choices"][0]["message"]["content"]), "prompt_tokens": resp["usage"]["prompt_tokens"]}
        except Exception as e:  # noqa: BLE001 - a failed call is not a wrong answer; reported separately
            return rec | {"error": f"call: {e}"[:300], "call_failed": True}
        return score(rec)

    jobs = [(arm, qi, rep) for rep in range(a.repeats) for qi in range(len(QUESTIONS)) for arm in arms]
    with ThreadPoolExecutor(6) as pool:
        recs = list(pool.map(one, jobs))
    summary = {}
    for arm in arms:
        mine = [r for r in recs if r["arm"] == arm and not r.get("call_failed")]
        per_run = [sum(r["ok"] for r in mine if r["rep"] == rep) for rep in range(a.repeats)]
        summary[arm] = {"scored": len(mine), "correct": sum(r["ok"] for r in mine), "per_run": per_run,
                        **{k: f"{sum(r['ok'] for r in mine if r['kind'] == k)}/{sum(r['kind'] == k for r in mine)}"
                           for k in ("plain", "house")},
                        "call_failures": sum(1 for r in recs if r["arm"] == arm and r.get("call_failed")),
                        "median_prompt_tokens": statistics.median([r["prompt_tokens"] for r in mine]) if mine else None}
    Path(a.out).write_text(json.dumps({"model": MODEL, "repeats": a.repeats, "questions": len(QUESTIONS), "summary": summary,
                                       "records": recs}, indent=1))
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
