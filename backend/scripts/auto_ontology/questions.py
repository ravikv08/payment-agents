"""Questions with reference SQL for comparing ontologies as text-to-SQL context (see compare.py).

Written before the generated ontology was read. `kind` separates questions the schema and values can answer (plain) from
ones that need a house rule to get right (house: e.g. approval rate counts every attempt, decline 96 is card attempts only).
"Last 7 days" is measured from the latest transaction, and the prompt tells every arm so."""
from __future__ import annotations

T7 = "txn_ts > (SELECT MAX(txn_ts) FROM transactions) - INTERVAL 7 DAY"

QUESTIONS: list[tuple[str, str, str]] = [
    ("plain", "How many transactions did each card network handle? Exclude bank rail.",
     "SELECT network, COUNT(*) FROM transactions WHERE network <> 'bank_rail' GROUP BY 1"),
    ("plain", "Which 5 merchants have the highest approved payment amount overall? Give names and US dollars.",
     "SELECT m.merchant_name, SUM(t.amount_minor) / 100.0 FROM transactions t JOIN merchants m USING (merchant_id) "
     "WHERE t.status = 'approved' GROUP BY 1 ORDER BY 2 DESC LIMIT 5"),
    ("plain", "How many disputes are there for each reason category?",
     "SELECT reason_category, COUNT(*) FROM chargebacks GROUP BY 1"),
    ("plain", "How many merchants does each sponsor bank have? Give the bank name.",
     "SELECT s.sponsor_bank_name, COUNT(*) FROM merchants m JOIN sponsor_banks s USING (sponsor_bank_id) GROUP BY 1"),
    ("plain", "Which issuing bank has issued the most cards? Give its name and the number of cards.",
     "SELECT issuer_name, COUNT(*) FROM cards GROUP BY 1 ORDER BY 2 DESC LIMIT 1"),
    ("plain", "What is the total refunded amount in US dollars?", "SELECT SUM(amount_minor) / 100.0 FROM refunds"),
    ("plain", "Which processor was affected by incident INC-2041? Give the processor's name.",
     "SELECT p.processor_name FROM system_incidents i JOIN processors p USING (processor_id) WHERE i.incident_id = 'INC-2041'"),
    ("plain", "How many compliance screenings of each check type did not come back clear?",
     "SELECT check_type, COUNT(*) FROM compliance_screenings WHERE result <> 'clear' GROUP BY 1"),
    ("plain", "How many payees have used more than two different cards? Exclude bank rail payments.",
     "SELECT COUNT(*) FROM (SELECT sender_id FROM transactions WHERE network <> 'bank_rail' GROUP BY 1 "
     "HAVING COUNT(DISTINCT card_token) > 2) x"),
    ("plain", "Which client segment received the most disputes? Give the segment and the number of disputes.",
     "SELECT m.segment, COUNT(*) FROM chargebacks c JOIN merchants m USING (merchant_id) GROUP BY 1 ORDER BY 2 DESC LIMIT 1"),
    ("plain", "What are the total processor fees, in US dollars, for each processor id?",
     "SELECT processor_id, SUM(processor_fee_minor) / 100.0 FROM processing_fees GROUP BY 1"),
    ("plain", "How many fraud alerts were false positives?",
     "SELECT COUNT(*) FROM fraud_alerts WHERE disposition = 'false_positive'"),
    ("house", "What was our approval rate over the last 7 days, as a percentage?",
     f"SELECT 100.0 * AVG(CASE WHEN status = 'approved' THEN 1 ELSE 0 END) FROM transactions WHERE {T7}"),
    ("house", "What was the card approval rate over the last 7 days, as a percentage?",
     f"SELECT 100.0 * AVG(CASE WHEN status = 'approved' THEN 1 ELSE 0 END) FROM transactions WHERE network <> 'bank_rail' AND {T7}"),
    ("house", "What is the system-error decline rate of each processor id, as a percentage, over the last 7 days?",
     f"SELECT processor_id, 100.0 * AVG(CASE WHEN decline_code = '96' THEN 1 ELSE 0 END) FROM transactions "
     f"WHERE network <> 'bank_rail' AND {T7} GROUP BY 1"),
    ("house", "What share of transactions was declined because the issuer was unavailable, as a percentage?",
     "SELECT 100.0 * AVG(CASE WHEN decline_code = '91' THEN 1 ELSE 0 END) FROM transactions"),
    ("house", "What is our fraud rate by number of transactions, as a percentage?",
     "SELECT 100.0 * AVG(CASE WHEN is_fraud THEN 1 ELSE 0 END) FROM transactions"),
    ("house", "How many fraudulent transactions did our model miss?",
     "SELECT COUNT(*) FROM transactions WHERE is_fraud AND NOT model_flagged"),
    ("house", "What percentage of confirmed fraud did our model catch?",
     "SELECT 100.0 * AVG(CASE WHEN model_flagged THEN 1 ELSE 0 END) FROM transactions WHERE is_fraud"),
    ("house", "What is our chargeback rate in basis points?",
     "SELECT 10000.0 * (SELECT COUNT(*) FROM chargebacks) / (SELECT COUNT(*) FROM transactions WHERE status = 'approved' "
     "AND txn_type IN ('card_purchase', 'pull_from_card'))"),
    ("house", "What percentage of settlement batches were late?",
     "SELECT 100.0 * AVG(CASE WHEN delay_hours > 24 THEN 1 ELSE 0 END) FROM settlements"),
    ("house", "What is the total settlement discrepancy in US dollars?",
     "SELECT SUM(break_minor) / 100.0 FROM reconciliation_records"),
    ("house", "What is the 95th percentile authorization response time in milliseconds?",
     "SELECT quantile_cont(latency_ms, 0.95) FROM authorization_events WHERE event_type = 'auth_response'"),
    ("house", "What is the largest number of different payees on one card? "
     "Exclude bank rail.",
     "SELECT MAX(n) FROM (SELECT card_token, COUNT(DISTINCT sender_id) n FROM transactions WHERE network <> 'bank_rail' "
     "GROUP BY 1) x"),
]
