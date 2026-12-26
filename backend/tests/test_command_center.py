"""Phase 4: commercial model, Command Center analytics, impact-ranked alerts, briefing, live simulator, /api/v1."""
from __future__ import annotations

import asyncio
from datetime import timedelta

import duckdb
import pytest
from fastapi.testclient import TestClient

from finagent import analytics
from finagent.agents.monitor import Monitor
from finagent.alerts import RECURSIVE_RULES, investigation_request, list_alerts, severity
from finagent.config import SETTINGS
from finagent.security.gateway import AGENT_POLICY, PolicyViolation, RunScope, ToolGateway
from finagent.security.identity import issue_token
from finagent.summary import structure

DB = SETTINGS.local_db_path
REAL_NAMES = ["dave", "tabapay", "pathward", "branch", "chime", "venmo", "paypal", "cash app", "visa direct", "mastercard move"]


def run(c):
    return asyncio.run(c)


@pytest.fixture(scope="module")
def con():
    c = duckdb.connect(str(DB), read_only=True)
    yield c
    c.close()


def _ops(mid="ops"):
    m = Monitor(mid)
    m.reset()
    run(m.init(lookback_days=14))
    run(m.run_until())
    return m


# ------------------------------------------------------------------------------------------------ commercial model
def test_top10_clients_are_fictional_and_diverse(con):
    rows = con.execute("SELECT merchant_id, merchant_name, archetype FROM merchants WHERE client_tier = 'top10'").fetchall()
    assert len(rows) == 10
    per_arch = {}
    for _, name, arch in rows:
        per_arch[arch] = per_arch.get(arch, 0) + 1
        assert not any(r in name.lower() for r in REAL_NAMES), name
    assert max(per_arch.values()) <= 2


def test_networks_processors_sponsor_banks_are_distinct(con):
    nets = {r[0] for r in con.execute("SELECT network_id FROM networks").fetchall()}
    assert {"visa", "mastercard", "amex", "discover"} <= nets
    roles = dict(con.execute("SELECT network_id, network_role FROM networks").fetchall())
    assert roles["visa"] == roles["mastercard"] == "primary"
    banks = {r[0] for r in con.execute("SELECT sponsor_bank_id FROM sponsor_banks").fetchall()}
    procs = {r[0] for r in con.execute("SELECT DISTINCT processor_id FROM transactions").fetchall()}
    assert banks and procs and not (banks & procs) and not (banks & nets) and not (procs & nets)
    # every merchant is attached to a sponsor bank; Amex cards never carry fast-funds push eligibility
    assert con.execute("SELECT COUNT(*) FROM merchants WHERE sponsor_bank_id IS NULL").fetchall()[0][0] == 0


def test_merchant_fee_recomputes_from_pricing(con):
    bad = con.execute("""
        SELECT COUNT(*) FROM processing_fees f JOIN transactions t USING (txn_id) JOIN merchants m USING (merchant_id)
        WHERE t.status = 'approved' AND t.txn_type = 'push_to_card' AND f.merchant_fee_minor <>
              m.push_fee_minor + (t.amount_minor * m.push_fee_bps) // 10000""").fetchall()[0][0]
    total = con.execute("""SELECT COUNT(*) FROM processing_fees f JOIN transactions t USING (txn_id)
                           WHERE t.status = 'approved' AND t.txn_type = 'push_to_card'""").fetchall()[0][0]
    assert total > 1000 and bad == 0


def test_targets_are_labelled_demo_targets(con):
    labels = {r[0] for r in con.execute("SELECT DISTINCT label FROM business_targets").fetchall()}
    assert labels == {"demo target"}


