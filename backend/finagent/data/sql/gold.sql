-- Gold aggregates. Portable across DuckDB (local) and Databricks SQL. {ns} = '' locally, 'catalog.schema.' on UC.
CREATE OR REPLACE TABLE {ns}gold_daily_kpis AS
SELECT CAST(t.txn_ts AS DATE) AS day, t.wallet, t.txn_type, t.rail, t.issuer_id,
  COUNT(*) AS txns,
  SUM(CASE WHEN t.status = 'approved' THEN 1 ELSE 0 END) AS approved,
  SUM(CASE WHEN t.status = 'approved' THEN t.amount_minor ELSE 0 END) AS approved_minor,
  SUM(CASE WHEN t.decline_code = '91' THEN 1 ELSE 0 END) AS declines_91,
  SUM(CASE WHEN t.decline_code = '59' THEN 1 ELSE 0 END) AS declines_59,
  SUM(CASE WHEN t.is_fraud THEN 1 ELSE 0 END) AS fraud_txns,
  SUM(CASE WHEN t.is_fraud THEN t.amount_minor ELSE 0 END) AS fraud_minor,
  SUM(CASE WHEN t.is_fraud AND NOT t.model_flagged THEN 1 ELSE 0 END) AS missed_fraud_txns,
  SUM(CASE WHEN t.model_flagged THEN 1 ELSE 0 END) AS flagged_txns
FROM {ns}transactions t
GROUP BY 1, 2, 3, 4, 5;
CREATE OR REPLACE TABLE {ns}gold_merchant_daily AS
SELECT CAST(t.txn_ts AS DATE) AS day, t.merchant_id,
  COUNT(*) AS txns,
  SUM(CASE WHEN t.status = 'approved' THEN t.amount_minor ELSE 0 END) AS approved_minor,
  SUM(CASE WHEN t.is_fraud THEN 1 ELSE 0 END) AS fraud_txns
FROM {ns}transactions t
GROUP BY 1, 2;
CREATE OR REPLACE TABLE {ns}gold_settlement_recon AS
SELECT s.settlement_date, s.merchant_id, s.rail, s.status, s.txn_count,
  s.expected_minor, s.settled_minor, s.expected_minor - s.settled_minor AS break_minor, s.delay_hours
FROM {ns}settlements s;
CREATE OR REPLACE TABLE {ns}gold_sender_transfers AS
SELECT t.sender_id, CAST(t.txn_ts AS DATE) AS day, COUNT(*) AS transfers,
  SUM(CASE WHEN t.amount_minor BETWEEN 250000 AND 299999 THEN 1 ELSE 0 END) AS near_threshold_transfers,
  SUM(t.amount_minor) AS total_minor
FROM {ns}transactions t
WHERE t.txn_type IN ('a2a_transfer', 'push_to_card')
GROUP BY 1, 2
