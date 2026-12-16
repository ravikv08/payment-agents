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
GROUP BY 1, 2;
CREATE OR REPLACE TABLE {ns}gold_txn_hourly AS
SELECT date_trunc('hour', t.txn_ts) AS hour, t.merchant_id, m.sponsor_bank_id, t.network, COALESCE(c.card_type, 'bank_account') AS card_category,
  t.processor_id, t.txn_type,
  COUNT(*) AS txns,
  SUM(CASE WHEN t.status = 'approved' THEN 1 ELSE 0 END) AS approved,
  SUM(CASE WHEN t.status = 'declined' THEN 1 ELSE 0 END) AS declined,
  SUM(CASE WHEN t.decline_code = '91' THEN 1 ELSE 0 END) AS declines_91,
  SUM(CASE WHEN t.decline_code = '96' THEN 1 ELSE 0 END) AS declines_96,
  SUM(CASE WHEN t.decline_code = '59' THEN 1 ELSE 0 END) AS declines_59,
  SUM(CASE WHEN t.is_fraud THEN 1 ELSE 0 END) AS fraud_txns,
  SUM(CASE WHEN t.is_fraud AND t.status = 'approved' THEN t.amount_minor ELSE 0 END) AS fraud_loss_minor,
  SUM(CASE WHEN t.is_fraud AND NOT t.model_flagged THEN 1 ELSE 0 END) AS missed_fraud_txns,
  SUM(CASE WHEN t.model_flagged THEN 1 ELSE 0 END) AS flagged_txns,
  SUM(t.amount_minor) AS attempted_minor,
  SUM(CASE WHEN t.status = 'approved' THEN t.amount_minor ELSE 0 END) AS approved_minor,
  SUM(COALESCE(f.merchant_fee_minor, 0)) AS revenue_minor,
  SUM(COALESCE(f.interchange_minor, 0)) AS interchange_minor,
  SUM(COALESCE(f.network_fee_minor, 0)) AS network_fee_minor,
  SUM(COALESCE(f.processor_fee_minor, 0)) AS processor_fee_minor
FROM {ns}transactions t
JOIN {ns}merchants m ON t.merchant_id = m.merchant_id
LEFT JOIN {ns}cards c ON t.card_token = c.card_token
LEFT JOIN {ns}processing_fees f ON f.txn_id = t.txn_id
GROUP BY 1, 2, 3, 4, 5, 6, 7;
CREATE OR REPLACE TABLE {ns}gold_auth_latency_hourly AS
SELECT date_trunc('hour', e.event_ts) AS hour, t.network, e.processor_id,
  COUNT(*) AS responses,
  PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY e.latency_ms) AS p50_latency_ms,
  PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY e.latency_ms) AS p95_latency_ms,
  PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY CASE WHEN e.response_code <> '96' THEN e.latency_ms END) AS p95_network_latency_ms,
  SUM(CASE WHEN e.latency_ms > 5000 THEN 1 ELSE 0 END) AS slow_responses
FROM {ns}authorization_events e
JOIN {ns}transactions t ON t.txn_id = e.txn_id
WHERE e.event_type = 'auth_response'
GROUP BY 1, 2, 3;
CREATE OR REPLACE TABLE {ns}gold_chargeback_daily AS
SELECT CAST(cb.dispute_ts AS DATE) AS day, cb.merchant_id, cb.network, cb.reason_category, cb.reason_code,
  COUNT(*) AS disputes, SUM(cb.amount_minor) AS disputed_minor,
  SUM(CASE WHEN cb.status = 'lost' THEN cb.amount_minor ELSE 0 END) AS lost_minor
FROM {ns}chargebacks cb
GROUP BY 1, 2, 3, 4, 5;
CREATE OR REPLACE TABLE {ns}gold_settlement_daily AS
SELECT s.settlement_date, s.merchant_id, m.sponsor_bank_id, s.rail,
  COUNT(*) AS batches, SUM(s.expected_minor) AS expected_minor, SUM(s.settled_minor) AS settled_minor,
  SUM(s.expected_minor - s.settled_minor) AS break_minor,
  SUM(CASE WHEN s.delay_hours > 24 THEN 1 ELSE 0 END) AS late_batches,
  SUM(CASE WHEN s.expected_minor <> s.settled_minor THEN 1 ELSE 0 END) AS break_batches
FROM {ns}settlements s
JOIN {ns}merchants m ON s.merchant_id = m.merchant_id
GROUP BY 1, 2, 3, 4
