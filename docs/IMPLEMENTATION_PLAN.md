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

## Phase 2: Orchestration (PRD week 2): **done locally**
Exit criteria: specialists, dependency graph, async; concurrency and failure tests.

| Deliverable | Status |
|---|---|
| Specialists on a checkpointed dependency graph: Transactions, Fraud, Chargeback, Settlement, Compliance, Data Analysis (after Fraud + Chargeback), Report | ✅ |
| Durable task records (task id, parent, idempotency key, timestamps, status, attempts, result, errors, duplicate callbacks) | ✅ SQLite locally; same SQL on Postgres |
| Timeouts, bounded retry for transient errors, cancellation, first-writer-wins completion, partial failure reported in the answer | ✅ tested |
| Restart recovery: resume from the last checkpoint, finished agents not re-run | ✅ tested (simulated process kill) |
| Parallel vs sequential latency (measured) and single vs multi-agent benchmark on the same eval set | ✅ docs/EVALUATION.md |
| UC grants generated from AGENT_POLICY, drift test | ✅ |
| Claude native async tools (`llm.py`) | Implemented; untested until a key is provided |

Benchmark-driven change: the plain Transactions specialist missed the root causes the single agent found (multi-agent fact
recall 0.50 on those questions), so it now carries the Transaction Intelligence drill-down. Multi-agent recall went to 1.00.

## Phase 3: Advanced patterns (PRD week 3): **done locally**
| Deliverable | State |
|---|---|
| Recursive root-cause investigator (`agents/investigator.py`): confirm anomaly, test competing splits per level, refine the supported one, depth ≤ 3 | ✅ |
| Budgets enforced in code: tool calls (20), wall time (30 s), tokens / cost (Claude mode); gateway hard cap 24 calls | ✅ |
| Repeated-query detection (same tool+args, or same query IDs) | ✅ skipped and counted, never re-spent |
| Hypothesis / evidence tree with verdicts and query IDs; leaf signature (decline code, hour); incident corroboration | ✅ |
| Persistent monitor (`agents/monitor.py`): 5 rules, hourly windows vs same hour on prior 7 days, z-score gate | ✅ |
| Dedup alerts (`rule|entity|day`), occurrences, peak evidence, acknowledge; pause / resume; schedule + event triggers | ✅ |
| Restart recovery: state in the checkpoint store, cursor written after alerts, replayed window not double-counted | ✅ incl. `kill -9` test |
| Memory: procedural playbooks, semantic definitions, episodic episodes + findings (recalled as `prior_unverified`), checkpoints, monitor state | ✅ |
| API: `pattern: "investigator"`, `/api/monitor/{id}` (+ `/advance`, `/pause`, `/resume`, `/alerts/{key}/ack`), `/api/memory/findings` | ✅ |
| Tests: recursion termination (depth, tool, time budget, repeats), monitor detection, dedup, pause, restart, API | ✅ 17 new, 90 total |

Design choice: verdicts are computed from numbers (share of the drop ≥ 50% and lift ≥ 1.5), not by the model. In
Claude mode the model only ranks which dimensions to test next (enum-constrained); a cause is called "corroborated"
only when an independent record (incident log) matches.

## Phase 4: Command Center + readiness (PRD week 4)
Redefined 2026-12-16 as an "Agentic AI Payment Intelligence Command Center" (proposal: https://claude.ai/artifact/L2rU25oAa9UkvAhD1STfN2).
- 4a DONE commercial data model: card networks (Visa/Mastercard primary), sponsor banks, merchant pricing and fees,
  top-10 fictional clients with archetype labels (real names only on the Market Context page, never with metrics), demo targets.
- 4b DONE `/api/v1`: gold-layer analytics, impact-ranked alerts (severity bands, owner, action, workflow, investigation
  launch), daily briefing with follow-ups, simulated live ingestion with 5 scenarios wired to the persistent monitor.
- 4c/4d DONE Next.js + TypeScript UI (10 pages + Market Context; light/dark; execution graph and structured summaries).
- 4e REMAINING readiness:
- Evaluation: 100+ labelled cases across numeric accuracy, missing data, conflicting findings, unauthorized access,
  injection, tool failure, recursion termination, restart recovery; deterministic checks before the LLM judge;
  model/prompt/tool versions tracked in MLflow; release gate.
- Security tests, shadow replay, Docker, deployment to Databricks Apps, demo script, interview guide.

## Phase 5: Payments ontology + knowledge graph: **done locally**
Ontology mapped to tables, graph built from it in DuckDB, typed graph tools + Knowledge Graph agent, abstention,
optional Neo4j Community export (parity-checked). See docs/KNOWLEDGE_GRAPH.md.

## Phase 6: Databricks + Claude
- 6a **done** (2026-12-17): medallion + graph deployed to `workspace.finagent` (54 tables, row counts match), agents,
  136-case suite and monitor replay run on the SQL warehouse: 126/136, identical to local; 41/41 fact answers
  identical. See docs/DATABRICKS_DEPLOYMENT.md.
- 6b in progress: per-agent service principals and grants **applied and checked on the warehouse** (suite 126/136, 41/41
  fact answers identical to local); MLflow tracing on Databricks **working**; Genie Data
  Chat **live**, 15/15 test questions match reference SQL. NVIDIA Auto Ontology **measured** as a switchable mode; the curated ontology stays the default (docs/ONTOLOGY_COMPARISON.md). Next: live Claude
  measurements. LangGraph **added** as a switchable second engine with follow-up questions
  (docs/LANGGRAPH.md). Later: Databricks App + bundle deploy, managed MCP.

## Phase 7: Production readiness: **quality gates done; not deployed**
Access per user, privacy of questions, safe errors, capacity limits, readiness, metrics, audit copy and retention, with
one go/no-go gate for pull requests and releases. Decisions, measurements and what still blocks a production deployment:
docs/QUALITY_GATES.md.

## Open decisions (need the person)
| Decision | Default until decided |
|---|---|
| Databricks workspace, catalog, SQL warehouse, budget | Local DuckDB; bundle targets `workspace.finagent` |
| Claude credential (as a Databricks secret) | Deterministic stand-in, labelled |
| State store | SQLite locally; Postgres (or Lakebase) when deployed |
| Final metric definitions | `finagent/data/metrics.py` (reviewable) |
