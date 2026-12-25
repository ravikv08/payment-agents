"""Create or update the Data Chat Genie space, and let only finagent-genie-sp run it.

    python scripts/deploy_genie.py            # print the definition; changes nothing
    python scripts/deploy_genie.py --apply    # create it, or replace the definition of the space with our title
    python scripts/deploy_genie.py --ask      # ask each sample question and compare with the same SQL run directly

Run scripts/provision_identities.py --apply first: it creates finagent-genie-sp and its grants. Keep the printed space id
in FINAGENT_GENIE_SPACE_ID. --ask needs a running warehouse.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from finagent.genie import DESCRIPTION, EXAMPLES, TITLE, GenieChat, space_definition  # noqa: E402
from finagent.security.principals import GENIE_PRINCIPAL, AgentCredentials  # noqa: E402


def find(w) -> str | None:
    page = None
    while True:
        r = w.genie.list_spaces(page_token=page)
        for s in r.spaces or []:
            if s.title == TITLE:
                return s.space_id
        page = r.next_page_token
        if not page:
            return None


def apply(w, definition: dict) -> str:
    from databricks.sdk.service import iam

    sp = next((s for s in w.service_principals.list() if s.display_name == GENIE_PRINCIPAL), None)
    if sp is None:
        raise SystemExit(f"{GENIE_PRINCIPAL} does not exist: run scripts/provision_identities.py --apply first")
    body, sid = json.dumps(definition), find(w)
    if sid:
        w.genie.update_space(sid, serialized_space=body, title=TITLE, description=DESCRIPTION)
    else:
        sid = w.genie.create_space(os.environ["DATABRICKS_WAREHOUSE_ID"], body, title=TITLE, description=DESCRIPTION).space_id
    w.permissions.update("genie", sid, access_control_list=[
        iam.AccessControlRequest(service_principal_name=sp.application_id, permission_level=iam.PermissionLevel.CAN_RUN)])
    return sid


def ask(w, sid: str, ns: str) -> int:
    from databricks.sdk import WorkspaceClient

    creds = AgentCredentials(w.config.host, operator=w, mint=True)
    try:
        chat = GenieChat(WorkspaceClient(config=creds.principal_config("genie", GENIE_PRINCIPAL)), sid)
        good = 0
        for q, sql in EXAMPLES:
            ids, t0 = chat.send(q), time.time()
            while not (r := chat.poll(**ids))["done"] and time.time() - t0 < 180:
                time.sleep(3)
            rows = next((p["rows"] for p in r.get("parts", []) if p["kind"] == "query"), [])
            ref = w.statement_execution.execute_statement(sql.replace("{ns}", ns), os.environ["DATABRICKS_WAREHOUSE_ID"],
                                                          wait_timeout="50s")
            want = (ref.result.data_array if ref.result else None) or []
            ok = bool(want) and rows == want
            good += ok
            print(f"{'OK ' if ok else 'BAD'} {time.time() - t0:5.1f}s {q} | first row {rows[:1]} vs {want[:1]}")
        print(f"{good}/{len(EXAMPLES)} sample answers equal the reference SQL")
        return 0 if good == len(EXAMPLES) else 1
    finally:
        creds.revoke()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--catalog", default=os.environ.get("FINAGENT_CATALOG", "workspace"))
    ap.add_argument("--schema", default=os.environ.get("FINAGENT_SCHEMA", "finagent"))
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--ask", action="store_true")
    a = ap.parse_args()
    ns = f"{a.catalog}.{a.schema}."
    definition = space_definition(ns)
    if not (a.apply or a.ask):
        print(json.dumps(definition, indent=2))
        return 0
    from databricks.sdk import WorkspaceClient

    w = WorkspaceClient()
    sid = apply(w, definition) if a.apply else find(w)
    if not sid:
        raise SystemExit("the space does not exist yet: run with --apply")
    print(f"FINAGENT_GENIE_SPACE_ID={sid}")
    return ask(w, sid, ns) if a.ask else 0


if __name__ == "__main__":
    raise SystemExit(main())
