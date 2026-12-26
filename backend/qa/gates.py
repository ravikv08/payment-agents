"""Quality gates: one command that decides whether a change may merge (`pr`) or a version may ship (`release`).

    python -m qa.gates pr
    python -m qa.gates release            # adds the container image and the Databricks workspace checks
    python -m qa.gates pr --only tests,uat

Exit codes decide, never a model. A gate that could not run is not a pass. GO still needs a person's approval.
The report goes to qa/out/report.md and report.json."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
OUT = Path(__file__).with_name("out")
PY = sys.executable
COVERAGE_FLOOR = 88


@dataclass(frozen=True)
class Gate:
    id: str
    proves: str
    steps: tuple[tuple[str, ...], ...]  # run in order; the first failure ends the gate
    stage: int  # stages run one after another, the gates of a stage side by side
    cwd: Path = BACKEND
    release_only: bool = False
    needs: tuple[str, ...] = ()  # environment variables
    timeout_s: int = 600


DBX = ("DATABRICKS_HOST", "DATABRICKS_WAREHOUSE_ID")
GATES = (
    Gate("lint", "No known bug patterns or unsafe calls in the Python code", ((PY, "-m", "ruff", "check", "."),), 0),
    Gate("secrets", "No credential in any file or in the git history", ((PY, "-m", "qa.checks", "secrets"),), 0),
    Gate("generated", "Grants and data model documents match the code", ((PY, "-m", "qa.checks", "generated"),), 0),
    Gate("dependencies", "Versions are locked and none has a known vulnerability",
         ((PY, "-m", "qa.checks", "locks"), (PY, "-m", "pip_audit", "-r", "requirements.txt", "--require-hashes", "--disable-pip", "--progress-spinner", "off"),
          ("npm", "--prefix", "../frontend", "audit", "--omit=dev", "--audit-level=high")), 0),
    Gate("quick-start", "The README's install line gives a new user everything a question and a follow-up need", ((PY, "-m", "qa.quickstart"),), 0),
    Gate("ui-build", "The web app type-checks and builds", (("npx", "tsc", "--noEmit"), ("npx", "next", "build")), 0, REPO / "frontend"),
    Gate("tests", f"Unit, integration and security tests pass and cover at least {COVERAGE_FLOOR}% of the code",
         ((PY, "-m", "pytest", "-q", "-n", "3", "--cov=app", "--cov=finagent", "--cov-report=term:skip-covered", f"--cov-fail-under={COVERAGE_FLOOR}"),), 1),
    Gate("regression", "No labelled question that used to pass now fails", ((PY, "-m", "qa.checks", "regression"),), 1),
    Gate("engines", "The built-in and LangGraph engines give the same answers",
         ((PY, "scripts/compare_orchestrators.py", "--repeats", "1", "--out", str(OUT / "engines.json")),), 2),
    Gate("uat", "A user can do each main task in a real browser", ((PY, "-m", "qa.uat"),), 2),
    Gate("recovery", "A run survives a server crash without repeating finished work", ((PY, "-m", "qa.recovery"),), 2),
    Gate("load", "The server stays responsive when busy and refuses overload cleanly", ((PY, "-m", "qa.load"),), 3),  # alone: it measures time
    Gate("image", "The container image builds, starts and is ready to answer", ((PY, "-m", "qa.release", "image"),), 4, release_only=True, timeout_s=1800),
    Gate("databricks-access", "Each agent's own login can read its tables and no others", ((PY, "scripts/verify_identities.py", "--sql"),), 4,
         release_only=True, needs=DBX, timeout_s=1200),
    Gate("databricks-app", "On the warehouse: ready, same answers as local, and audit records arrive", ((PY, "-m", "qa.release", "databricks"),), 5,
         release_only=True, needs=DBX, timeout_s=1200),
)


async def run(g: Gate) -> dict:
    t0, log = time.perf_counter(), OUT / f"{g.id}.log"
    res = {"gate": g.id, "proves": g.proves, "status": "pass", "detail": ""}
    if missing := [v for v in g.needs if not os.environ.get(v)]:
        return res | {"status": "not run", "detail": "missing " + ", ".join(missing), "seconds": 0}
    env = os.environ | {"FINAGENT_TRACING": "0", "NEXT_TELEMETRY_DISABLED": "1", "MLFLOW_DISABLE_TELEMETRY": "true"}
    with log.open("wb") as f:
        for step in g.steps:
            try:
                p = await asyncio.create_subprocess_exec(*step, cwd=g.cwd, env=env, stdout=f, stderr=subprocess.STDOUT)
            except FileNotFoundError:
                res |= {"status": "not run", "detail": f"{step[0]} is not installed"}
                break
            try:
                code = await asyncio.wait_for(p.wait(), g.timeout_s)
            except TimeoutError:
                p.kill()
                await p.wait()
                res |= {"status": "fail", "detail": f"stopped after {g.timeout_s} s"}
                break
            if code:
                res["status"] = "fail"
                break
    lines = [x for x in log.read_text(errors="replace").splitlines() if x.strip()]
    return res | {"detail": res["detail"] or (lines[-1][:200] if lines else ""), "seconds": round(time.perf_counter() - t0, 1)}


def verdict(results: list[dict], complete: bool) -> str:
    return "GO" if complete and results and all(r["status"] == "pass" for r in results) else "NO-GO"


def report(profile: str, results: list[dict], complete: bool) -> str:
    def git(*a: str) -> str:
        return subprocess.run(["git", *a], cwd=REPO, capture_output=True, text=True).stdout.strip()
    v = verdict(results, complete)
    commit = git("rev-parse", "--short", "HEAD") + (" with uncommitted changes" if git("status", "--porcelain") else "")
    (OUT / "report.json").write_text(json.dumps({"profile": profile, "verdict": v, "commit": commit, "results": results}, indent=2))
    rows = "\n".join("| {gate} | {status} | {proves} | {detail} | {seconds} s |".format(**r | {"detail": r["detail"].replace("|", "/")}) for r in results)
    note = "" if complete else "\nOnly some of the gates were selected, so this cannot be a GO.\n"
    text = (f"# Quality gates ({profile}): {v}\n\nCommit {commit}. Synthetic data, stand-in planner unless a gate says otherwise.\n{note}\n"
            f"| Gate | Result | What it proves | Detail | Time |\n|---|---|---|---|---|\n{rows}\n\n"
            "GO means that every gate passed. A person still approves the merge or the deployment.\n")
    (OUT / "report.md").write_text(text)
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a") as f:
            f.write(text)
    return v


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("profile", choices=("pr", "release"))
    ap.add_argument("--only", help="comma-separated gate ids")
    a = ap.parse_args()
    gates = [g for g in GATES if a.profile == "release" or not g.release_only]
    only = set(a.only.split(",")) if a.only else None
    if only and (unknown := only - {g.id for g in gates}):
        ap.error(f"unknown gate: {', '.join(sorted(unknown))}")
    chosen = [g for g in gates if not only or g.id in only]
    OUT.mkdir(exist_ok=True)
    results = []
    for stage in sorted({g.stage for g in chosen}):
        async def show(g: Gate) -> dict:
            r = await run(g)
            print(f"{r['status'].upper():8}{g.id:20}{r['seconds']:>7} s  {r['detail']}", flush=True)
            return r
        results += await asyncio.gather(*(show(g) for g in chosen if g.stage == stage))
    v = report(a.profile, results, complete=len(chosen) == len(gates))
    print(f"\n{v}. Report: {(OUT / 'report.md').relative_to(REPO)}")
    failed = any(r["status"] != "pass" for r in results)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
