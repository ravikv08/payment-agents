# FinAgent Intelligence

Governed AI agents for payments operations, built on Databricks and Claude, demonstrated on **synthetic data**
for a **hypothetical** push-to-card / account-to-account / card-issuing processor.

**[Try the live demo](https://payment-agents-five.vercel.app)**: no sign-up and no keys. It runs on synthetic data with the built-in rule-based
planner, not Claude ([how it is protected](docs/PUBLIC_DEMO.md)).

> TabaPay is used only as the inspiration for the demo client's business model. This project is not affiliated
> with, sponsored by, or endorsed by TabaPay, and contains no TabaPay data. All data is generated.

## Status (2026-12-26: public demo live; agents run locally and on Databricks; full Claude evaluation still to run)

| Area | State | Evidence |
|---|---|---|
| Synthetic data model (PRD section 03) | Done, local | 17 business tables + 4 ops tables, 500 merchants, 100k transactions, 12 labelled anomalies |
| Bronze → silver → gold, DQ, idempotency | Done, local (DuckDB) | 14/14 DQ checks pass; 929 replayed events absorbed; 273 late events visible |
| Governed metric catalog | Done | `backend/finagent/data/metrics.py`, rendered into `docs/DATA_MODEL.md` |
| Single Transaction Intelligence agent + API | Done, **local stand-in mode** | finds the planted processor outage and cites incident INC-2041 |
| Verified calculations, authorization, idempotency tests | Done | part of the test suite (`make test`) |
| Unity Catalog deploy + agents on a SQL warehouse | **Done** (2026-12-17): 54 tables in `workspace.finagent`; suite 126/136 on the warehouse, identical to local | `make dbx-deploy`, `make dbx-suite`, docs/DATABRICKS_DEPLOYMENT.md |
| Per-agent service principals + UC grants | **Applied** to the workspace; each agent sees only its own tables | `backend/scripts/provision_identities.py`, `verify_identities.py`, `databricks/sql/grants.sql` |
| MLflow tracing on Databricks | **Working**, traces read back from the workspace | `backend/finagent/tracing.py`, `backend/scripts/trace_check.py` |
| Data Chat (Genie lane) | Live in the workspace; 15/15 test questions match reference SQL (docs/DATABRICKS_DEPLOYMENT.md) | `backend/finagent/genie.py`, `frontend/app/data-chat/` |
| Spark foundation job + bundle | Written, **not yet run** | `databricks.yml`, `databricks/jobs/` |
| Claude mode | **Runs live** with a key (first run 2026-12-26). Only a three-question sample has been evaluated; the full evaluation has not run, so there is no Claude score yet | `backend/finagent/llm.py`, `make claude-sample` |
| Public demo | **Live** on Vercel since 2026-12-26: synthetic data, rule-based planner, no Claude or Databricks connection | https://payment-agents-five.vercel.app, docs/PUBLIC_DEMO.md |
| Multi-agent orchestrator (Phase 2) | Done, local | 10 specialists + report on a checkpointed dependency graph; durable tasks with idempotency, timeout, retry, cancellation, restart recovery |
| LangGraph engine (optional) | Done, local; same answers as the built-in engine, plus follow-up questions | `FINAGENT_ORCHESTRATOR=langgraph`, docs/LANGGRAPH.md |
| Single vs multi-agent benchmark | Done, local | `python -m evals.benchmark`; results in docs/EVALUATION.md |
| Recursive root-cause investigator (Phase 3) | Done, local | depth ≤ 3, budgets, repeated-query detection, evidence tree; finds PRC02 (corroborated) and Apple Pay → ISS06 (hypothesis) |
| Persistent monitor (Phase 3) | Done, local | dedup alerts, pause/resume, restart recovery (`kill -9` tested); recall 3/3 in-scope labels on a 14-day replay |
| Memory (Phase 3) | Done, local | procedural playbooks, semantic definitions, episodic findings recalled as unverified hints |
| Run management API | Done | `GET /api/runs`, `GET /api/runs/{id}/tasks`, `POST /api/runs/{id}/cancel`, `POST /api/runs/{id}/resume` |
| Commercial data model (Phase 4) | Done, local | Visa/Mastercard primary + Amex/Discover networks, 3 fictional sponsor banks, merchant pricing and fees, top-10 fictional clients with archetype labels, demo targets |
| Command Center API `/api/v1` (Phase 4) | Done, local | overview, trends, networks, merchants, fraud, settlement, impact-ranked alerts with workflow, briefing, governance, live simulator control + SSE |
| Command Center UI (Phase 4) | Done, local | Next.js static export served by FastAPI at `/`; 12 pages, light/dark and phone ([design system](docs/DESIGN_SYSTEM.md)); old visualiser at `/classic` |
| Agent review + Agent Studio tree (Phase 4e) | Done, local | +Network & Processor and Revenue agents, data-quality gate and policy review (code), code-enforced routing with skip reasons, interactive execution tree with replay; see docs/AGENT_ARCHITECTURE.md |
| Acceptance suite (Phase 4e) | Done, local | 136 labelled cases (`make suite`): facts 41/41, security 19/19, investigator 8/8, abstention 20/22, routing 38/46; see docs/EVALUATION.md |
| Docker image (Phase 4e) | Done, built and run | `docker compose up --build`; multi-stage (Next.js build → Python); health check, non-root user |
| Payments ontology + knowledge graph (Phase 5) | Done, local | ontology mapped to tables, graph built from it, 4 typed graph tools + Knowledge Graph agent, abstention, Neo4j export parity-checked; see docs/KNOWLEDGE_GRAPH.md |
| Tool design review | Done, local; Claude tool use sampled on 3 tasks, not scored | tools revised against Anthropic's tool-writing guide, `make tool-eval`; see docs/TOOL_DESIGN.md |
| Walkthrough: follow one request through every component | Done | `make trace Q="..."`, docs/WALKTHROUGH.md |
| Production readiness: quality gates, QA agent, access per user, limits, metrics (Phase 7) | Done, local and against the warehouse; only the keyless public demo is deployed | `make gate`, docs/QUALITY_GATES.md |
| Live ingestion simulator (Phase 4) | Done, local, **simulated** | `make live`; 5 incident scenarios; batches land in bronze → silver → gold on a private DB copy and trigger the monitor |

**Local mode is clearly labelled.** Without Databricks or Claude credentials the app runs on DuckDB with a
deterministic stand-in instead of a model; `/api/health` and every answer report `mode`. Nothing here claims a
live integration that has not been run.

## Quick start (local mode, no credentials)

Needs Python 3.11+ (`python3 --version`; on macOS: `brew install python@3.12`). Commands only, no inline comments,
so they paste cleanly into zsh:

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
make -C .. data
make -C .. test
make -C .. ui
make -C .. run
```
After a `git pull`, run the `pip install` and `make data` lines again: a new version can need new packages or tables.

Then open http://localhost:8000. `make data` builds 100k synthetic transactions (~8 s); `make test` runs the full suite;
`make ui` builds the Command Center (needs Node 20+; `brew install node`). Use `make live` instead of `make run`
to start the simulated live feed: batches land every 3 s and you can inject incidents from the Live Payment Health page.
For UI development run `make run` and `make ui-dev` side by side and open http://localhost:3000.

If `ANTHROPIC_API_KEY` or `FINAGENT_ANTHROPIC_API_KEY` is set in the terminal, the agents run on Claude and every question is
billed to that key; `/api/health` shows the mode. `FINAGENT_LLM=standin make run` always uses the built-in planner, at no cost.

### Or with Docker (no Python or Node needed)
```bash
docker compose up --build
```
Then open http://localhost:8000. The image generates the synthetic data at build time and runs in local mode.
Run history and the audit log live in the `finagent-data` volume (`docker compose down -v` resets them).
Behind a corporate proxy with its own CA: `docker build --secret id=extra_ca,src=/path/to/ca.pem -t finagent-intelligence:local .`

### As a public link
[docs/PUBLIC_DEMO.md](docs/PUBLIC_DEMO.md): a keyless copy for Vercel, with synthetic data, separate visitors and request limits.

## Repository layout

```
frontend/        Next.js + TypeScript Command Center (static export, served by FastAPI); app/<page>/page.tsx per screen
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
  evals/         run_eval.py (mlflow.genai.evaluate, 13 seed cases), suite.py (136 labelled cases), benchmark.py (single vs multi, latency)
  tests/         data foundation, single agent, orchestration, zero-trust controls
databricks/      jobs/01_land_bronze.py, jobs/02_build_silver_gold.py, sql/grants.sql
databricks.yml   Declarative Automation Bundle (foundation job + app)
docs/            ARCHITECTURE, IMPLEMENTATION_PLAN, DATA_MODEL, SECURITY, EVALUATION, DEMO_GUIDE, INTERVIEW_GUIDE
```

Read next: [docs/WALKTHROUGH.md](docs/WALKTHROUGH.md), [docs/IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md) and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).