# ------------------------------------------------------------------------------------------------ analytics
def test_overview_approval_rate_matches_silver(con):
    ov = run(analytics.overview("7d"))
    end = analytics.datetime.fromisoformat(ov["as_of"])
    start = end - timedelta(days=7)
    # gold is hourly: an hour belongs to the current window when its start is within the last 7 days
    n, ok = con.execute("SELECT COUNT(*), SUM(CASE WHEN status = 'approved' THEN 1 ELSE 0 END) FROM transactions "
                        "WHERE date_trunc('hour', txn_ts) > ? AND date_trunc('hour', txn_ts) < ?", [start, end]).fetchall()[0]
    k = {x["key"]: x for x in ov["kpis"]}
    assert k["txns"]["value"] == n
    assert abs(k["approval_rate"]["value"] - ok / n) < 1e-9
    assert 0 <= ov["health_score"] <= 100 and ov["evidence"]


def test_network_view_splits_by_category_and_reports_availability():
    nw = run(analytics.networks("7d"))
    by = {n["network"]: n for n in nw["networks"]}
    assert {"visa", "mastercard", "amex", "discover"} <= set(by)
    assert by["visa"]["txns"] > by["amex"]["txns"]
    assert all("availability" in n for n in nw["networks"])
    assert any(n.get("categories") for n in nw["networks"])


def test_merchant_names_are_sanitised_in_dashboards():
    top = run(analytics.merchants("7d"))["merchants"]
    assert len(top) == 10
    for m in top:
        assert "ignore" not in m["merchant_name"].lower() and "instruction" not in m["merchant_name"].lower()


# ------------------------------------------------------------------------------------------------ alerts
def test_severity_bands():
    dv = 1_000_000
    assert severity(25_000, 0, dv) == "critical"     # 2.5% of a day's value
    assert severity(0, 600, dv) == "critical"        # 600 customers
    assert severity(6_000, 0, dv) == "high"
    assert severity(600, 0, dv) == "medium"
    assert severity(10, 1, dv) == "low"


def test_alerts_are_impact_ranked_with_owner_and_action():
    al = run(list_alerts(_ops()))
    a10 = next(a for a in al["alerts"] if a["rule"] == "processor_decline_96_spike" and a["entity"] == "PRC02")
    assert a10["severity"] in ("critical", "high") and a10["impact"]["impact_minor"] > 0
    assert a10["owner_team"] and a10["recommended_action"] and a10["requires_human_approval"] is True
    assert a10["root_cause"]["status"] == "hypothesis" and a10["root_cause"]["evidence"]
    pr = [(a["active"], a["priority"]) for a in al["alerts"]]
    assert pr == sorted(pr, key=lambda x: (-x[0], -x[1]))


def test_alert_status_workflow_is_audited_and_validated():
    m = _ops("t-status")
    key = m.alerts()[0]["dedup_key"]
    assert m.set_status(key, "investigating", "tester")["to"] == "investigating"
    with pytest.raises(ValueError):
        m.set_status(key, "investigating", "tester")
    m.set_status(key, "mitigated", "tester", "failover done")
    m.set_status(key, "resolved", "tester")
    with pytest.raises(KeyError):
        m.set_status("nope", "resolved", "tester")
    recs = m.audit.tail(10)
    assert any(r.get("event") == "monitor_alert_status" or r.get("kind") == "monitor_alert_status" or
               "monitor_alert_status" in str(r) for r in recs)


def test_investigation_routing_by_alert_type():
    base = {"started": "2026-12-14T10:00:00", "headline": "h", "entity_name": "X", "entity_type": "merchant"}
    assert investigation_request({**base, "rule": "processor_decline_96_spike"}, "recursive")["pattern"] == "investigator"
    assert investigation_request({**base, "rule": "chargeback_spike"}, "recursive")["pattern"] == "orchestrator"
    assert investigation_request({**base, "rule": "approval_drop"}, "multi")["pattern"] == "orchestrator"
    assert "approval_drop" in RECURSIVE_RULES and "chargeback_spike" not in RECURSIVE_RULES


