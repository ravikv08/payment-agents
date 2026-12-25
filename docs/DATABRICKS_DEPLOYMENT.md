# Phase 6: running FinAgent on Databricks

Status (2026-12-17): the medallion tables and the knowledge graph are deployed to a Unity Catalog schema, and the
agents, the 136-case acceptance suite and the monitor replay have been run against a Databricks SQL warehouse.
The planner is still the **deterministic stand-in** (no Claude credential yet), so these runs measure the system on
Databricks (tools, SQL, evidence, controls), not model quality. All data is synthetic; the demo client is hypothetical.

## What is deployed

| Item | Value |
|---|---|
| Workspace | personal Databricks workspace (host in `DATABRICKS_HOST`; catalogs visible: `samples`, `system`, `workspace`) |
| Warehouse | Serverless Starter Warehouse, 2X-Small, serverless, auto-stop 10 min |
| Schema | `workspace.finagent` (the workspace has no `finagent_poc` catalog; creating catalogs was not needed) |
| Tables | 54: 20 bronze (`bronze_*`), 23 silver (plain names), 9 gold (`gold_*`) and 2 graph (`gold_graph_vertices`, `gold_graph_edges`) |
| Landing | Volume `workspace.finagent.landing` holds the Parquet files of each deploy run |
| Row parity | every table's Unity Catalog row count equals the local build (`backend/data/databricks_deploy_manifest.json`) |

Each table carries a comment naming its layer and saying the data is synthetic.

## How it was deployed, and why this way

`backend/scripts/deploy_databricks.py` (`make dbx-deploy`) exports the local medallion build to Parquet, uploads it
to the landing volume with the Files API, then runs `CREATE OR REPLACE TABLE ... AS SELECT * FROM read_files(...)` on
the warehouse and checks row counts. Re-running replaces the tables (idempotent).

Shipping the exact rows the local tests and ground-truth labels were built on is what makes local vs warehouse
parity checkable answer by answer. The Spark jobs in `databricks/jobs/` and the bundle in `databricks.yml` remain
the at-scale path (1M+ rows, scheduled) once the Databricks CLI is set up; they have still not been run.

## Measured on the warehouse (2026-12-17)

| Check | Local DuckDB | Unity Catalog via SQL warehouse |
|---|---|---|
| Acceptance suite, all 136 cases | 126 pass (0.926) | **126 pass (0.926), the same 10 failures** |
| facts (41) / security (19) / recursion (8) | 41 / 19 / 8 | 41 / 19 / 8 |
| routing (46) / abstention (22) | 38 / 20 | 38 / 20 |
| Fact answers identical, word for word (`make dbx-parity`) | | **41 / 41** |
| Monitor replay, 7 days / 14 days (alerts, precision, recall) | identical | identical: 14 d = 11 alerts, recall 6/7, precision 0.73 (1.00 for confirmed) |
| Fact case latency p50 / p95 | 47 ms / 2,052 ms | 1,269 ms / 2,493 ms |
| Whole suite wall time | 25 s | 86 s |
| Monitor replays, 7 d + 14 d (168 + 336 hourly ticks) | 13 s for both | 226 s + 379 s |

The 10 failures are the known stand-in planner limits (8 routing paraphrases, 2 abstention cases), unchanged by
the backend. The p95 on both sides includes the 2 s simulated slow scan used by the async-tool demo. The monitor
replay is slow on the warehouse because it issues its queries tick by tick; batching a replay into one query per
rule is the fix if replays matter (live monitoring runs one tick per hour, about 1 s each).

## What had to change for Databricks SQL

1. **Graph tools used DuckDB's `unnest(:list)`**, which Databricks SQL does not have. The first warehouse run
   failed 5 graph cases (the run degraded honestly to "partial" and did not invent an answer). Fix: list parameters
   are expanded into bound placeholders, `IN (:ids)` becomes `IN (:ids_0, :ids_1, ...)`, which both engines run
   (`finagent/tools/registry.py::expand_list_params`, test in `tests/test_system.py`).
2. **Transient vs permanent errors.** SQL errors from the warehouse were being retried as if transient. Now only
   network and session errors raise `ConnectionError` (retried); analysis, permission and SQL errors fail fast.
3. **Connection pooling and no cloud fetch.** Opening a warehouse session costs about 1 s, so the store keeps a
   small pool. Cloud fetch is off because tools return at most 200 rows, so results come inline and the client never
   needs direct access to the workspace storage bucket.

## Security posture of this deployment (read before demoing)

