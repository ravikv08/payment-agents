# Implementation plan

Baseline: FinAgent Intelligence PRD. Four phases mirror the PRD roadmap. Each phase ends with tests that must pass
and measured results recorded in docs/EVALUATION.md. Credentials (Databricks workspace, SQL warehouse, Claude API key)
arrive at the end; until then everything runs in labelled local mode.

## Phase 1: Foundation (PRD week 1): **done locally**
Exit criteria: data model, generator, Databricks SQL tools, single agent, verified calculations.

| Deliverable | Status |
|---|---|
| PRD data model: 17 business tables (payments, risk, finance, compliance, operations) + 4 ops tables | ✅ |
| Seeded generator: 100k txns / 90 days / 500 merchants; 12 labelled anomalies; late + duplicate events | ✅ |
| Bronze → silver → gold with identical SQL for DuckDB and Databricks; 14 DQ checks | ✅ local, Databricks job written |
| Governed metric catalog (numerator, denominator, eligibility, window) | ✅ |
| Typed tools with query IDs + windows; incident evidence tool | ✅ |
| Single Transaction Intelligence agent + `/api/ask` (pattern=single) | ✅ stand-in mode; Claude mode untested |
| Tests: verified calculations (28 metric/window pairs vs pandas), authorization, idempotency, late events | ✅ 62 passing |

## Phase 2: Orchestration (PRD week 2)
- Harden the v0.1 orchestrator onto `runtime/graph.py`: dependency graph, concurrent delegation, failure tracking.
- Specialists: Transaction, Fraud, Chargeback, Settlement, Compliance, Data Analysis, Report; each with its own
  principal and grants. Add Settlement/Compliance tools to the metric catalog.
- Async: Claude native async tools for slow scans; task records (task id, parent, idempotency key, timestamps, status,
  result, errors); timeouts, cancellation, retries, duplicate callbacks, partial failure.
- Tests: concurrency, failure injection, parallel vs sequential latency comparison (measured), single vs multi-agent
  benchmark on the same eval set ("expand only when evaluation shows additional agents add value").

## Phase 3: Advanced patterns (PRD week 3)
- Recursive root-cause investigator: max depth 3, tool-call / time / token / cost budgets, repeated-query detection,
  hypothesis/evidence tree persisted to `agent_findings`.
- Persistent monitor: scheduled + event-driven rules, checkpoints, deduplicated alerts, pause/resume, restart recovery.
- Memory: working, episodic (`agent_runs`, `agent_findings`), semantic (metric catalog, policies), procedural
  (playbooks), checkpoints in Postgres. Vector retrieval only for policy text, never as a calculation source.
- Tests: restart recovery, recursion termination, stop conditions.

## Phase 4: Readiness (PRD week 4)
- UI: Next.js + TypeScript with SSE execution graph, slow-motion, pattern selector; the PRD screens.
- Evaluation: 100+ labelled cases across numeric accuracy, missing data, conflicting findings, unauthorized access,
  injection, tool failure, recursion termination, restart recovery; deterministic checks before the LLM judge;
  model/prompt/tool versions tracked in MLflow; release gate.
- Security tests, shadow replay, Docker, deployment to Databricks Apps, demo script, interview guide.

## Open decisions (need the person)
| Decision | Default until decided |
|---|---|
| Databricks workspace, catalog, SQL warehouse, budget | Local DuckDB; bundle targets `finagent_poc.payments` |
| Claude credential (as a Databricks secret) | Deterministic stand-in, labelled |
| State store | SQLite locally; Postgres (or Lakebase) when deployed |
| Final metric definitions | `finagent/data/metrics.py` (reviewable) |
