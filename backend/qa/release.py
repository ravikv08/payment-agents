"""Release-only gates. python -m qa.release image | databricks"""
from __future__ import annotations

import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

import httpx

from qa.server import Server, events

REPO = Path(__file__).resolve().parents[2]
QUESTION = "How are Visa and Mastercard performing over the last 7 days?"


def image() -> None:
    """Build the image as it would ship, start it, and ask it a question."""
    tag = f"finagent-gate:{secrets.token_hex(4)}"
    extra = ["--secret", f"id=extra_ca,src={ca}"] if (ca := os.environ.get("EXTRA_CA")) else []
    subprocess.run(["docker", "build", *extra, "-t", tag, "."], cwd=REPO, check=True)
    cid = subprocess.run(["docker", "run", "-d", "-p", "127.0.0.1::8000", tag], check=True, capture_output=True, text=True).stdout.strip()
    try:
        url = "http://" + subprocess.run(["docker", "port", cid, "8000"], check=True, capture_output=True, text=True).stdout.split()[-1]
        for _ in range(120):
            try:
                if httpx.get(url + "/api/ready", timeout=3).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(1)
        else:
            raise SystemExit("the container did not become ready")
        final = events(httpx.post(url + "/api/ask", json={"question": QUESTION, "pattern": "orchestrator"}, timeout=120).text)[-1]
        uid = subprocess.run(["docker", "exec", cid, "id", "-u"], check=True, capture_output=True, text=True).stdout.strip()
        if final["kind"] != "final" or uid == "0" or "FinAgent" not in httpx.get(url).text:
            raise SystemExit(f"last event {final['kind']}, user id {uid}, or the web app is missing")
    finally:
        subprocess.run(["docker", "rm", "-f", cid], capture_output=True)
        subprocess.run(["docker", "rmi", tag], capture_output=True)
    print("the image is ready, answers a question, serves the web app and does not run as root")


def databricks() -> None:
    """The app against the SQL warehouse: the same answers as local, and every audit record in the workspace table."""
    env = os.environ | {"FINAGENT_CATALOG": os.environ.get("FINAGENT_CATALOG", "workspace"), "FINAGENT_SCHEMA": os.environ.get("FINAGENT_SCHEMA", "finagent")}
    subprocess.run([sys.executable, "scripts/parity_check.py"], cwd=REPO / "backend", env=env, check=True)
    with Server(FINAGENT_DATA_BACKEND="databricks", FINAGENT_CATALOG=env["FINAGENT_CATALOG"], FINAGENT_SCHEMA=env["FINAGENT_SCHEMA"],
                FINAGENT_TOKEN_SECRET=secrets.token_hex(32)) as s:
        final = s.ask(QUESTION, pattern="orchestrator")[-1]
        if final["kind"] != "final":
            raise SystemExit(f"the app could not answer: {final.get('message')}")
        want = [r["hash"] for r in httpx.get(s.url + "/api/audit?n=500").json()["records"] if r.get("run_id") == final["run_id"]]
        got = arrived(env, final["run_id"], len(want))
    if not want or sorted(got) != sorted(want):
        raise SystemExit(f"{len(got)} of {len(want)} audit records reached the workspace table")
    print(f"answers match local; all {len(want)} audit records of one run are in the workspace table")


def arrived(env: dict, run_id: str, n: int) -> list[str]:
    from finagent.config import Settings
    from finagent.data.store import DatabricksSQLStore

    con = DatabricksSQLStore(Settings())._connect()
    rows: list = []
    with con.cursor() as cur:
        for _ in range(20):
            cur.execute(f"SELECT hash FROM {env['FINAGENT_CATALOG']}.{env['FINAGENT_SCHEMA']}.agent_audit WHERE run_id = :r", {"r": run_id})
            rows = cur.fetchall()
            if len(rows) >= n:
                break
            time.sleep(2)
    con.close()
    return [r[0] for r in rows]


if __name__ == "__main__":
    {"image": image, "databricks": databricks}[sys.argv[1]]()
