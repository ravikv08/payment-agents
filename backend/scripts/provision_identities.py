"""Create one service principal per agent and make Unity Catalog grants equal to AGENT_POLICY. Idempotent.

    python scripts/provision_identities.py            # dry run: print what would change
    python scripts/provision_identities.py --apply    # create principals, add missing grants, remove extra ones
    python scripts/provision_identities.py --verify   # exit 1 unless the workspace matches the policy exactly

Uses the workspace SCIM and Unity Catalog APIs, so it needs an admin identity but no running warehouse. It only touches
principals named in grant_plan() and only within the FinAgent catalog and schema. It creates no secrets.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from finagent.security.principals import grant_plan  # noqa: E402

UC = "/api/2.1/unity-catalog"


class Workspace:
    """The few API calls needed, kept small so tests can replace it."""

    def __init__(self):
        from databricks.sdk import WorkspaceClient

        self.w = WorkspaceClient()

    def principals(self) -> dict[str, str]:
        return {s.display_name: s.application_id for s in self.w.service_principals.list()}

    def create_principal(self, name: str) -> str:
        return self.w.service_principals.create(display_name=name, active=True).application_id

    def tables(self, catalog: str, schema: str) -> set[str]:
        return {t.name for t in self.w.tables.list(catalog, schema)}

    def grants(self, kind: str, name: str) -> dict[str, set[str]]:
        r = self.w.api_client.do("GET", f"{UC}/permissions/{kind}/{name}")
        return {a["principal"]: {p.replace(" ", "_") for p in a.get("privileges", [])} for a in r.get("privilege_assignments", [])}

    def change(self, kind: str, name: str, changes: list[dict]) -> None:
        self.w.api_client.do("PATCH", f"{UC}/permissions/{kind}/{name}", body={"changes": changes})


def desired(catalog: str, schema: str, existing_tables: set[str]) -> tuple[dict, set[str]]:
    """(kind, full name) -> principal name -> privileges, plus planned tables that are not deployed."""
    out: dict[tuple[str, str], dict[str, set[str]]] = {("catalog", catalog): {}, ("schema", f"{catalog}.{schema}"): {}}
    out |= {("table", f"{catalog}.{schema}.{t}"): {} for t in existing_tables}
    missing = set()
    for sp, tables in grant_plan().items():
        if tables:
            out[("catalog", catalog)][sp] = {"USE_CATALOG"}
            out[("schema", f"{catalog}.{schema}")][sp] = {"USE_SCHEMA"}
        for t, privs in tables.items():
            if t in existing_tables:
                out[("table", f"{catalog}.{schema}.{t}")][sp] = set(privs)
            else:
                missing.add(t)
    return out, missing


def diff(ws, want: dict, ids: dict[str, str]) -> list[tuple[str, str, list[dict]]]:
    """Changes that make our principals' grants exactly `want`. Other principals are never touched."""
    names = grant_plan()
    out = []
    for (kind, name), per_sp in want.items():
        have = ws.grants(kind, name)
        changes = []
        for sp in names:
            w, h = per_sp.get(sp, set()), have.get(ids.get(sp, ""), set())
            if w != h:
                changes.append({"principal": ids.get(sp, f"<new {sp}>"), "add": sorted(w - h), "remove": sorted(h - w)})
        if changes:
            out.append((kind, name, changes))
    return out


def main(argv: list[str] | None = None, ws=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--catalog", default=os.environ.get("FINAGENT_CATALOG", "workspace"))
    ap.add_argument("--schema", default=os.environ.get("FINAGENT_SCHEMA", "finagent"))
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--verify", action="store_true")
    a = ap.parse_args(argv)
    ws = ws or Workspace()
    ids = ws.principals()
    want, missing = desired(a.catalog, a.schema, ws.tables(a.catalog, a.schema))
    absent = [n for n in grant_plan() if n not in ids]
    if a.apply:
        for n in absent:
            ids[n] = ws.create_principal(n)
            print(f"created {n}")
        for kind, name, changes in diff(ws, want, ids):
            ws.change(kind, name, changes)
            print(f"granted on {kind} {name}: {len(changes)} principal(s)")
        absent = []
    changes = diff(ws, want, ids)
    for n in absent:
        print(f"missing principal: {n}")
    for kind, name, ch in changes:
        for c in ch:
            print(f"differs on {kind} {name}: {c}")
    if missing:
        print("planned tables not deployed yet, so not granted:", ", ".join(sorted(missing)))
    ok = not absent and not changes
    n_grants = sum(len(p) for per in want.values() for p in per.values())
    print(f"{len(grant_plan())} principals, {n_grants} privileges planned on deployed objects; in sync: {ok}")
    return 0 if ok or not (a.verify or a.apply) else 1


if __name__ == "__main__":
    raise SystemExit(main())
