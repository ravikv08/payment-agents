"""Small repository checks used by the gates: secrets, generated files, lock files and the regression baseline.

Usage: python -m qa.checks secrets|generated|locks|regression [--accept]"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
BASELINE = Path(__file__).with_name("baseline.json")

SECRETS = {"Databricks token": r"\bdapi[0-9a-f]{32}", "Databricks OAuth secret": r"\bdose[0-9a-f]{32}", "Anthropic key": r"sk-ant-[\w-]{20}",
           "NVIDIA key": r"nvapi-[\w-]{20}", "GitHub token": r"\b(?:gh[pousr]_\w{30}|github_pat_\w{30})", "AWS key": r"\bAKIA[0-9A-Z]{16}\b",
           "Private key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----", "Workspace address": r"\bdbc-[0-9a-f]{8}-[0-9a-f]{4}\.cloud\.databricks\.com"}


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True, errors="replace", check=True).stdout


def secrets() -> list[str]:
    """Every tracked or new file, and every line ever committed: this repository is public, and history is too."""
    found = []
    texts = {f: (REPO / f).read_text(errors="replace") for f in git("ls-files", "-co", "--exclude-standard").splitlines() if (REPO / f).is_file()}
    texts["git history"] = git("log", "-p", "--all", "--no-color")
    for where, text in texts.items():
        found += [f"{where}: {kind}" for kind, rx in SECRETS.items() if re.search(rx, text)]  # never print the match
    return found


def generated() -> list[str]:
    """docs/DATA_MODEL.md and databricks/sql/grants.sql must be what the code generates."""
    files = [REPO / "docs" / "DATA_MODEL.md", REPO / "databricks" / "sql" / "grants.sql"]
    before = [f.read_bytes() for f in files]
    try:
        for script in ("render_data_model.py", "render_grants.py"):
            subprocess.run([sys.executable, f"scripts/{script}"], cwd=BACKEND, check=True, capture_output=True)
        return [f"{f.relative_to(REPO)} is out of date: run make docs" for f, b in zip(files, before, strict=True) if f.read_bytes() != b]
    finally:
        for f, b in zip(files, before, strict=True):
            f.write_bytes(b)


def locks() -> list[str]:
    """Every declared dependency is pinned, and the development lock does not test other versions than those that ship."""
    from packaging.requirements import Requirement

    def pins(name: str) -> dict[str, set[str]]:
        out: dict[str, set[str]] = {}
        for pkg, ver in re.findall(r"^([\w.-]+)(?:\[[\w,-]+\])?==([^\s;\\]+)", (BACKEND / name).read_text(), re.M):
            out.setdefault(pkg.lower(), set()).add(ver)
        return out
    ship, dev = pins("requirements.txt"), pins("requirements-dev.txt")
    p = tomllib.loads((BACKEND / "pyproject.toml").read_text())["project"]
    extras = p["optional-dependencies"]
    problems = [f"{k} differs between the two lock files" for k in ship if dev.get(k) != ship[k]]
    for lock, reqs in ((ship, p["dependencies"] + extras["databricks"] + extras["langgraph"] + extras["postgres"]), (dev, extras["dev"])):
        for r in map(Requirement, reqs):
            pinned = lock.get(r.name.lower())
            if not pinned or not all(r.specifier.contains(v) for v in pinned):
                problems.append(f"{r} is not locked: run make lock")
    return problems


def regression(accept: bool = False) -> list[str]:
    """The labelled suite against the committed baseline: a case that used to pass may not fail, and no case may disappear."""
    import asyncio

    from evals import suite

    res = asyncio.run(suite.main())
    failing = sorted({f"{r['cat']}: {r['case']}" for r in res["rows"] if not r["pass"]})
    now = {"cases": len(res["rows"]), "known_failures": failing}
    print(f"{res['summary']['all']['passed']} of {now['cases']} cases pass")
    if accept:
        BASELINE.write_text(json.dumps(now, indent=2) + "\n")
        return []
    base = json.loads(BASELINE.read_text())
    if fixed := sorted(set(base["known_failures"]) - set(failing)):
        print("now passing, so remove them from the baseline (python -m qa.checks regression --accept):", *fixed, sep="\n  ")
    problems = [f"used to pass: {x}" for x in failing if x not in base["known_failures"]]
    if now["cases"] < base["cases"]:
        problems.append(f"the suite has {now['cases']} cases, the baseline {base['cases']}")
    return problems


if __name__ == "__main__":
    name, *rest = sys.argv[1:] or [""]
    checks = {"secrets": secrets, "generated": generated, "locks": locks, "regression": regression}
    if name not in checks or rest not in ([], ["--accept"]) or (rest and name != "regression"):
        raise SystemExit(__doc__)
    bad = regression(accept=bool(rest)) if name == "regression" else checks[name]()
    print("\n".join(bad) or "ok")
    raise SystemExit(1 if bad else 0)