- **Hard boundaries still in force:** typed tools only, no model-written SQL; the store rejects write statements on
  the agent path; retrieved text is sanitised (the planted injection merchant is still redacted on the warehouse).
- **In force since 2026-12-24: one service principal per agent.** `scripts/provision_identities.py` created 16 principals
  (15 agents and the app) and applied the grants generated from `AGENT_POLICY`. `scripts/verify_identities.py` then signed
  in as each agent: 15 of 15 see exactly the tables their tools declare. That is a metadata check. The matching `SELECT`
  checks (one allowed, two forbidden per agent, `make dbx-identities-verify`) still need a running warehouse.
- **Runs use those principals only with `FINAGENT_AGENT_IDENTITY=service_principal`.** The default is still `shared`, where
  every agent queries as the app identity. The 2026-12-17 measurements above were made that way, with the owner's token.
- The token lives only in the cloud environment's variables. It is never written to the repo, logs or docs.

## Run it from a Mac

```
cd payment-agents
python3 -m pip install -e "backend[databricks,dev]"
export DATABRICKS_HOST=https://<your-workspace-host>
export DATABRICKS_WAREHOUSE_ID=<warehouse id>
read -s DATABRICKS_TOKEN
export DATABRICKS_TOKEN
make data
make dbx-check
make dbx-deploy
make dbx-suite
make dbx-parity
FINAGENT_TOKEN_SECRET=$(python3 -c "import secrets; print(secrets.token_hex(32))") make dbx-run
```

`read -s` keeps the token out of shell history and off screen. `make dbx-run` serves the Command Center on
http://localhost:8000 with every query going to the warehouse.

## Per-agent identities

```
make dbx-identities          # create principals, make grants equal the policy (safe to re-run, removes extra grants)
make dbx-identities-verify   # sign in as each agent; allowed SELECT works, forbidden SELECT is denied
```

Unity Catalog identifies a service principal by application id, so `grants.sql` (which shows display names) is for reading;
the provisioner applies the same plan through the API and needs no warehouse. With `FINAGENT_AGENT_IDENTITY=service_principal`
the gateway picks the connection from the agent name in the verified token. Credentials come from
`FINAGENT_SP_<AGENT>_CLIENT_ID` / `_CLIENT_SECRET`. For a demo, `FINAGENT_SP_MINT=1` lets an admin identity mint one-hour
secrets that stay in memory and are deleted at exit; the app process then holds admin rights, so do not use it in production.
An agent without a principal is refused, never run as the app.

Measured on the warehouse 2026-12-24 (stand-in planner): every allowed read works and `cards` and `bronze_transactions` are
denied for 15 of 15 agents. With each agent on its own principal the acceptance suite scores 126/136 and 41/41 fact answers
match local mode word for word. The default stays `shared`, because `service_principal` needs a stored secret per agent.

## MLflow tracing on Databricks

`MLFLOW_TRACKING_URI=databricks` sends every run to `/Shared/finagent-poc`. Measured 2026-12-24 with `make dbx-trace` (stand-in
planner, local data): the single agent's trace came back with 10 spans and the orchestrator's with 41. Each trace is tagged
with the planner, data backend and identity mode. `/api/health` reports whether tracing works and, if not, why. The network
allowlist needs the workspace's storage host (`us-east-2.storage.cloud.databricks.com` here) as well as the workspace host.

## Data Chat (Genie)

A separate page where people ask questions in plain English and Genie writes the SQL. Agents, alerts, reports and evals never
use it (tested), and every answer shows its SQL and a label. Its hard boundary is its own principal, `finagent-genie-sp`, with
`SELECT` on four gold aggregates and `merchants`. To deploy: `make dbx-identities`, `make dbx-genie`,
save the printed id as `FINAGENT_GENIE_SPACE_ID` (a repeat deploy then updates that space), then `make dbx-genie-ask`.

Live since 2026-12-25. Measured that day, signed in as `finagent-genie-sp`, one run:

| Questions | Result |
|---|---|
| 5 samples, whose SQL is in the space | 5/5 equal the reference SQL |
| 10 held-out, written before Genie had answered anything | 10/10 |
| 2 about cards and senders, which it cannot see | both declined |
| Direct `SELECT` on `cards`, `transactions`, `anomaly_labels` | denied |

Answers took 7 to 18 seconds. The first run scored 9/10 because the checker garbled a correct rate: the card-number redactor took a
long decimal for a card number. Data Chat had the same fault and now rounds such numbers first. Small, builder-written set.

## Not done yet

- Claude planner measurements (routing paraphrases and abstention are the cases it should move).
- Databricks App deployment, bundle deploy of the Spark jobs, managed MCP.
