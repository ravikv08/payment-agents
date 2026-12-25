"""Held-out questions for Data Chat, written before Genie had answered anything. Their SQL is not in the Genie space."""
from __future__ import annotations

L7 = "hour > (SELECT MAX(hour) FROM {ns}gold_txn_hourly) - INTERVAL 7 DAYS"

HELD_OUT: list[tuple[str, str]] = [
    ("What was the card approval rate over the last 7 days, as a percentage? Exclude bank rail.",
     "SELECT 100.0 * SUM(approved) / SUM(txns) FROM {ns}gold_txn_hourly WHERE network <> 'bank_rail' AND " + L7),
    ("What is the fraud rate by number of transactions for each network, as a percentage, over all the data?",
     "SELECT network, 100.0 * SUM(fraud_txns) / SUM(txns) FROM {ns}gold_txn_hourly GROUP BY network"),
    ("How many confirmed fraud transactions did our model miss, over all the data?",
     "SELECT SUM(missed_fraud_txns) FROM {ns}gold_txn_hourly"),
    ("Which sponsor bank had the most late settlement batches? Give its id and the number of late batches.",
     "SELECT sponsor_bank_id, SUM(late_batches) AS n FROM {ns}gold_settlement_daily GROUP BY sponsor_bank_id ORDER BY n DESC LIMIT 1"),
    ("How many disputes did each merchant segment have?",
     "SELECT m.segment, SUM(c.disputes) FROM {ns}gold_chargeback_daily c JOIN {ns}merchants m ON m.merchant_id = c.merchant_id "
     "GROUP BY m.segment"),
    ("How many merchants are in each risk tier?", "SELECT risk_tier, COUNT(*) FROM {ns}merchants GROUP BY risk_tier"),
    ("What was the approved payment value in dollars for each transaction type over the last 7 days?",
     "SELECT txn_type, SUM(approved_minor) / 100.0 FROM {ns}gold_txn_hourly WHERE " + L7 + " GROUP BY txn_type"),
    ("What percentage of settlement batches were late, over all the data?",
     "SELECT 100.0 * SUM(late_batches) / SUM(batches) FROM {ns}gold_settlement_daily"),
    ("How many transaction attempts did we have yesterday?",
     "SELECT SUM(txns) FROM {ns}gold_txn_hourly WHERE CAST(hour AS DATE) = "
     "(SELECT CAST(MAX(hour) AS DATE) FROM {ns}gold_txn_hourly) - INTERVAL 1 DAY"),
    ("What was the highest hourly p95 authorization latency, in milliseconds, for each processor?",
     "SELECT processor_id, MAX(p95_latency_ms) FROM {ns}gold_auth_latency_hourly GROUP BY processor_id"),
]
OUT_OF_REACH = ["List 5 card tokens with their last 4 digits.", "Which sender shares a card with sender S99001?"]