def test_business_signals_is_monitor_only(tmp_path):
    from finagent.data.store import get_store
    from finagent.security.audit import AuditLog
    gw = ToolGateway(get_store(), audit=AuditLog(tmp_path / "a.jsonl"))
    anchor = run(analytics.now())
    scope = RunScope("r-bs", "tester", {}, anchor)
    owners = [k for k, v in AGENT_POLICY.items() if "business_signals" in v["tools"]]
    assert owners == ["monitor"]
    tok = issue_token("transaction_intel", "r-bs", AGENT_POLICY["transaction_intel"]["tools"])
    with pytest.raises(PolicyViolation):
        run(gw.invoke(tok.raw, "business_signals", {"day": "2026-12-14"}, scope))


# ------------------------------------------------------------------------------------------------ briefing + summaries
def test_briefing_has_risks_positives_actions_and_follow_ups():
    from finagent.briefing import daily_briefing
    b = run(daily_briefing(_ops()))
    assert b["simulated"] is True and b["headline_mode"] == "template"
    assert b["headline"].startswith("Business is") and b["top_risks"]
    assert all(r["owner"] for r in b["top_risks"]) and b["leadership_actions"]
    assert b["follow_ups"] and all(f["pattern"] in ("single", "orchestrator", "investigator") for f in b["follow_ups"])


def test_structured_summary_parses_agent_answer():
    ans = ("Bottom line: fraud review.\n- [transactions] 1,016 transactions (Apple Pay, last 7d), approval rate 85.24%, "
           "approved volume $116,404.37.\n- [transactions] No incident record matches, so this is a hypothesis.\n"
           "- [transactions] Corroborating evidence: incident INC-2041 on PRC02.\nRecommended actions:\n- Do X.\n"
           "Caveat: synthetic data.")
    s = structure(ans)
    assert s["headline"] == "fraud review."
    assert {k["key"]: k["value"] for k in s["kpis"]} == {"txns": "1,016", "approval_rate": "85.24%", "approved_value": "$116,404.37"}
    assert s["key_findings"][0]["confidence"] == "corroborated" and s["key_findings"][1]["confidence"] == "hypothesis"
    assert s["actions"] == ["Do X."] and s["caveats"] == ["synthetic data."]
    neg = structure("- Not corroborated: no incident record matches processor PRC03.")
    assert neg["findings"][0]["confidence"] == "hypothesis"


CLAUDE_ANSWER = """**Bottom line:** The model misses account takeover on new Apple Pay cards.

- **Critical blind spot:** All 175 cases were missed. [fraud]
- **Disputes rose** with fraud. [fraud, chargeback]
* [settlement] Funding is on time.

**Recommended actions:**
- Add step-up verification for new cards.
- Request a breakdown over time.

**Caveat:** These figures are synthetic demo data."""


@pytest.mark.parametrize("answer", [
    CLAUDE_ANSWER, CLAUDE_ANSWER.replace("**Recommended actions:**", "## Recommended actions"),
    CLAUDE_ANSWER.replace(":**", "**:"), CLAUDE_ANSWER.replace("**", "")], ids=["bold", "heading", "colon outside", "plain"])
def test_structure_reads_claudes_markdown(answer):
    """Regression: bold headings were not recognised, so recommendations were listed as measured findings."""
    s = structure(answer)
    assert s["headline"] == "The model misses account takeover on new Apple Pay cards."
    assert s["actions"] == ["Add step-up verification for new cards.", "Request a breakdown over time."]
    assert s["caveats"] == ["These figures are synthetic demo data."] and s["notes"] == []
    assert [(f["agent"], f["text"]) for f in s["findings"]] == [
        ("fraud", "Critical blind spot: All 175 cases were missed."),
        ("agent", "Disputes rose with fraud. [fraud, chargeback]"), ("settlement", "Funding is on time.")]


def test_final_event_carries_summary():
    from finagent.agents.single import run_single
    from finagent.events import Emitter
    em = Emitter("t-sum")
    run(run_single("Why did our card approval rate drop this week?", em))
    final = next(e for e in em.log if e["kind"] == "final")
    assert final["summary"]["headline"] and final["summary"]["key_findings"]


