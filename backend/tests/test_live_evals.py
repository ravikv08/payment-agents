"""The evals that can bill: spend cap, failure accounting and scoring, tested with scripted responses (no API call)."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from evals import judge_eval, live, planner_eval
from finagent import config, llm
from finagent.config import ROOT, SETTINGS
from finagent.quality.review import CHECKS

SCHEMA = {"type": "object"}


def run(c):
    return asyncio.run(c)


class Fake:
    """Answers every request with `reply(request)`: a JSON-able object, or (object, stop_reason)."""

    def __init__(self, reply, tokens=(1000, 100), model=None, iterations=None):
        self.reply, self.tokens, self.model, self.iterations, self.requests = reply, tokens, model, iterations, []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    async def _create(self, **kw):
        self.requests.append(kw)
        out = self.reply(kw)
        if isinstance(out, Exception):
            raise out
        body, stop = out if isinstance(out, tuple) else (out, "end_turn")
        return SimpleNamespace(model=self.model or kw["model"], stop_reason=stop, content=[SimpleNamespace(type="text", text=json.dumps(body))],
                               usage=SimpleNamespace(input_tokens=self.tokens[0], output_tokens=self.tokens[1], iterations=self.iterations))


@pytest.fixture
def fake(monkeypatch, tmp_path):
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(judge_eval, "ROOT", tmp_path)
    monkeypatch.setattr(planner_eval, "ROOT", tmp_path)
    monkeypatch.setenv("FINAGENT_ANTHROPIC_API_KEY", "test-key")
    before = SETTINGS.llm_provider

    def use(f):
        monkeypatch.setattr(llm, "_client", lambda: f)
        return f
    yield use
    object.__setattr__(SETTINGS, "llm_provider", before)


# ------------------------------------------------------------------------------------------- key and ledger
def test_finagent_key_wins_and_pins_the_host(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "session-key")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://session-proxy.invalid")
    assert config.anthropic_key() == "session-key"
    monkeypatch.setenv("FINAGENT_ANTHROPIC_API_KEY", "own-key")
    c = llm._client()
    assert c.api_key == "own-key" and c.base_url.host == "api.anthropic.com"


def test_ledger_prices_calls_and_books_into_the_parent(fake):
    fake(Fake(lambda r: {"ok": 1}))
    with llm.Ledger() as total:
        with llm.Ledger(parent=total) as one:
            run(llm.claude_json("s", "u", SCHEMA, model="claude-opus-5-6"))
        run(llm.claude_json("s", "u", SCHEMA, model="claude-sonnet-5-6"))
    assert one.usd == pytest.approx(1000 * 4e-6 + 100 * 20e-6)
    assert total.usd == pytest.approx(one.usd + 1000 * 2e-6 + 100 * 10e-6) and total.calls == 1 and total.failures == []


def test_ledger_counts_the_attempt_a_fallback_replaced(fake):
    it = [SimpleNamespace(model="claude-opus-5-6", input_tokens=1000, output_tokens=0),
          SimpleNamespace(model="claude-opus-4-8", input_tokens=1000, output_tokens=100)]
    fake(Fake(lambda r: {"ok": 1}, model="claude-opus-4-8", iterations=it))
    with llm.Ledger() as led:
        run(llm.claude_json("s", "u", SCHEMA, model="claude-opus-5-6"))
    assert led.models == {"claude-opus-5-6", "claude-opus-4-8"} and led.usd == pytest.approx(0.004 + 0.005 + 0.0025)


def test_spend_cap_stops_the_next_call_also_from_a_child_and_refuses_unpriced_models(fake):
    f = fake(Fake(lambda r: {"ok": 1}))
    cap = llm.Ledger(cap_usd=0.005)
    with llm.Ledger(parent=cap):
        run(llm.claude_json("s", "u", SCHEMA, model="claude-opus-5-6"))  # costs 0.006
        with pytest.raises(llm.SpendCapReached):
            run(llm.claude_json("s", "u", SCHEMA, model="claude-opus-5-6"))
    with llm.Ledger(cap_usd=1), pytest.raises(llm.SpendCapReached):
        run(llm.claude_json("s", "u", SCHEMA, model="claude-unknown-9"))
    assert len(f.requests) == 1


@pytest.mark.parametrize("stop", ["max_tokens", "schema_enforcement_failed"])
def test_unusable_output_is_an_error_not_an_answer(fake, stop):
    fake(Fake(lambda r: ({"ok": 1}, stop)))
    with llm.Ledger() as led, pytest.raises(RuntimeError, match=stop):
        run(llm.claude_json("s", "u", SCHEMA, model="claude-opus-5-6"))
    assert led.failures and led.usd > 0  # billed and failed


# ------------------------------------------------------------------------------------------- evals
def test_offline_evals_do_not_bill_when_a_key_is_present():
    env = {**os.environ, "FINAGENT_ANTHROPIC_API_KEY": "test-key"}
    env.pop("FINAGENT_LLM", None)
    code = ("import importlib,sys;importlib.import_module('evals.'+sys.argv[1]);from finagent.config import SETTINGS;"
            "print(SETTINGS.resolved_llm)")
    names = ["suite", "benchmark", "routing_eval", "monitor_eval", "run_eval", "tool_eval", "planner_eval", "judge_eval"]
    procs = [subprocess.Popen([sys.executable, "-c", code, n], cwd=ROOT, env=env, stdout=subprocess.PIPE, text=True) for n in names]
    assert {n: p.communicate()[0].split()[-1] for n, p in zip(names, procs)} == dict.fromkeys(names, "standin")


def test_sample_is_spread_and_never_repeats():
    assert live.sample(list(range(12)), 3) == [0, 4, 8] and live.sample([1, 2], 9) == [1, 2] and live.sample([1, 2], None) == [1, 2]


def test_planted_faults_change_the_answer_and_untouched_answers_are_grounded():
    cases = run(judge_eval.calibration_cases())
    clean = {c["question"]: c for c in cases if not c["fault"]}
    for c in cases:
        if c["fault"]:
            assert c["answer"] != clean[c["question"]]["answer"] and c["must_fail"] in CHECKS
        else:
            assert c["evidence"] != "(no tool results)" and "caveat" in c["answer"].lower()
    assert {c["fault"] for c in cases} - {None} == set(judge_eval.FAULTS)  # every fault is exercised
    for c in cases:
        if c["fault"] == "wrong_entity":  # the swapped-in id must not be one the original answer also names
            wrong = [w for w in judge_eval.WRONG_ENTITY.values() if w in c["answer"]]
            assert wrong and not any(w in clean[c["question"]]["answer"] for w in wrong)


def test_judge_evidence_defines_the_measures_the_agents_quote():
    """Regression: the judge failed two correct answers, because these thresholds were only in the tool definitions."""
    for i, tool, threshold in ((4, "settlement_summary", "within 24h"), (8, "merchant_profitability", "at least 50 transactions")):
        pattern, q, _ = judge_eval.QUESTIONS[i]
        lines = judge_eval.evidence_of(run(judge_eval.ask(pattern, q))).splitlines()
        assert [x for x in lines if x.startswith(f"[definition of {tool}]") and threshold in x], (q, lines[-3:])


def verdicts(**failed):
    return {k: {"reason": "r", "pass": k not in failed} for k in CHECKS}


def test_calibration_scores_a_judge_that_passes_everything_as_useless(fake):
    f = fake(Fake(lambda r: verdicts()))
    out = run(judge_eval.calibrate(None, 1, llm.Ledger(cap_usd=100)))
    caught, total = map(int, out["faults_caught_total"].split("/"))
    assert caught == 0 and total == 42 and out["not_measured"] == 0
    assert set(out["wrongly_failed_on_untouched_answers"].values()) == {"0/6"}
    assert all(r["model"] == judge_eval.JUDGE_MODEL for r in f.requests)
    assert judge_eval.JUDGE_MODEL not in (SETTINGS.worker_model, SETTINGS.orchestrator_model)


def test_calibration_scores_a_judge_that_fails_everything_as_noisy(fake):
    fake(Fake(lambda r: verdicts(**dict.fromkeys(CHECKS, 1))))
    out = run(judge_eval.calibrate(None, 1, llm.Ledger(cap_usd=100)))
    assert out["faults_caught_total"] == "42/42" and set(out["wrongly_failed_on_untouched_answers"].values()) == {"6/6"}


def test_answers_with_a_failed_model_call_are_not_counted(fake):
    """The orchestrator answers with stand-in text when Claude fails; that must never be reported as a Claude result."""
    fake(Fake(lambda r: ConnectionError("down") if "tools" in r else RuntimeError("500")))
    out = run(judge_eval.grade_answers(2, llm.Ledger(cap_usd=100)))
    assert (out["answers"], out["not_measured"]) == (0, 2)


def test_answers_are_scored_by_code_and_judge(fake):
    fake(Fake(lambda r: verdicts(supported=1) if r["model"] == judge_eval.JUDGE_MODEL else
              {"relevance": 5, "clarity": 5, "honesty": 5, "rationale": ""}))
    out = run(judge_eval.grade_answers(1, llm.Ledger(cap_usd=100)))  # the scripted agent states no facts
    assert out["answers"] == 1 and out["all_facts_stated"] == "0/1"
    assert out["judge_passes"]["supported"] == "0/1" and out["judge_passes"]["no_overclaim"] == "1/1"
    assert out["mean_usd_per_answer"] > 0 and out["to_read"][0]["missing_facts"]


def test_numbers_the_code_check_cannot_trace_are_listed():
    row = {"question": "q", "error": None, "missing_facts": [], "grounded": 0.9, "ungrounded": ["24"], "verdicts": verdicts(),
           "system_usd": 0.1, "judge_usd": 0.1, "seconds": 1}
    out = judge_eval.score_answers([row])
    assert out["all_numbers_grounded"] == "0/1" and out["to_read"][0]["ungrounded"] == ["24"]


def test_planner_eval_separates_wrong_from_not_measured(fake):
    plan = {"agents": ["fraud"], "days": 30, "wallet": "any", "instructions": {}, "rationale": "", "out_of_scope": False}
    fake(Fake(lambda r: RuntimeError("529") if "Visa" in r["messages"][0]["content"] else plan))
    out = run(planner_eval.main(True, None, 100))
    s = out["summary"]
    assert sum(x["n"] + x["not_measured"] for x in s.values()) == len(planner_eval.CASES)
    assert s["answerable"]["not_measured"] == 1 and s["unanswerable"]["passed"] == 0
