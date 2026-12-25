"""Deploy the local medallion build (bronze, silver, gold, knowledge graph) to a Unity Catalog schema.

Why this path: the local build is the dataset every test and ground-truth label was computed on, so shipping the
exact same rows to Unity Catalog makes local-vs-warehouse parity checkable row for row. The Spark jobs in
databricks/jobs/ remain the at-scale path (1M+ rows) once the Databricks CLI / bundle deploy is available.

Steps (idempotent; re-running replaces the tables):
  1. CREATE SCHEMA / VOLUME IF NOT EXISTS in the target catalog.
  2. Export each DuckDB table to Parquet (HUGEINT -> BIGINT, TIMESTAMP_S/NS -> TIMESTAMP so types are portable).
  3. Upload to /Volumes/<catalog>/<schema>/landing/<run>/ with the Files API.
  4. CREATE OR REPLACE TABLE ... AS SELECT * FROM read_files(...) on the SQL warehouse, with a layer comment.
  5. Verify every table's row count equals the local count; write a manifest.

This is a privileged deploy path run by an operator identity. Agents never reach it: their only data path is
the read-only store behind the ToolGateway.

Usage:
    python scripts/deploy_databricks.py --catalog workspace --schema finagent
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

LOCAL_ONLY = {"agent_runs", "agent_findings", "evaluation_results"}  # empty run-state tables; created, not loaded


def layer(name: str) -> str:
    if name.startswith("bronze_"):
        return "bronze"
    if name.startswith("gold_graph_"):
        return "gold (knowledge graph)"
    if name.startswith("gold_"):
        return "gold"
    return "silver"


def connect():
    from databricks import sql as dbsql
    from databricks.sdk.core import Config

    cfg = Config()
    wid = os.environ["DATABRICKS_WAREHOUSE_ID"]
    return dbsql.connect(server_hostname=cfg.host.replace("https://", ""), http_path=f"/sql/1.0/warehouses/{wid}",
                         credentials_provider=lambda: cfg.authenticate)


def portable_select(con, table: str) -> str:
    cols = con.execute("SELECT column_name, data_type FROM information_schema.columns WHERE table_name = ? "
                       "ORDER BY ordinal_position", [table]).fetchall()
    out = []
    for c, t in cols:
        if t == "HUGEINT":
            out.append(f'CAST("{c}" AS BIGINT) AS "{c}"')
        elif t in ("TIMESTAMP_S", "TIMESTAMP_NS", "TIMESTAMP_MS"):
            out.append(f'CAST("{c}" AS TIMESTAMP) AS "{c}"')
        else:
            out.append(f'"{c}"')
    return f'SELECT {", ".join(out)} FROM "{table}"'


def create_audit_table(cur, fq: str) -> None:
    """Same definition as databricks/jobs/02_build_silver_gold.py. Never replaced: it is the durable audit record."""
    cur.execute(f"CREATE TABLE IF NOT EXISTS {fq}.`agent_audit` (ts DOUBLE, event STRING, run_id STRING, agent STRING, payload STRING, "
                "prev STRING, hash STRING) COMMENT 'Append-only copy of the audit log. SYNTHETIC data.' "
                "TBLPROPERTIES ('delta.appendOnly' = 'true')")


def main() -> int:
    import duckdb
    from databricks.sdk import WorkspaceClient

    ap = argparse.ArgumentParser()
    ap.add_argument("--catalog", default=os.environ.get("FINAGENT_CATALOG", "workspace"))
    ap.add_argument("--schema", default=os.environ.get("FINAGENT_SCHEMA", "finagent"))
    ap.add_argument("--db", default=str(ROOT / "data" / "finagent.duckdb"))
    ap.add_argument("--only", nargs="*", help="deploy just these tables")
    ap.add_argument("--audit-table", action="store_true", help="only create the audit table; loads no data")
    args = ap.parse_args()

    cat, sch = args.catalog, args.schema
    fq = f"`{cat}`.`{sch}`"
    if args.audit_table:
        with connect() as conn, conn.cursor() as cur:
            create_audit_table(cur, fq)
        print(f"{cat}.{sch}.agent_audit exists")
        return 0
    run = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    vol = f"/Volumes/{cat}/{sch}/landing/{run}"
    local = duckdb.connect(args.db, read_only=True)
    tables = [r[0] for r in local.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_type = 'BASE TABLE' ORDER BY 1").fetchall()]
    if args.only:
        tables = [t for t in tables if t in set(args.only)]

    w = WorkspaceClient()
    conn = connect()
    cur = conn.cursor()
    t0 = time.time()
    cur.execute(f"CREATE SCHEMA IF NOT EXISTS {fq} COMMENT 'FinAgent Intelligence PoC. SYNTHETIC data only; "
                "the demo client is hypothetical. Medallion layers share one schema, prefixed bronze_/gold_.'")
    cur.execute(f"CREATE VOLUME IF NOT EXISTS {fq}.`landing` COMMENT 'Parquet landing zone for FinAgent deploys'")

    create_audit_table(cur, fq)

    manifest = {"run": run, "catalog": cat, "schema": sch, "tables": []}
    with tempfile.TemporaryDirectory() as tmp:
        for t in tables:
            n_local = local.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
            pq = Path(tmp) / f"{t}.parquet"
            local.execute(f"COPY ({portable_select(local, t)}) TO '{pq}' (FORMAT PARQUET)")
            path = f"{vol}/{t}.parquet"
            with open(pq, "rb") as fh:
                w.files.upload(path, fh, overwrite=True)
            comment = f"{layer(t)} layer. SYNTHETIC data (FinAgent PoC, hypothetical client). Deploy {run}."
            cur.execute(f"CREATE OR REPLACE TABLE {fq}.`{t}` COMMENT '{comment}' AS "
                        f"SELECT * FROM read_files('{path}', format => 'parquet')")
            cur.execute(f"SELECT COUNT(*) FROM {fq}.`{t}`")
            n_uc = cur.fetchone()[0]
            ok = n_uc == n_local
            manifest["tables"].append({"table": t, "layer": layer(t), "local_rows": n_local, "uc_rows": n_uc, "match": ok})
            print(f"{'OK ' if ok else 'BAD'} {t:34s} {layer(t):24s} local={n_local:>8} uc={n_uc:>8}", flush=True)

    manifest["seconds"] = round(time.time() - t0, 1)
    manifest["all_match"] = all(x["match"] for x in manifest["tables"])
    out = ROOT / "data" / "databricks_deploy_manifest.json"
    out.write_text(json.dumps(manifest, indent=2))
    print(f"{len(manifest['tables'])} tables, all_match={manifest['all_match']}, {manifest['seconds']}s -> {out}")
    cur.close()
    conn.close()
    return 0 if manifest["all_match"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
