# FinAgent Intelligence

Governed AI agents for payments operations, built on Databricks and Claude, demonstrated on **synthetic data**
for a **hypothetical** push-to-card / account-to-account / card-issuing processor.

> TabaPay is used only as the inspiration for the demo client's business model. This project is not affiliated
> with, sponsored by, or endorsed by TabaPay, and contains no TabaPay data. All data is generated.

## Status (Phase 1 of 4, PRD week 1: foundation)

| Area | State | Evidence |
|---|---|---|
| Synthetic data model (PRD section 03) | Done, local | 17 business tables + 4 ops tables, 500 merchants, 100k transactions, 12 labelled anomalies |
| Bronze → silver → gold, DQ, idempotency | Done, local (DuckDB) | 14/14 DQ checks pass; 929 replayed events absorbed; 273 late events visible |
| Governed metric catalog | Done | `backend/finagent/data/metrics.py`, rendered into `docs/DATA_MODEL.md` |
| Single Transaction Intelligence agent + API | Done, **local stand-in mode** | finds the planted processor outage and cites incident INC-2041 |
| Verified calculations, authorization, idempotency tests | Done | 62 tests passing (`make test`) |
| Databricks foundation job + bundle + UC grants | Written, **not yet run** on a workspace | `databricks.yml`, `databricks/jobs/` |
| Claude mode | Implemented, **not yet run** with a key | `backend/finagent/llm.py` |
| Multi-agent orchestrator (Phase 2) | Prototype present (v0.1), to be hardened | `backend/finagent/agents/orchestrator.py` |

**Local mode is clearly labelled.** Without Databricks or Claude credentials the app runs on DuckDB with a
deterministic stand-in instead of a model; `/api/health` and every answer report `mode`. Nothing here claims a
live integration that has not been run. Credentials will be supplied at the end of the build.

## Quick start (local mode, no credentials)

```bash
cd backend
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
make -C .. data          # 100k synthetic transactions -> backend/data/finagent.duckdb (~6 s)
make -C .. test          # 62 tests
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
    agents/      single.py (Pattern 1), orchestrator.py + specialists.py (Pattern 2 prototype)
    runtime/     durable DAG + checkpoints (SQLite local / Postgres) for Phase 2-3
    quality/     rubric, grounding check, judge, confidence
  app/           FastAPI (SSE) + prototype visualiser
  evals/         mlflow.genai.evaluate harness (13 seed cases; 100+ in Phase 4)
  tests/         data foundation, single agent, zero-trust controls
databricks/      jobs/01_land_bronze.py, jobs/02_build_silver_gold.py, sql/grants.sql
databricks.yml   Declarative Automation Bundle (foundation job + app)
docs/            ARCHITECTURE, IMPLEMENTATION_PLAN, DATA_MODEL, SECURITY, EVALUATION, DEMO_GUIDE, INTERVIEW_GUIDE
```

Read next: [docs/IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md) and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).
