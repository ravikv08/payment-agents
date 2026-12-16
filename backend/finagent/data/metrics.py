"""Governed metric catalog (PRD section 03: every Gold metric defines numerator, denominator, eligibility and window).

Single source of truth for: the investigator/monitor metric tools (row-level metrics over silver transactions),
docs/DATA_MODEL.md (rendered from this file), and the verified-calculation tests (which recompute each metric
independently in pandas and compare). Change a definition here and the tests and docs follow.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Metric:
    name: str
    description: str
    numerator: str          # human definition
    denominator: str
    eligibility: str
    window: str
    unit: str
    direction: str          # higher_is_worse | lower_is_worse
    source: str
    num_sql: str | None = None   # row-level SQL predicate over alias t (transactions) for tool-computable metrics
    elig_sql: str = "TRUE"


CARD = "t.network <> 'bank_rail'"

CATALOG: dict[str, Metric] = {m.name: m for m in [
    Metric("approval_rate", "Share of transaction attempts approved and not later reversed",
           "transactions with status = approved (reversals excluded)", "all transaction attempts", "all rails and types",
           "transaction business time (txn_ts) in [start, end)", "ratio", "lower_is_worse", "transactions",
           "t.status = 'approved'"),
    Metric("card_approval_rate", "Approval rate of card authorisations only (excludes bank-rail A2A)",
           "card attempts with status = approved", "card authorisation attempts", "network <> bank_rail",
           "txn_ts in [start, end)", "ratio", "lower_is_worse", "transactions",
           "t.status = 'approved'", CARD),
    Metric("decline_91_rate", "Issuer-unavailable declines as a share of attempts", "declines with code 91",
           "all transaction attempts", "all", "txn_ts in [start, end)", "ratio", "higher_is_worse", "transactions",
           "t.decline_code = '91'"),
    Metric("decline_96_rate", "System-malfunction declines (processor-side) as a share of card attempts",
           "declines with code 96", "card authorisation attempts", "network <> bank_rail", "txn_ts in [start, end)",
           "ratio", "higher_is_worse", "transactions", "t.decline_code = '96'", CARD),
    Metric("fraud_rate", "Confirmed fraud as a share of attempts (label known at build time)", "transactions with is_fraud",
           "all transaction attempts", "all", "txn_ts in [start, end)", "ratio", "higher_is_worse", "transactions",
           "t.is_fraud"),
    Metric("missed_fraud_rate", "Confirmed fraud the production model did not flag, as a share of attempts",
           "is_fraud AND NOT model_flagged", "all transaction attempts", "all", "txn_ts in [start, end)", "ratio",
           "higher_is_worse", "transactions", "t.is_fraud AND NOT t.model_flagged"),
    Metric("fraud_model_recall", "Share of confirmed fraud the model flagged (score >= 0.7)",
           "is_fraud AND model_flagged", "transactions with is_fraud", "is_fraud", "txn_ts in [start, end)", "ratio",
           "lower_is_worse", "transactions", "t.model_flagged", "t.is_fraud"),
    Metric("chargeback_rate_bps", "Disputes per 10,000 approved card purchases and pulls",
           "chargebacks with dispute_ts in window", "approved card_purchase + pull_from_card transactions with txn_ts in window",
           "card_purchase, pull_from_card; status approved", "dispute_ts / txn_ts in [start, end) (cohort-agnostic)",
           "basis points", "higher_is_worse", "chargebacks, transactions"),
    Metric("settlement_break_minor", "Sum of reconciliation breaks (expected minus settled)", "SUM(break_minor)",
           "n/a (amount, cents)", "all reconciliation_records", "settlement_date in [start, end]", "minor units",
           "higher_is_worse", "reconciliation_records"),
    Metric("late_settlement_share", "Share of settlement batches funded more than 24h after value date",
           "batches with delay_hours > 24", "settlement batches", "all", "settlement_date in [start, end]", "ratio",
           "higher_is_worse", "settlements"),
    Metric("auth_p95_latency_ms", "95th percentile processor auth response latency", "P95(latency_ms)",
           "auth_response events", "event_type = auth_response", "event_ts in [start, end)", "milliseconds",
           "higher_is_worse", "authorization_events"),
]}

# Row-level metrics that the drill-down / monitor tools can compute generically.
ROW_METRICS = {m.name: m for m in CATALOG.values() if m.num_sql}


def ratio_sql(m: Metric) -> str:
    """SUM(numerator AND eligible) / SUM(eligible), NULL when nothing is eligible."""
    return (f"SUM(CASE WHEN ({m.elig_sql}) AND ({m.num_sql}) THEN 1.0 ELSE 0.0 END) / "
            f"NULLIF(SUM(CASE WHEN {m.elig_sql} THEN 1 ELSE 0 END), 0)")


def markdown_table() -> str:
    rows = ["| Metric | Numerator | Denominator | Eligibility | Window | Unit | Source |", "|---|---|---|---|---|---|---|"]
    for m in CATALOG.values():
        rows.append(f"| `{m.name}` | {m.numerator} | {m.denominator} | {m.eligibility} | {m.window} | {m.unit} | {m.source} |")
    return "\n".join(rows)
