"""Read-only connectivity check for the configured Databricks workspace and SQL warehouse.

Reads DATABRICKS_HOST + DATABRICKS_TOKEN (or any Databricks SDK auth) and DATABRICKS_WAREHOUSE_ID.
Runs SELECT statements only and prints who you are, the warehouse state and the visible catalogs."""
from __future__ import annotations

import os
import sys
import time


def main() -> int:
    from databricks import sql as dbsql
    from databricks.sdk import WorkspaceClient
    from databricks.sdk.core import Config

    missing = [v for v in ("DATABRICKS_HOST", "DATABRICKS_WAREHOUSE_ID") if not os.environ.get(v)]
    if missing:
        print("missing environment variables:", ", ".join(missing))
        return 2
    cfg, wid = Config(), os.environ["DATABRICKS_WAREHOUSE_ID"]
    wh = WorkspaceClient(config=cfg).warehouses.get(wid)
    print(f"warehouse: {wh.name} | state {wh.state.value if wh.state else '?'} | size {wh.cluster_size} | "
          f"serverless {wh.enable_serverless_compute} | auto-stop {wh.auto_stop_mins} min")
    t0 = time.time()
    with dbsql.connect(server_hostname=cfg.host.replace("https://", ""), http_path=f"/sql/1.0/warehouses/{wid}",
                       credentials_provider=lambda: cfg.authenticate, use_cloud_fetch=False) as conn, conn.cursor() as cur:
        cur.execute("SELECT current_user() AS u, current_version().dbsql_version AS v")
        u, v = cur.fetchone()
        cur.execute("SHOW CATALOGS")
        cats = [r[0] for r in cur.fetchall()]
        schema = f"{os.environ.get('FINAGENT_CATALOG', 'workspace')}.{os.environ.get('FINAGENT_SCHEMA', 'finagent')}"
        try:
            cur.execute(f"SELECT COUNT(*) FROM {schema}.transactions")
            deployed = f"{cur.fetchone()[0]:,} rows in {schema}.transactions"
        except Exception:  # noqa: BLE001 - not deployed yet
            deployed = f"{schema} not deployed yet (run make dbx-deploy)"
    print(f"connected as {u} | DBSQL {v} | {time.time() - t0:.1f}s (includes warehouse start)")
    print("catalogs:", ", ".join(cats))
    print("finagent:", deployed)
    return 0


if __name__ == "__main__":
    sys.exit(main())
