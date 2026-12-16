"""Bronze -> silver -> gold build. One set of SQL runs on DuckDB (local mode) and Databricks SQL (Delta / UC).

bronze_<table>  raw JSON payloads as landed (append-only, ingest metadata, never read by agents)
<table>         silver: typed, de-duplicated, conformed (agents read these through templated tools)
gold_*          business aggregates for fast KPI tools, the monitor and the investigator
dq_results      data-quality expectations recorded on every build
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np
import pandas as pd

# Silver schema = the data contract. DATA_MODEL.md is generated from this.
SCHEMA: dict[str, list[tuple[str, str, str]]] = {
    "merchants": [("merchant_id", "STRING", "PK"), ("merchant_name", "STRING", "display name (untrusted text)"),
                  ("segment", "STRING", "business segment"), ("mcc", "STRING", "merchant category code"),
                  ("country", "STRING", "ISO country"), ("risk_tier", "STRING", "low/medium/high"),
                  ("onboarded_at", "DATE", "onboarding date"), ("sponsor_bank_id", "STRING", "FK sponsor_banks"),
                  ("archetype", "STRING", "business archetype label"), ("push_fee_minor", "BIGINT", "fixed price per push / A2A (cents)"),
                  ("push_fee_bps", "BIGINT", "price per push / A2A (basis points)"),
                  ("pull_fee_bps", "BIGINT", "price on pulls / purchases (basis points)"),
                  ("pull_fee_fixed_minor", "BIGINT", "fixed price on pulls / purchases (cents)"),
                  ("pricing_plan", "STRING", "enterprise/growth/standard"), ("client_tier", "STRING", "top10/standard")],
    "cards": [("card_token", "STRING", "PK, network token (never a PAN)"), ("bin6", "STRING", "issuer BIN"),
              ("last4", "STRING", "last 4 digits"), ("network", "STRING", "visa/mastercard/amex/discover"),
              ("card_type", "STRING", "card category: debit/credit/prepaid/commercial"), ("issuer_id", "STRING", "issuer key"),
              ("issuer_name", "STRING", "issuer display name"), ("fast_funds", "BOOLEAN", "real-time push eligible")],
    "transactions": [("txn_id", "STRING", "PK"), ("txn_ts", "TIMESTAMP", "authorisation time (UTC)"),
                     ("merchant_id", "STRING", "FK merchants"), ("card_token", "STRING", "FK cards"),
                     ("issuer_id", "STRING", "card issuer"), ("processor_id", "STRING", "FK processors"), ("sender_id", "STRING", "originating customer"),
                     ("txn_type", "STRING", "push_to_card/pull_from_card/a2a_transfer/card_purchase"),
                     ("rail", "STRING", "visa_direct/mastercard_send/amex_net/discover_net/rtp/fednow/ach"),
                     ("network", "STRING", "card network or bank_rail"), ("wallet", "STRING", "apple_pay/google_pay/samsung_pay/none"),
                     ("channel", "STRING", "api/mobile_sdk/web"), ("token_age_days", "INT", "days since wallet token provisioned, -1 if none"),
                     ("amount_minor", "BIGINT", "amount in minor units (cents)"), ("currency", "STRING", "ISO 4217"),
                     ("status", "STRING", "approved/declined/reversed"), ("decline_code", "STRING", "ISO 8583 response code"),
                     ("decline_reason", "STRING", "decline code meaning"), ("funds_available_seconds", "BIGINT", "time to funds availability"),
                     ("fraud_score", "DOUBLE", "production fraud model score 0-1"), ("model_flagged", "BOOLEAN", "score >= 0.7"),
                     ("is_fraud", "BOOLEAN", "confirmed fraud label"), ("fraud_type", "STRING", "label subtype")],
    "chargebacks": [("chargeback_id", "STRING", "PK"), ("txn_id", "STRING", "FK transactions"), ("merchant_id", "STRING", "FK merchants"),
                    ("network", "STRING", "visa/mastercard"), ("reason_code", "STRING", "network reason code"),
                    ("reason_category", "STRING", "fraud/consumer_dispute/processing_error/authorization"),
                    ("reason_description", "STRING", "reason text"), ("amount_minor", "BIGINT", "disputed amount (cents)"),
                    ("currency", "STRING", "ISO 4217"), ("dispute_ts", "TIMESTAMP", "dispute received"),
                    ("status", "STRING", "open/won/lost/in_representment")],
    "settlements": [("settlement_id", "STRING", "PK"), ("merchant_id", "STRING", "FK merchants"),
                    ("settlement_date", "DATE", "settlement value date"), ("rail", "STRING", "funding rail"),
                    ("expected_minor", "BIGINT", "sum of approved txns (cents)"), ("txn_count", "BIGINT", "txns in batch"),
                    ("settled_minor", "BIGINT", "amount actually funded (cents)"), ("delay_hours", "DOUBLE", "hours after value date"),
                    ("status", "STRING", "settled/delayed/short_paid"), ("funded_ts", "TIMESTAMP", "funding time"),
                    ("currency", "STRING", "ISO 4217")],
    "compliance_screenings": [("screening_id", "STRING", "PK"), ("txn_id", "STRING", "FK transactions"),
                              ("sender_id", "STRING", "screened party"), ("check_type", "STRING", "sanctions/amount_threshold"),
                              ("rule_id", "STRING", "rule that fired"), ("result", "STRING", "clear/review/hit"),
                              ("screened_ts", "TIMESTAMP", "screening time")],
    "processors": [("processor_id", "STRING", "PK"), ("processor_name", "STRING", "display name (synthetic)"),
                   ("processor_type", "STRING", "card/bank_rails")],
    "networks": [("network_id", "STRING", "PK"), ("network_name", "STRING", "display name"), ("network_type", "STRING", "card/bank"),
                 ("network_role", "STRING", "primary/secondary/rails")],
    "sponsor_banks": [("sponsor_bank_id", "STRING", "PK"), ("sponsor_bank_name", "STRING", "display name (synthetic)"),
                      ("role", "STRING", "BIN sponsor / settlement bank")],
    "network_status_events": [("status_event_id", "STRING", "PK"), ("network_id", "STRING", "FK networks"),
                              ("status", "STRING", "degraded/outage/maintenance"), ("summary", "STRING", "status text (untrusted)"),
                              ("start_ts", "TIMESTAMP", "start"), ("end_ts", "TIMESTAMP", "end")],
    "business_targets": [("target_id", "STRING", "PK"), ("metric", "STRING", "metric name"), ("scope_type", "STRING", "all/network/merchant"),
                         ("scope_id", "STRING", "scope key"), ("target_value", "DOUBLE", "target"), ("direction", "STRING", "min/max"),
                         ("label", "STRING", "always 'demo target'")],
    "authorization_events": [("event_id", "STRING", "PK, idempotency key"), ("txn_id", "STRING", "FK transactions"),
                             ("processor_id", "STRING", "FK processors"), ("event_type", "STRING", "auth_request/auth_response/reversal"),
                             ("event_ts", "TIMESTAMP", "business (event) time"), ("response_code", "STRING", "ISO 8583 response, responses only"),
                             ("latency_ms", "BIGINT", "processor round-trip, responses only")],
    "refunds": [("refund_id", "STRING", "PK"), ("txn_id", "STRING", "FK transactions"), ("merchant_id", "STRING", "FK merchants"),
                ("amount_minor", "BIGINT", "refunded amount (cents)"), ("currency", "STRING", "ISO 4217"),
                ("refund_ts", "TIMESTAMP", "refund time"), ("reason", "STRING", "customer_request/duplicate/service_issue")],
    "processing_fees": [("fee_id", "STRING", "PK"), ("txn_id", "STRING", "FK transactions"), ("processor_id", "STRING", "FK processors"),
                        ("fee_ts", "TIMESTAMP", "fee accrual time"), ("interchange_minor", "BIGINT", "interchange (cents)"),
                        ("network_fee_minor", "BIGINT", "network fee (cents)"), ("processor_fee_minor", "BIGINT", "processor fee (cents)"),
                        ("currency", "STRING", "ISO 4217"), ("merchant_fee_minor", "BIGINT", "price charged to the merchant client (revenue, cents)")],
    "fraud_events": [("fraud_event_id", "STRING", "PK"), ("txn_id", "STRING", "FK transactions"), ("fraud_type", "STRING", "label subtype"),
                     ("source", "STRING", "chargeback/customer_report/investigation"), ("confirmed_ts", "TIMESTAMP", "label confirmation time")],
    "fraud_alerts": [("alert_id", "STRING", "PK"), ("txn_id", "STRING", "FK transactions"), ("alert_ts", "TIMESTAMP", "alert time"),
                     ("model_version", "STRING", "scoring model"), ("score", "DOUBLE", "model score"),
                     ("disposition", "STRING", "confirmed_fraud/false_positive/open")],
    "dispute_events": [("dispute_event_id", "STRING", "PK"), ("chargeback_id", "STRING", "FK chargebacks"),
                       ("event_type", "STRING", "opened/evidence_submitted/resolved_won/resolved_lost"), ("event_ts", "TIMESTAMP", "event time")],
    "reconciliation_records": [("recon_id", "STRING", "PK"), ("settlement_id", "STRING", "FK settlements"), ("merchant_id", "STRING", "FK merchants"),
                               ("settlement_date", "DATE", "value date"), ("rail", "STRING", "funding rail"),
                               ("expected_minor", "BIGINT", "ledger expected (cents)"), ("settled_minor", "BIGINT", "bank funded (cents)"),
                               ("break_minor", "BIGINT", "expected - settled (cents)"), ("delay_hours", "DOUBLE", "funding delay"),
                               ("recon_status", "STRING", "matched/late/break"), ("reconciled_ts", "TIMESTAMP", "reconciliation run time")],
    "system_incidents": [("incident_id", "STRING", "PK"), ("processor_id", "STRING", "affected processor"),
                         ("incident_type", "STRING", "degraded_service/scheduled_maintenance/data_delay"), ("severity", "STRING", "sev1-sev4"),
                         ("summary", "STRING", "incident summary (untrusted text)"), ("start_ts", "TIMESTAMP", "start"),
                         ("end_ts", "TIMESTAMP", "end"), ("status", "STRING", "open/resolved")],
    "anomaly_labels": [("anomaly_id", "STRING", "PK"), ("anomaly_type", "STRING", "label"), ("entity_type", "STRING", "dimension"),
                       ("entity_id", "STRING", "entity"), ("start_ts", "TIMESTAMP", "start"), ("end_ts", "TIMESTAMP", "end"),
                       ("description", "STRING", "what was injected"), ("expected_agent", "STRING", "agent that should find it"),
                       ("severity", "STRING", "low/medium/high")],
}
PKS = {t: cols[0][0] for t, cols in SCHEMA.items()}
# Business-time column per table: bronze ingest_ts is derived from it plus landing lag (late events, A11).
BUSINESS_TS = {"transactions": "txn_ts", "authorization_events": "event_ts", "refunds": "refund_ts", "processing_fees": "fee_ts",
               "fraud_events": "confirmed_ts", "fraud_alerts": "alert_ts", "chargebacks": "dispute_ts", "dispute_events": "event_ts",
               "settlements": "funded_ts", "reconciliation_records": "reconciled_ts", "compliance_screenings": "screened_ts",
               "system_incidents": "start_ts", "network_status_events": "start_ts"}
# Operational tables (PRD section 03, Operations domain). Created empty; written by the runtime, never by agents' tools.
OPS_DDL = [
    """CREATE TABLE IF NOT EXISTS {ns}agent_runs (run_id STRING, pattern STRING, user_id STRING, question STRING, status STRING,
       started_at TIMESTAMP, finished_at TIMESTAMP, latency_ms DOUBLE, tool_calls BIGINT, input_tokens BIGINT, output_tokens BIGINT,
       cost_usd DOUBLE, model STRING, prompt_version STRING, confidence DOUBLE)""",
    """CREATE TABLE IF NOT EXISTS {ns}agent_findings (finding_id STRING, run_id STRING, agent STRING, claim STRING,
       query_ids STRING, window_start TIMESTAMP, window_end TIMESTAMP, created_at TIMESTAMP)""",
    """CREATE TABLE IF NOT EXISTS {ns}evaluation_results (eval_run_id STRING, case_id STRING, category STRING, pattern STRING,
       passed BOOLEAN, score DOUBLE, expected STRING, actual STRING, model STRING, prompt_version STRING, created_at TIMESTAMP)""",
]
SQL_DIR = Path(__file__).parent / "sql"


def silver_sql(table: str, ns: str = "") -> str:
    cols = ",\n  ".join(f"CAST(get_json_object(payload, '$.{c}') AS {t}) AS {c}" if t != "STRING"
                        else f"get_json_object(payload, '$.{c}') AS {c}" for c, t, _ in SCHEMA[table])
    pk = PKS[table]
    return (f"CREATE OR REPLACE TABLE {ns}{table} AS\nSELECT\n  {cols},\n  ingest_ts AS ingested_at\nFROM {ns}bronze_{table}\n"
            f"QUALIFY ROW_NUMBER() OVER (PARTITION BY get_json_object(payload, '$.{pk}') ORDER BY ingest_ts DESC) = 1")


def gold_sql(ns: str = "") -> list[str]:
    return [s.replace("{ns}", ns) for s in (SQL_DIR / "gold.sql").read_text().split(";\n") if s.strip()]


DQ_CHECKS = [  # (name, sql returning a single violations count)
    ("txn_pk_unique", "SELECT COUNT(*) - COUNT(DISTINCT txn_id) FROM {ns}transactions"),
    ("txn_amount_positive", "SELECT COUNT(*) FROM {ns}transactions WHERE amount_minor <= 0"),
    ("txn_fk_merchant", "SELECT COUNT(*) FROM {ns}transactions t LEFT JOIN {ns}merchants m ON t.merchant_id = m.merchant_id WHERE m.merchant_id IS NULL"),
    ("txn_fk_card", "SELECT COUNT(*) FROM {ns}transactions t LEFT JOIN {ns}cards c ON t.card_token = c.card_token WHERE c.card_token IS NULL"),
    ("declined_has_code", "SELECT COUNT(*) FROM {ns}transactions WHERE status = 'declined' AND decline_code IS NULL"),
    ("no_pan_like_tokens", "SELECT COUNT(*) FROM {ns}cards WHERE card_token NOT LIKE 'tok_%'"),
    ("cb_fk_txn", "SELECT COUNT(*) FROM {ns}chargebacks c LEFT JOIN {ns}transactions t ON c.txn_id = t.txn_id WHERE t.txn_id IS NULL"),
    ("settlement_nonneg", "SELECT COUNT(*) FROM {ns}settlements WHERE settled_minor < 0 OR expected_minor < 0"),
    ("auth_event_pk_unique", "SELECT COUNT(*) - COUNT(DISTINCT event_id) FROM {ns}authorization_events"),
    ("auth_event_fk_txn", "SELECT COUNT(*) FROM {ns}authorization_events e LEFT JOIN {ns}transactions t ON e.txn_id = t.txn_id WHERE t.txn_id IS NULL"),
    ("recon_break_consistent", "SELECT COUNT(*) FROM {ns}reconciliation_records WHERE break_minor <> expected_minor - settled_minor"),
    ("fees_nonneg", "SELECT COUNT(*) FROM {ns}processing_fees WHERE interchange_minor < 0 OR network_fee_minor < 0 OR processor_fee_minor < 0"),
    ("refund_le_original", "SELECT COUNT(*) FROM {ns}refunds r JOIN {ns}transactions t ON r.txn_id = t.txn_id WHERE r.amount_minor > t.amount_minor"),
    ("ingest_after_event", "SELECT COUNT(*) FROM {ns}authorization_events WHERE ingested_at < event_ts"),
]
OBSERVATIONS = [  # informational data-platform signals (not failures): idempotency and lateness
    ("bronze_auth_duplicates_absorbed", "SELECT (SELECT COUNT(*) FROM {ns}bronze_authorization_events) - (SELECT COUNT(*) FROM {ns}authorization_events)"),
    ("late_auth_events_over_24h", "SELECT COUNT(*) FROM {ns}authorization_events WHERE ingested_at > event_ts + INTERVAL 24 HOUR"),
]


def build_local(raw, db_path: str | Path) -> dict:
    """Land raw frames as bronze JSON, then build silver + gold + DQ in DuckDB."""
    import duckdb

    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = db_path.with_suffix(".building")
    tmp.unlink(missing_ok=True)
    con = duckdb.connect(str(tmp))
    con.execute("CREATE MACRO get_json_object(j, p) AS json_extract_string(j, p)")
    t0 = time.time()
    frames = {**raw.tables, "anomaly_labels": raw.anomalies}
    for name, df in frames.items():
        bronze = _bronze_frame(name, df, raw)
        con.register("_b", bronze)
        con.execute(f"CREATE OR REPLACE TABLE bronze_{name} AS SELECT * FROM _b")
        con.unregister("_b")
        con.execute(silver_sql(name))
    for stmt in gold_sql():
        con.execute(stmt)
    from finagent.ontology import graph_sql, validate
    for stmt in graph_sql():  # knowledge graph, generated from the payments ontology (Phase 5)
        con.execute(stmt)
    dq = [{"check": "ontology_matches_schema", "violations": len(validate(con)), "passed": not validate(con)}]
    for name, q in DQ_CHECKS:
        v = con.execute(q.format(ns="")).fetchall()[0][0]
        dq.append({"check": name, "violations": int(v), "passed": int(v) == 0})
    obs = {name: int(con.execute(q.format(ns="")).fetchall()[0][0]) for name, q in OBSERVATIONS}
    for stmt in OPS_DDL:
        con.execute(stmt.format(ns=""))
    con.register("_dq", pd.DataFrame(dq))
    con.execute("CREATE OR REPLACE TABLE dq_results AS SELECT * FROM _dq")
    counts = {r[0]: r[1] for r in con.execute(
        "SELECT table_name, estimated_size FROM duckdb_tables() ORDER BY table_name").fetchall()}
    con.close()
    tmp.replace(db_path)
    (db_path.parent / "ground_truth.json").write_text(json.dumps(raw.ground_truth, indent=2))
    return {"seconds": round(time.time() - t0, 1), "tables": counts, "dq": dq, "observations": obs}


def _bronze_frame(name: str, df: pd.DataFrame, raw) -> pd.DataFrame:
    """Raw landing: JSON payload + ingest metadata. Duplicates and late deliveries are simulated here."""
    ts_col = BUSINESS_TS.get(name)
    delays = getattr(raw, "ingest_delay_s", {}).get(name)
    if ts_col:
        base = pd.to_datetime(df[ts_col]).reset_index(drop=True)
        lag = pd.to_timedelta(delays if delays is not None else np.full(len(df), 60), unit="s")
        ingest = base + lag
    else:
        ingest = pd.Series([pd.Timestamp(raw.ground_truth.get("anchor", "2026-12-15T23:59:59"))] * len(df))
    payload = pd.Series(df.to_json(orient="records", lines=True, date_format="iso", date_unit="s").splitlines())
    out = pd.DataFrame({"source_system": f"synthetic.{name}", "ingest_ts": ingest.to_numpy(), "payload": payload})
    rep = getattr(raw, "bronze_replays", {}).get(name)
    if rep is not None and len(rep):
        rp = pd.Series(rep.to_json(orient="records", lines=True, date_format="iso", date_unit="s").splitlines())
        rts = pd.to_datetime(rep[ts_col]).reset_index(drop=True) + pd.Timedelta(hours=2)  # redelivered 2h later
        out = pd.concat([out, pd.DataFrame({"source_system": f"synthetic.{name}.replay", "ingest_ts": rts.to_numpy(),
                                            "payload": rp})], ignore_index=True)
    out.insert(0, "ingest_id", range(1, len(out) + 1))
    return out


if __name__ == "__main__":
    import argparse

    from finagent.config import SETTINGS
    from finagent.data.generate import generate

    ap = argparse.ArgumentParser(description="Generate synthetic data and build bronze/silver/gold locally")
    ap.add_argument("--rows", type=int, default=100_000)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", default=SETTINGS.local_db_path)
    a = ap.parse_args()
    t0 = time.time()
    raw = generate(a.rows, a.seed)
    print(f"generated in {time.time() - t0:.1f}s")
    print(json.dumps(build_local(raw, a.out), indent=2, default=str))
