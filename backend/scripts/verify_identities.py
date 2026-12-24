"""Prove the per-agent boundary from the outside: sign in AS each service principal and check what it can reach.

    python scripts/verify_identities.py          # Unity Catalog metadata check (no warehouse needed)
    python scripts/verify_identities.py --sql    # also run one allowed and one forbidden SELECT per agent

Metadata check: the tables Unity Catalog shows each principal must equal exactly the tables its tools declare.
Secrets are minted for one hour, kept in memory, never printed, and deleted when the script ends.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from finagent.config import SETTINGS  # noqa: E402
from finagent.security.gateway import AGENT_POLICY, tables_for  # noqa: E402
from finagent.security.principals import AgentCredentials  # noqa: E402


def visible(cfg, catalog: str, schema: str) -> set[str]:
    from databricks.sdk import WorkspaceClient

    return {t.name for t in WorkspaceClient(config=cfg).tables.list(catalog, schema)}


def sql_check(cfg, agent: str, s) -> tuple[bool, str]:
    from finagent.data.store import DatabricksSQLStore

    store = DatabricksSQLStore(s, pool_size=1, cfg=cfg)
    ok, notes = True, []
    allowed = tables_for(agent)[:1]
    for table, expect in [*((t, True) for t in allowed), ("cards", False), ("bronze_transactions", False)]:
        try:
            asyncio.run(store.query(f"SELECT COUNT(*) AS n FROM {s.uc_catalog}.{s.uc_schema}.{table}", {}, 1))
            got, why = True, "read"
        except Exception as e:  # noqa: BLE001
            text = str(e)
            got, why = False, "denied" if "PERMISSION" in text.upper() else f"error: {text[:120]}"
            ok &= why == "denied"  # an outage is not proof of a denial
        ok &= got == expect
        notes.append(f"{table}: {why}")
    return ok, "; ".join(notes)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sql", action="store_true")
    a = ap.parse_args()
    s = replace(SETTINGS, uc_catalog=os.environ.get("FINAGENT_CATALOG", "workspace"),
                uc_schema=os.environ.get("FINAGENT_SCHEMA", "finagent"))
    creds = AgentCredentials(s.databricks_host, mint=True)

    def check(agent: str) -> tuple[str, bool, str]:
        try:
            cfg = creds.config(agent)
            want = set(tables_for(agent))
            try:
                got = visible(cfg, s.uc_catalog, s.uc_schema)
            except Exception as e:  # noqa: BLE001
                if want or "USE SCHEMA" not in str(e).upper().replace("_", " "):
                    raise
                got = set()  # no tables planned: Unity Catalog refuses the schema itself
            ok = got == want
            note = f"sees {len(got)} tables" + ("" if ok else f" | extra {sorted(got - want)} missing {sorted(want - got)}")
            if a.sql:
                ok2, n2 = sql_check(cfg, agent, s)
                ok, note = ok and ok2, f"{note} | {n2}"
            return agent, ok, note
        except Exception as e:  # noqa: BLE001 - report every agent, not just the first failure
            return agent, False, f"{type(e).__name__}: {str(e)[:200]}"

    try:
        with ThreadPoolExecutor(4) as ex:
            rows = list(ex.map(check, AGENT_POLICY))
    finally:
        creds.revoke()
    for agent, ok, note in rows:
        print(f"{'OK ' if ok else 'BAD'} {agent:18s} {note}")
    good = sum(ok for _, ok, _ in rows)
    print(f"{good}/{len(rows)} agents have exactly their policy's access")
    return 0 if good == len(rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
