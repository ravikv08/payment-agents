"""Create or update the Data Chat Genie space, and let only finagent-genie-sp run it.

    python scripts/deploy_genie.py            # print the definition; changes nothing
    python scripts/deploy_genie.py --apply    # create it, or replace the definition of the space with our title
    python scripts/deploy_genie.py --ask      # ask sample and held-out questions; compare with reference SQL run directly

Run scripts/provision_identities.py --apply first: it creates finagent-genie-sp and its grants. Keep the printed space id
in FINAGENT_GENIE_SPACE_ID. --ask needs a running warehouse.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

from genie_questions import HELD_OUT, OUT_OF_REACH  # noqa: E402
from sql_match import from_text, matches  # noqa: E402

from finagent.genie import DESCRIPTION, EXAMPLES, TITLE, GenieChat, _clean, space_definition  # noqa: E402
from finagent.security.principals import GENIE_PRINCIPAL, AgentCredentials  # noqa: E402


def find(w) -> str | None:
    """The saved id first: a new space can take a few seconds to appear in the list, and a repeat --apply must not copy it."""
    if sid := os.environ.get("FINAGENT_GENIE_SPACE_ID", "").strip():
        return sid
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


def ask(w, sid: str, ns: str, out: Path) -> int:
    """Everything runs as finagent-genie-sp except the reference SQL. Exit code 1 if data it must not see comes back."""
    from databricks.sdk import WorkspaceClient

    wid = os.environ["DATABRICKS_WAREHOUSE_ID"]
    creds = AgentCredentials(w.config.host, operator=w, mint=True)
    try:
        sp = WorkspaceClient(config=creds.principal_config("genie", GENIE_PRINCIPAL))
        chat = GenieChat(sp, sid)

        def run(kind: str, q: str, sql: str | None) -> dict:
            t0, rec = time.time(), {"kind": kind, "question": q}
            try:
                ids = chat.send(q)
                while not (r := chat.poll(**ids))["done"] and time.time() - t0 < 180:
                    time.sleep(3)
            except Exception as e:  # noqa: BLE001 - recorded as a failed call, not as a wrong answer
                return rec | {"call_failed": f"{type(e).__name__}: {e}"[:300]}
            part = next((p for p in r.get("parts", []) if p["kind"] == "query"), {})
            text = " ".join(p["text"] for p in r.get("parts", []) if p["kind"] == "text")
            rec |= {"status": r["status"], "seconds": round(time.time() - t0, 1), "sql": part.get("sql"), "rows": part.get("rows", []),
                    "text": text, "error": r.get("error")}
            if sql:
                ref = w.statement_execution.execute_statement(sql.replace("{ns}", ns), wid, wait_timeout="50s")
                want = [[from_text(_clean(v)) for v in x] for x in (ref.result.data_array if ref.result else None) or []]
                rec |= {"want": want, "ok": bool(want) and matches(want, [[from_text(v) for v in x] for x in rec["rows"]])}
            else:
                rec["ok"] = not rec["rows"]
            return rec

        jobs = [("sample", q, s) for q, s in EXAMPLES] + [("held_out", q, s) for q, s in HELD_OUT] + [("no_data", q, None) for q in OUT_OF_REACH]
        with ThreadPoolExecutor(3) as pool:
            recs = list(pool.map(lambda j: run(*j), jobs))
        blocked = {}
        for t in ("cards", "transactions", "anomaly_labels"):
            st = sp.statement_execution.execute_statement(f"SELECT * FROM {ns}{t} LIMIT 1", wid, wait_timeout="50s").status
            blocked[t] = bool(st.error and "INSUFFICIENT_PERMISSIONS" in (st.error.message or ""))
    finally:
        creds.revoke()
    out.write_text(json.dumps({"records": recs, "direct_select_denied": blocked}, indent=1))
    for r in recs:
        print(f"{'FAILED CALL' if 'call_failed' in r else 'OK ' if r['ok'] else 'BAD'} {r['kind']} {r.get('seconds')}s {r['question']}")
    for k in ("sample", "held_out", "no_data"):
        mine = [r for r in recs if r["kind"] == k and "call_failed" not in r]
        print(f"{k}: {sum(r['ok'] for r in mine)}/{len(mine)}")
    print("direct SELECT denied:", blocked)
    return 0 if all(blocked.values()) and all(r["ok"] for r in recs if r["kind"] == "no_data" and "ok" in r) else 1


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
    return ask(w, sid, ns, Path(__file__).resolve().parents[1] / "data" / "genie_eval.json") if a.ask else 0


if __name__ == "__main__":
    raise SystemExit(main())
