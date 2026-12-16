# FinAgent Intelligence

Governed AI agents for payments operations, built on Databricks and Claude, demonstrated on **synthetic data**
for a **hypothetical** push-to-card / account-to-account / card-issuing processor.

> TabaPay is used only as the inspiration for the demo client's business model. This project is not affiliated
> with, sponsored by, or endorsed by TabaPay, and contains no TabaPay data. All data is generated.

## Status (Phase 3 of 4 done: foundation, orchestration, advanced patterns)

| Area | State | Evidence |
|---|---|---|
| Synthetic data model (PRD section 03) | Done, local | 17 business tables + 4 ops tables, 500 merchants, 100k transactions, 12 labelled anomalies |
| Bronze → silver → gold, DQ, idempotency | Done, local (DuckDB) | 14/14 DQ checks pass; 929 replayed events absorbed; 273 late events visible |
| Governed metric catalog | Done | `backend/finagent/data/metrics.py`, rendered into `docs/DATA_MODEL.md` |
| Single Transaction Intelligence agent + API | Done, **local stand-in mode** | finds the planted processor outage and cites incident INC-2041 |
| Verified calculations, authorization, idempotency tests | Done | part of 90 passing tests (`make test`) |
| Databricks foundation job + bundle + UC grants | Written, **not yet run** on a workspace | `databricks.yml`, `databricks/jobs/` |
| Claude mode | Implemented, **not yet run** with a key | `backend/finagent/llm.py` |
| Multi-agent orchestrator (Phase 2) | Done, local | 6 specialists + report on a checkpointed dependency graph; durable tasks with idempotency, timeout, retry, cancellation, restart recovery |
| Single vs multi-agent benchmark | Done, local | `python -m evals.benchmark`; results in docs/EVALUATION.md |
| Recursive root-cause investigator (Phase 3) | Done, local | depth ≤ 3, budgets, repeated-query detection, evidence tree; finds PRC02 (corroborated) and Apple Pay → ISS06 (hypothesis) |
| Persistent monitor (Phase 3) | Done, local | dedup alerts, pause/resume, restart recovery (`kill -9` tested); recall 3/3 in-scope labels on a 14-day replay |
| Memory (Phase 3) | Done, local | procedural playbooks, semantic definitions, episodic findings recalled as unverified hints |
| Run management API | Done | `GET /api/runs`, `GET /api/runs/{id}/tasks`, `POST /api/runs/{id}/cancel`, `POST /api/runs/{id}/resume` |

**Local mode is clearly labelled.** Without Databricks or Claude credentials the app runs on DuckDB with a
deterministic stand-in instead of a model; `/api/health` and every answer report `mode`. Nothing here claims a
live integration that has not been run. Credentials will be supplied at the end of the build.

## Quick start (local mode, no credentials)

```bash
cd backend
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
make -C .. data          # 100k synthetic transactions -> backend/data/finagent.duckdb (~6 s)
make -C .. test          # 73 tests
make -C .. run           # http://localhost:8000
curl -sN localhost:8000/api/ask -H 'content-type: application/json' \
     -d '{"question":"Why did our card approval rate drop this week?","pattern":"single"}'
```

## Repository layout

```
backend/
  finagent/
    data/        generate.py (seeded generator), derive.py (PRD tables), medallion.py (bronze/silver/gold + DQ),
                 metrics.py (governed metric catalog), sql/gold.sql, store.py (DuckDB | Databricks SQL)
    tools/       typed read-only tools (no free-form SQL); every result carries query IDs + time window
    security/    identity (scoped HMAC tokens), gateway (policy, args, budgets, timeouts), guardrails, audit
    agents/      single.py (Pattern 1), orchestrator.py + specialists.py (Pattern 2)
    runtime/     graph.py (checkpointed DAG), tasks.py (durable task records + supervisor), checkpoints.py (SQLite / Postgres)
    quality/     rubric, grounding check, judge, confidence
  app/           FastAPI (SSE) + prototype visualiser
  evals/         run_eval.py (mlflow.genai.evaluate, 13 seed cases; 100+ in Phase 4), benchmark.py (single vs multi, latency)
  tests/         data foundation, single agent, orchestration, zero-trust controls
databricks/      jobs/01_land_bronze.py, jobs/02_build_silver_gold.py, sql/grants.sql
databricks.yml   Declarative Automation Bundle (foundation job + app)
docs/            ARCHITECTURE, IMPLEMENTATION_PLAN, DATA_MODEL, SECURITY, EVALUATION, DEMO_GUIDE, INTERVIEW_GUIDE
```

Read next: [docs/IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md) and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).
