"""Phase 4e agent review: new specialists, routing, execution topology, control gates, termination, failure
handling, event persistence and replay. Financial figures are recomputed independently from Silver with pandas."""
from __future__ import annotations

import asyncio
import json
from datetime import timedelta

import duckdb
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from finagent import analytics
from finagent.agents import specialists
from finagent.agents.investigator import Budget, investigate
from finagent.agents.orchestrator import ALL_AGENTS, finalize_plan, run_question, standin_plan, topology
from finagent.config import SETTINGS
from finagent.data.store import get_store
from finagent.events import Emitter
from finagent.quality.checks import data_quality, policy_review
from finagent.security.audit import AuditLog
from finagent.security.gateway import AGENT_POLICY, PolicyViolation, RunScope, ToolGateway, tables_for
from finagent.security.identity import issue_token


def run(c):
    return asyncio.run(c)


@pytest.fixture(scope="module")
def silver():
    c = duckdb.connect(str(SETTINGS.local_db_path), read_only=True)
    t = c.execute("SELECT txn_id, txn_ts, merchant_id, network, processor_id, status, decline_code FROM transactions").df()
    f = c.execute("SELECT txn_id, merchant_fee_minor, interchange_minor, network_fee_minor, processor_fee_minor "
                  "FROM processing_fees").df()
    c.close()
    t["hour"] = pd.to_datetime(t["txn_ts"]).dt.floor("h")
    return t.merge(f, on="txn_id", how="left").fillna({"merchant_fee_minor": 0, "interchange_minor": 0,
                                                       "network_fee_minor": 0, "processor_fee_minor": 0})


@pytest.fixture(scope="module")
def anchor():
    return run(analytics.now())


def call(agent, tool, args, anchor, tmp_path=None):
    gw = ToolGateway(get_store(), audit=AuditLog((tmp_path or __import__("pathlib").Path("/tmp")) / "arch_audit.jsonl"))
    tok = issue_token(agent, "r-arch", AGENT_POLICY[agent]["tools"])
    return run(gw.invoke(tok.raw, tool, args, RunScope("r-arch", "tester", {}, anchor)))


def window(df, anchor, days, prior=False):
    cur = anchor - timedelta(days=days)
    if prior:
        return df[(df.hour >= anchor - timedelta(days=2 * days)) & (df.hour < cur)]
    return df[df.hour >= cur]


# ------------------------------------------------------------------------------------ independent recomputation
@pytest.mark.parametrize("days", [7, 30])
def test_revenue_summary_matches_pandas(silver, anchor, days):
    out = call("revenue", "revenue_summary", {"days": days}, anchor)
    for key, prior in (("current", False), ("baseline_window", True)):
        w = window(silver, anchor, days, prior)
        rev = int(w.merchant_fee_minor.sum())
        cost = int((w.interchange_minor + w.network_fee_minor + w.processor_fee_minor).sum())
        approved = w[w.status == "approved"]
        assert out[key]["txns"] == len(w)
        assert out[key]["revenue_usd"] == round(rev / 100, 2)
        assert out[key]["net_revenue_usd"] == round((rev - cost) / 100, 2)
        assert out[key]["net_margin_rate"] == round((rev - cost) / rev, 4)
        assert out[key]["approval_rate"] == round(len(approved) / len(w), 4)


def test_merchant_profitability_matches_pandas(silver, anchor):
    out = call("revenue", "merchant_profitability", {"days": 30, "limit": 5}, anchor)
    w = window(silver, anchor, 30)
    g = w.assign(net=w.merchant_fee_minor - w.interchange_minor - w.network_fee_minor - w.processor_fee_minor) \
        .groupby("merchant_id").agg(net=("net", "sum"), txns=("txn_id", "count"), rev=("merchant_fee_minor", "sum")).reset_index()
    top = g.sort_values(["net", "merchant_id"], ascending=[False, True]).head(5)
    assert [x["merchant_id"] for x in out["top_by_net_revenue"]] == list(top.merchant_id)
    assert out["merchants_in_window"] == len(g) and out["negative_margin_merchants"] == int((g.net < 0).sum())
    low = g[(g.txns >= 50) & (g.rev > 0)].assign(m=lambda d: d.net / d.rev).sort_values(["m", "merchant_id"]).head(5)
    assert [x["merchant_id"] for x in out["lowest_margin"]] == list(low.merchant_id)
    assert out["net_revenue_usd"] == round(g.net.sum() / 100, 2)


