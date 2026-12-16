"""Phase 1 acceptance: data model, data quality, idempotency, late events, and verified financial calculations.

Verified calculations: every governed row-level metric is computed twice, once by the SQL the agents' tools run
(DuckDB over silver) and once independently in pandas from the generator's in-memory frames. They must agree
exactly. PRD acceptance: 100% pass on deterministic financial calculation tests.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path

import duckdb
import pandas as pd
import pytest

os.environ.setdefault("FINAGENT_LLM", "standin")
os.environ.setdefault("FINAGENT_TRACING", "0")

from finagent.config import SETTINGS  # noqa: E402
from finagent.data.generate import ANCHOR, generate  # noqa: E402
from finagent.data.medallion import SCHEMA, build_local  # noqa: E402
from finagent.data.metrics import CATALOG, ROW_METRICS, ratio_sql  # noqa: E402

DB = Path(SETTINGS.local_db_path)
GT = json.loads((DB.parent / "ground_truth.json").read_text())
ROWS = GT["rows"]["transactions"] if "rows" in GT else 100_000


@pytest.fixture(scope="module")
def con():
    c = duckdb.connect(str(DB), read_only=True)
    yield c
    c.close()


@pytest.fixture(scope="module")
def raw():
    return generate(ROWS, 7)  # same seed as the built database


def q1(con, sql, *params):
    return con.execute(sql, list(params)).fetchall()[0][0]


# ------------------------------------------------------------------ data model + DQ
def test_prd_tables_exist(con):
    have = {r[0] for r in con.execute("SELECT table_name FROM duckdb_tables()").fetchall()}
    prd = {"transactions", "authorization_events", "merchants", "processors", "networks", "refunds", "processing_fees",
           "fraud_events", "fraud_alerts", "chargebacks", "dispute_events", "settlements", "reconciliation_records",
           "system_incidents", "agent_runs", "agent_findings", "evaluation_results"}
    assert prd <= have, prd - have
    assert {f"bronze_{t}" for t in SCHEMA} <= have
    assert q1(con, "SELECT COUNT(*) FROM merchants") == 500
    assert q1(con, "SELECT COUNT(*) FROM transactions") == ROWS


def test_all_dq_checks_pass(con):
    failed = con.execute('SELECT "check", violations FROM dq_results WHERE NOT passed').fetchall()
    assert failed == []


def test_money_is_integer_minor_units(con):
    types = dict(con.execute("SELECT column_name, data_type FROM information_schema.columns "
                             "WHERE table_name IN ('transactions','chargebacks','settlements','refunds','processing_fees',"
                             "'reconciliation_records') AND column_name LIKE '%minor'").fetchall())
    assert types and set(types.values()) == {"BIGINT"}


def test_no_pan_or_cvv_anywhere(con):
    cols = [c for c, *_ in SCHEMA["cards"]]
    assert "cvv" not in cols and "pan" not in cols
    assert q1(con, "SELECT COUNT(*) FROM cards WHERE length(bin6) <> 6 OR length(last4) <> 4 OR card_token NOT LIKE 'tok_%'") == 0
    from finagent.security.guardrails import redact
    payloads = [r[0] for r in con.execute("SELECT payload FROM bronze_transactions USING SAMPLE 20000 ROWS").fetchall()]
    stripped = [re.sub(r"tok_[0-9a-f]+", "tok", p) for p in payloads]  # tokens are opaque ids, not card numbers
    assert sum(redact(p)[1] for p in stripped) == 0  # no Luhn-valid 13-19 digit sequences anywhere


# ------------------------------------------------------------------ idempotency + late events
def test_duplicate_deliveries_are_absorbed(con):
    bronze = q1(con, "SELECT COUNT(*) FROM bronze_authorization_events")
    silver = q1(con, "SELECT COUNT(*) FROM authorization_events")
    assert bronze - silver == GT["duplicate_auth_events_replayed"] > 0
    assert silver == GT["authorization_events_silver_rows"]
    assert q1(con, "SELECT COUNT(*) - COUNT(DISTINCT event_id) FROM authorization_events") == 0


def test_rebuild_is_deterministic_and_idempotent(tmp_path):
    raw = generate(5_000, 11)
    a = build_local(raw, tmp_path / "a.duckdb")
    b = build_local(generate(5_000, 11), tmp_path / "b.duckdb")
    assert a["tables"] == b["tables"] and all(d["passed"] for d in a["dq"])
    ca, cb = duckdb.connect(str(tmp_path / "a.duckdb")), duckdb.connect(str(tmp_path / "b.duckdb"))
    h = "SELECT SUM(hash(txn_id || amount_minor || status)) FROM transactions"
    assert ca.execute(h).fetchone() == cb.execute(h).fetchone()


def test_late_events_are_visible_not_lost(con):
    late = q1(con, "SELECT COUNT(*) FROM authorization_events WHERE ingested_at > event_ts + INTERVAL 24 HOUR")
    assert late == GT["late_auth_events"] > 0


# ------------------------------------------------------------------ verified calculations
def _pandas_metric(t: pd.DataFrame, name: str) -> float | None:
    card = t.network != "bank_rail"
    approved = t.status == "approved"
    defs = {
        "approval_rate": (approved, pd.Series(True, index=t.index)),
        "card_approval_rate": (approved, card),
        "decline_91_rate": (t.decline_code == "91", pd.Series(True, index=t.index)),
        "decline_96_rate": (t.decline_code == "96", card),
        "fraud_rate": (t.is_fraud, pd.Series(True, index=t.index)),
        "missed_fraud_rate": (t.is_fraud & ~t.model_flagged, pd.Series(True, index=t.index)),
        "fraud_model_recall": (t.model_flagged, t.is_fraud),
    }
    num, elig = defs[name]
    d = int(elig.sum())
    return None if d == 0 else int((num & elig).sum()) / d


@pytest.mark.parametrize("metric", sorted(ROW_METRICS))
@pytest.mark.parametrize("days", [1, 7, 30, 90])
def test_metric_sql_matches_independent_pandas(con, raw, metric, days):
    start = ANCHOR - timedelta(days=days)
    sql = f"SELECT {ratio_sql(ROW_METRICS[metric])} FROM transactions t WHERE t.txn_ts >= ?"
    got = q1(con, sql, start)
    t = raw.tables["transactions"]
    exp = _pandas_metric(t[t.txn_ts >= pd.Timestamp(start)], metric)
    assert (got is None and exp is None) or got == pytest.approx(exp, abs=1e-12)


def test_every_catalog_metric_is_fully_defined():
    for m in CATALOG.values():
        assert all([m.numerator, m.denominator, m.eligibility, m.window, m.unit, m.source]), m.name


def test_gold_volume_reconciles_to_silver_and_raw(con, raw):
    gold = q1(con, "SELECT SUM(approved_minor) FROM gold_daily_kpis")
    silver = q1(con, "SELECT SUM(amount_minor) FROM transactions WHERE status = 'approved'")
    t = raw.tables["transactions"]
    assert gold == silver == int(t.loc[t.status == "approved", "amount_minor"].sum())


def test_settlement_break_is_exact_to_the_cent(con, raw):
    brk = q1(con, "SELECT SUM(break_minor) FROM reconciliation_records WHERE merchant_id = ?", GT["short_pay_merchant_id"])
    st = raw.tables["settlements"]
    exp = int((st.expected_minor - st.settled_minor)[st.merchant_id == GT["short_pay_merchant_id"]].sum())
    assert brk == exp > 0
    assert round(brk / 100, 2) == GT["short_pay_break_usd"]
    assert q1(con, "SELECT COUNT(*) FROM reconciliation_records WHERE recon_status = 'break' AND merchant_id <> ?",
              GT["short_pay_merchant_id"]) == 0


def test_fee_schedule_is_deterministic(con):
    bad = q1(con, """SELECT COUNT(*) FROM processing_fees f JOIN transactions t ON f.txn_id = t.txn_id
                     WHERE f.processor_fee_minor <> t.amount_minor * 10 // 10000 + 5""")
    assert bad == 0


def test_processor_outage_ground_truth(con):
    day = GT["processor_outage_date"]
    rows = con.execute(f"""SELECT t.processor_id, {ratio_sql(ROW_METRICS['card_approval_rate'])} AS ar
                           FROM transactions t WHERE CAST(t.txn_ts AS DATE) = ? GROUP BY 1 ORDER BY ar""", [day]).fetchall()
    assert rows[0][0] == GT["outage_processor"]
    ar = q1(con, f"SELECT {ratio_sql(ROW_METRICS['card_approval_rate'])} FROM transactions t WHERE CAST(t.txn_ts AS DATE) = ?", day)
    assert round(ar, 4) == GT["card_approval_rate_outage_day"]
    inc = con.execute("SELECT incident_id FROM system_incidents WHERE processor_id = ? AND CAST(start_ts AS DATE) = ?",
                      [GT["outage_processor"], day]).fetchall()
    assert inc == [(GT["outage_incident_id"],)]


def test_anomaly_labels_are_not_reachable_by_any_tool():
    from finagent.security.gateway import AGENT_POLICY, tables_for
    assert all("anomaly_labels" not in tables_for(a) for a in AGENT_POLICY)
    assert re.fullmatch(r"A\d+", "A12")
