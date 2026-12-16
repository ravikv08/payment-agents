-- Least-privilege Unity Catalog grants that mirror finagent/security/gateway.py AGENT_POLICY.
-- Production pattern: one service principal per agent; the app mints a short-lived token for that
-- principal per run (OAuth M2M / token federation), so the platform enforces the same boundary as the app.
-- Create the principals first (account console or `databricks service-principals create`), then run this.
-- Parameters: :catalog, :schema  (bundle sql_task) - or replace them by hand.

USE CATALOG IDENTIFIER(:catalog);

-- Transaction Intelligence Agent (Phase 1 single agent): transactions, merchants, system_incidents only
GRANT USE CATALOG ON CATALOG IDENTIFIER(:catalog) TO `finagent-transaction-intel-sp`;
GRANT USE SCHEMA ON SCHEMA IDENTIFIER(:catalog || '.' || :schema) TO `finagent-transaction-intel-sp`;
GRANT SELECT ON TABLE IDENTIFIER(:catalog || '.' || :schema || '.transactions') TO `finagent-transaction-intel-sp`;
GRANT SELECT ON TABLE IDENTIFIER(:catalog || '.' || :schema || '.merchants') TO `finagent-transaction-intel-sp`;
GRANT SELECT ON TABLE IDENTIFIER(:catalog || '.' || :schema || '.system_incidents') TO `finagent-transaction-intel-sp`;

-- Transactions Agent: transactions + merchants only
GRANT USE CATALOG ON CATALOG IDENTIFIER(:catalog) TO `finagent-transactions-sp`;
GRANT USE SCHEMA ON SCHEMA IDENTIFIER(:catalog || '.' || :schema) TO `finagent-transactions-sp`;
GRANT SELECT ON TABLE IDENTIFIER(:catalog || '.' || :schema || '.transactions') TO `finagent-transactions-sp`;
GRANT SELECT ON TABLE IDENTIFIER(:catalog || '.' || :schema || '.merchants') TO `finagent-transactions-sp`;

-- Fraud Agent: transactions + merchants (no chargebacks, no cards)
GRANT USE CATALOG ON CATALOG IDENTIFIER(:catalog) TO `finagent-fraud-sp`;
GRANT USE SCHEMA ON SCHEMA IDENTIFIER(:catalog || '.' || :schema) TO `finagent-fraud-sp`;
GRANT SELECT ON TABLE IDENTIFIER(:catalog || '.' || :schema || '.transactions') TO `finagent-fraud-sp`;
GRANT SELECT ON TABLE IDENTIFIER(:catalog || '.' || :schema || '.merchants') TO `finagent-fraud-sp`;

-- Chargeback Agent: chargebacks + merchants + transactions (denominator for rates)
GRANT USE CATALOG ON CATALOG IDENTIFIER(:catalog) TO `finagent-chargeback-sp`;
GRANT USE SCHEMA ON SCHEMA IDENTIFIER(:catalog || '.' || :schema) TO `finagent-chargeback-sp`;
GRANT SELECT ON TABLE IDENTIFIER(:catalog || '.' || :schema || '.chargebacks') TO `finagent-chargeback-sp`;
GRANT SELECT ON TABLE IDENTIFIER(:catalog || '.' || :schema || '.merchants') TO `finagent-chargeback-sp`;
GRANT SELECT ON TABLE IDENTIFIER(:catalog || '.' || :schema || '.transactions') TO `finagent-chargeback-sp`;

-- Data Analysis Agent: NO table grants (works only on upstream findings).
-- Orchestrator / Judge: NO table grants.

-- Nobody on the agent path is granted bronze_*, cards, anomaly_labels or eval_ground_truth.
-- The app principal writes operational tables (runs, findings, evaluation results), never business tables.
GRANT MODIFY, SELECT ON TABLE IDENTIFIER(:catalog || '.' || :schema || '.agent_runs') TO `finagent-app-sp`;
GRANT MODIFY, SELECT ON TABLE IDENTIFIER(:catalog || '.' || :schema || '.agent_findings') TO `finagent-app-sp`;
GRANT MODIFY, SELECT ON TABLE IDENTIFIER(:catalog || '.' || :schema || '.evaluation_results') TO `finagent-app-sp`;

-- Audit sink: the app principal may append to the audit table and nothing else.
GRANT MODIFY, SELECT ON TABLE IDENTIFIER(:catalog || '.' || :schema || '.agent_audit') TO `finagent-app-sp`;

-- Nobody gets the cards table through the agent path; it exists for joins in governed batch jobs only.
-- Column mask example for any future PAN-adjacent column:
-- CREATE FUNCTION IDENTIFIER(:catalog || '.' || :schema || '.mask_last4')(v STRING) RETURN CASE WHEN is_account_group_member('payments-risk-admins') THEN v ELSE '****' END;
