"""The gates themselves: a broken gate that always passes would be worse than none."""
from __future__ import annotations

import asyncio
import json
import sys

import pytest

from qa import checks, gates


@pytest.fixture(autouse=True)
def out(tmp_path, monkeypatch):
    monkeypatch.setattr(gates, "OUT", tmp_path)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    return tmp_path


def result(*steps, **kw):
    return asyncio.run(gates.run(gates.Gate("g", "p", tuple((sys.executable, "-c", s) for s in steps), 0, **kw)))


def test_a_gate_passes_only_when_every_step_does():
    assert result("print('fine')")["status"] == "pass"
    assert result("raise SystemExit('broken')", "print('fine')") | {"seconds": 0} == {
        "gate": "g", "proves": "p", "status": "fail", "detail": "broken", "seconds": 0}
    assert result("import time; time.sleep(30)", timeout_s=1)["status"] == "fail"


def test_a_gate_that_could_not_run_blocks_the_release(monkeypatch):
    monkeypatch.delenv("NOT_SET", raising=False)
    r = result("print('fine')", needs=("NOT_SET",))
    assert r["status"] == "not run" and gates.verdict([r], True) == "NO-GO"
    r = asyncio.run(gates.run(gates.Gate("g", "p", (("no-such-program",),), 0)))
    assert r["status"] == "not run" and gates.verdict([r], True) == "NO-GO"


def test_go_needs_every_gate(out):
    ok = {"gate": "g", "proves": "p", "status": "pass", "detail": "a|b", "seconds": 1}
    assert gates.verdict([ok], True) == "GO" and gates.verdict([ok], False) == "NO-GO" and gates.verdict([], True) == "NO-GO"
    gates.report("pr", [ok], True)
    assert json.loads((out / "report.json").read_text())["verdict"] == "GO" and "| a/b |" in (out / "report.md").read_text()


def test_the_secret_scan_finds_a_token_without_printing_it(tmp_path, monkeypatch):
    token = "dapi" + "0123456789abcdef" * 2
    monkeypatch.setattr(checks, "REPO", tmp_path)
    checks.git("init", "-q")
    checks.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "x")
    assert checks.secrets() == []
    (tmp_path / "a.txt").write_text(f"key = {token}")
    assert checks.secrets() == ["a.txt: Databricks token"]
    checks.git("add", ".")
    checks.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "x")
    (tmp_path / "a.txt").write_text("")
    assert checks.secrets() == ["git history: Databricks token"]  # deleting the file does not take it back


def test_a_regression_or_a_missing_case_fails(tmp_path, monkeypatch):
    from evals import suite
    rows = [{"cat": "facts", "case": "a", "pass": True}, {"cat": "facts", "case": "b", "pass": False}]

    async def main():
        return {"rows": rows, "summary": {"all": {"passed": sum(r["pass"] for r in rows)}}}
    monkeypatch.setattr(suite, "main", main)
    monkeypatch.setattr(checks, "BASELINE", tmp_path / "b.json")
    assert checks.regression(accept=True) == [] and checks.regression() == []
    rows[0]["pass"] = False
    assert checks.regression() == ["used to pass: facts: a"]
    del rows[0]
    assert checks.regression() == ["the suite has 1 cases, the baseline 2"]