def test_network_and_processor_rates_match_pandas(silver, anchor):
    net = call("network", "network_performance", {"days": 7}, anchor)
    proc = call("network", "processor_performance", {"days": 7}, anchor)
    cur, base = window(silver, anchor, 7), window(silver, anchor, 7, prior=True)
    for x in net["networks"]:
        c, b = cur[cur.network == x["network"]], base[base.network == x["network"]]
        assert x["txns"] == len(c)
        assert x["approval_rate"] == round((c.status == "approved").mean(), 4)
        assert x["approval_change_pp"] == round(100 * (round((c.status == "approved").mean(), 4)
                                                       - round((b.status == "approved").mean(), 4)), 2)
    for x in proc["processors"]:
        c = cur[cur.processor_id == x["processor_id"]]
        assert x["decline_96_rate"] == round((c.decline_code == "96").mean(), 4)
    # the planted PRC02 outage inside the last 7 days is the largest processor drop
    assert proc["largest_approval_drop"] == "PRC02"


# ------------------------------------------------------------------------------------ least privilege
def test_new_agents_are_least_privilege(anchor):
    assert set(tables_for("revenue")) == {"gold_txn_hourly", "merchants"}
    assert "chargebacks" not in tables_for("network") and "transactions" not in tables_for("network")
    for agent, tool, args in (("transactions", "revenue_summary", {"days": 7}),
                              ("revenue", "network_performance", {"days": 7}),
                              ("network", "merchant_profitability", {"days": 7, "limit": 5}),
                              ("fraud", "processor_performance", {"days": 7})):
        with pytest.raises(PolicyViolation):
            call(agent, tool, args, anchor)


def test_new_tools_reject_bad_arguments(anchor):
    with pytest.raises(ValueError):
        call("revenue", "merchant_profitability", {"days": 30, "limit": 1000}, anchor)
    with pytest.raises(ValueError):
        call("network", "network_performance", {"days": 3}, anchor)


# ------------------------------------------------------------------------------------ routing
@pytest.mark.parametrize("q,exp", [
    ("Show transaction volume and top merchants", ["transactions"]),
    ("How is fraud performing?", ["fraud"]),
    ("Are there settlement reconciliation breaks?", ["settlement"]),
    ("How are Visa and Mastercard performing?", ["network"]),
    ("Which merchants are least profitable?", ["revenue"]),
    ("Why did the approval rate drop on 2026-12-14?", ["investigator"]),
    ("How do fraud and chargebacks connect?", ["fraud", "chargeback", "data_analysis"]),
])
def test_router_selects_minimum_agents(q, exp):
    assert finalize_plan(standin_plan(q))["agents"] == exp


def test_plan_rules_are_enforced_in_code_whatever_the_planner_says():
    # e.g. an LLM plan that over-selects for a wallet-scoped question
    llm_plan = {"agents": ["settlement", "network", "fraud", "data_analysis", "transactions", "investigator"],
                "days": 7, "wallet": "apple_pay", "instructions": {}, "rationale": "llm"}
    p = finalize_plan(llm_plan)
    assert p["agents"] == ["fraud", "investigator"]
    assert "not attributable to a wallet" in p["skipped"]["settlement"]
    assert "needs both fraud and chargeback" in p["skipped"]["data_analysis"]
    assert "superseded by the recursive investigator" in p["skipped"]["transactions"]
    assert set(p["agents"]) | set(p["skipped"]) == set(ALL_AGENTS)  # every agent is either run or skipped with a reason


def test_topology_edges_are_real_dependencies():
    p = finalize_plan(standin_plan("Full business health report for the last 30 days"))
    nodes = {n["id"]: n for n in topology(p)["nodes"]}
    assert nodes["data_analysis"]["deps"] == ["fraud", "chargeback"]
    assert set(nodes["report"]["deps"]) == {"transactions", "settlement", "compliance", "network", "revenue", "graph", "data_analysis"}
    assert nodes["judge"]["deps"] == ["report", "rubric"] and nodes["investigator"]["skipped"]