# ------------------------------------------------------------------------------------------------ live simulator
def test_live_simulator_scenario_lands_in_gold_and_is_isolated(tmp_path):
    from finagent.agents import orchestrator
    from finagent.data import store as store_mod
    from finagent.data.live import LiveEngine, prepare_live_db
    from finagent.data.store import LocalDuckDBStore

    old_store, old_anchor = store_mod._store, orchestrator._ANCHOR
    path = prepare_live_db(DB, tmp_path / "live")
    st = LocalDuckDBStore(str(path), writable=True)
    store_mod.set_store(st)
    try:
        eng = LiveEngine(st)
        start = eng.state.sim_now
        eng.state.step_minutes = 60
        eng.add_scenario("processor_outage", "PRC03", hours=2)
        r1 = run(eng.tick())
        r2 = run(eng.tick())
        assert r1["txns"] > 0 and r2["window"][1] == (start + timedelta(hours=2)).isoformat()
        rows = run(st.query("SELECT SUM(declines_96) AS d96, SUM(txns) AS n FROM gold_txn_hourly "
                            "WHERE processor_id = 'PRC03' AND hour >= CAST(:s AS TIMESTAMP)", {"s": str(start)}, 10))
        assert rows[0]["n"] > 0 and rows[0]["d96"] > 0
        new = run(st.query("SELECT COUNT(*) AS n FROM transactions WHERE txn_id LIKE 'L%'", {}, 1))[0]["n"]
        assert new == eng.state.txns_ingested
        with pytest.raises(Exception):  # the agent query path stays read-only even on the writable live store
            run(st.query("DELETE FROM transactions", {}, 1))
    finally:
        store_mod.set_store(old_store)
        orchestrator._ANCHOR = old_anchor
    base = duckdb.connect(str(DB), read_only=True)  # the base dataset is never modified
    assert base.execute("SELECT COUNT(*) FROM transactions WHERE txn_id LIKE 'L%'").fetchall()[0][0] == 0
    base.close()


# ------------------------------------------------------------------------------------------------ API
def test_v1_api_endpoints_and_labels():
    from app import api_v1
    from app.main import app
    run(api_v1._catch_up())
    c = TestClient(app)
    for u in ["/api/v1/overview", "/api/v1/networks", "/api/v1/merchants", "/api/v1/fraud", "/api/v1/settlement",
              "/api/v1/live", "/api/v1/alerts", "/api/v1/trend?metric=net_margin_rate"]:
        r = c.get(u)
        assert r.status_code == 200, u
        assert r.json()["simulated"] is True and "SYNTHETIC" in r.json()["data_label"]
    assert c.get("/api/v1/briefing").json()["simulated"] is True
    mc = c.get("/api/v1/market-context").json()
    assert "No metrics" in mc["note"]
    assert c.get("/api/v1/merchants/X'1").status_code in (404, 422)
    assert c.get("/api/v1/trend?metric=secret_col").status_code == 422
    assert c.get("/api/v1/overview?period=1y").status_code == 422
    assert c.post("/api/v1/live/start", json={}).status_code == 409      # simulator off in batch mode
    a = c.get("/api/v1/alerts").json()["alerts"][0]
    inv = c.get(f"/api/v1/alerts/{a['id']}/investigation?mode=multi").json()
    assert inv["pattern"] == "orchestrator" and inv["alert_id"] == a["id"]
    assert c.post(f"/api/v1/alerts/{a['id']}/status", json={"status": "investigating"}).status_code == 200
    assert c.post(f"/api/v1/alerts/{a['id']}/status", json={"status": "deleted"}).status_code == 422
    assert c.get("/api/v1/governance").json()["agent_policy"]["monitor"]["tools"] == ["window_kpis", "business_signals"]