def test_execution_order_respects_dependencies_and_skips_never_run():
    em = Emitter("arch-order")
    out = run(run_question("Full business health report for the last 30 days", em))
    seq = [(e["node"], e["status"]) for e in em.log if e["kind"] == "node"]
    first_running = {n: i for i, (n, s) in reversed(list(enumerate(seq))) if s == "running"}
    last_done = {n: i for i, (n, s) in enumerate(seq) if s in ("done", "needs_review", "error")}
    for n in out["topology"]["nodes"]:
        if n.get("skipped"):
            assert n["id"] not in first_running, f"skipped node {n['id']} ran"
            continue
        for d in n["deps"]:
            if n["id"] in first_running and d in last_done:
                assert last_done[d] < first_running[n["id"]] or d in ("user", "orchestrator"), (d, n["id"])
    assert out["data_quality"]["status"] == "pass" and out["status"] == "completed"
    assert out["rubric"]["summary"]["grounded_numbers"] == 1.0


# ------------------------------------------------------------------------------------ failure / review states
def test_failed_specialist_is_partial_not_fatal(monkeypatch):
    async def boom(task, rt):
        raise ValueError("warehouse returned malformed rows")
    monkeypatch.setattr(specialists.SPECIALISTS["network"], "run", boom)
    em = Emitter("arch-fail")
    out = run(run_question("How are Visa and Mastercard performing and what is our revenue?", em))
    assert out["status"] == "partial"
    states = {e["node"]: e["status"] for e in em.log if e["kind"] == "node"}
    assert states["network"] == "error" and states["revenue"] == "done" and states["report"] == "done"
    assert "Partial result: network did not complete" in out["answer"]


def test_policy_review_states():
    clean = policy_review("Approval rate 93.08%. Caveat: synthetic data.", {})
    assert clean["status"] == "pass"
    assert policy_review("We have blocked merchant M0001. Synthetic.", {})["status"] == "fail"
    assert policy_review("Card 4111111111111111 failed. Synthetic.", {})["status"] == "fail"
    assert policy_review("Route the sender to the compliance officer for SAR review. Synthetic.", {})["status"] == "needs_review"
    assert policy_review("Metrics for TabaPay. Synthetic.", {})["status"] == "fail"
    assert policy_review("ok. synthetic", {"fraud": {"x": {"no": "evidence"}}})["status"] == "fail"


def test_data_quality_gate_passes_and_reconciles(anchor):
    dq = run(data_quality(anchor, 7))
    assert dq["status"] == "pass" and dq["query_ids"]
    assert {c["check"] for c in dq["checks"]} >= {"freshness", "silver_gold_reconciliation", "completeness", "amount_integrity"}


# ------------------------------------------------------------------------------------ recursion termination
def test_investigator_terminates_within_budget_and_every_hypothesis_resolves():
    em = Emitter("arch-inv")
    out = run(investigate("why", day="2026-12-14", emitter=em))
    hyps = [e for e in em.log if e["kind"] == "hypothesis"]
    last = {}
    for h in hyps:
        last[h["id"]] = h
    assert hyps and all(h["verdict"] != "testing" for h in last.values())
    assert max(h["depth"] for h in hyps) <= out["budget"]["max_depth"]
    assert out["tool_calls"] <= out["budget"]["max_tool_calls"]
    parents = {h["id"] for h in hyps} | {None}
    assert all(h["parent"] in parents for h in hyps)  # the tree is connected

    em2 = Emitter("arch-inv2")
    tight = run(investigate("why", day="2026-12-14", emitter=em2, budget=Budget(max_tool_calls=3)))
    assert tight["tool_calls"] <= 3 and "budget" in tight["stop_reason"]


# ------------------------------------------------------------------------------------ durable events + replay
def test_events_are_persisted_and_replayable():
    from app.main import app
    with TestClient(app) as c:
        r = c.post("/api/ask", json={"question": "How is fraud performing?", "pattern": "orchestrator"})
        live = [json.loads(l[6:]) for l in r.text.splitlines() if l.startswith("data: ")]
        rid = live[0]["run_id"]
        rec = c.get(f"/api/runs/{rid}/events").json()
        assert rec["recorded"] is True and len(rec["events"]) == len(live)
        assert [e["seq"] for e in rec["events"]] == list(range(len(live)))
        cited = live[-1]["evidence"]  # the published answer names the queries and period behind every specialist
        assert {e["agent"] for e in cited} == set(live[-1]["agents"])
        assert all(e["query_ids"] and e["window"]["start"] for e in cited)
        kinds = {e["kind"] for e in rec["events"]}
        assert {"topology", "plan", "node", "tool_call", "final"} <= kinds
        assert c.get("/api/runs/not-a-run/events").status_code == 422
        assert c.get("/api/runs/000000000000/events").status_code == 404
