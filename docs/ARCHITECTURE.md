# Architecture

FinAgent Intelligence separates **what the model decides** (which question to ask the data next, how to explain it)
from **what deterministic code guarantees** (who may read what, how every number is computed, what gets recorded).

```
 Operator ─► FastAPI (SSE) ─► Pattern runner ──────────────────────────────────────────┐
              │ auth: Databricks Apps identity          │                                │
              │ input guardrail                          ▼                                │
              │                          ┌─ Model layer ──────────────────┐              │
              │                          │ Claude (Messages API, async     │  or labelled │
              │                          │ tools)  |  local stand-in       │  stand-in    │
              │                          └──────────────┬──────────────────┘              │
              │                                         │ tool_use(name, args)            │
              │                          ┌─ Tool gateway (zero trust, outside the LLM) ─┐ │
              │                          │ verify scoped token ─ run binding ─ policy   │ │
              │                          │ args schema ─ call budget ─ timeout          │ │
              │                          │ sanitize untrusted text ─ audit (hash chain) │ │
              │                          └──────────────┬──────────────────────────────┘ │
              │                                         │ templated, parameterised SQL     │
              │                          ┌─ Data layer ─▼───────────────────────────────┐ │
              │                          │ DuckDB (local)  |  Databricks SQL warehouse  │ │
              │                          │ bronze ─► silver ─► gold  (Unity Catalog)     │ │
              │                          └──────────────────────────────────────────────┘ │
              │                                                                            │
              └──────────► Quality: rubric + grounding + judge ─► answer, evidence, confidence
                           Observability: MLflow traces; audit JSONL + UC agent_audit
```

## Layers

| Layer | Phase 1 implementation | Scale path |
|---|---|---|
| Orchestration | Pattern 1 single agent (`agents/single.py`); Pattern 2 orchestrator on a checkpointed DAG (`runtime/graph.py`) with every specialist as a durable, supervised task (`runtime/tasks.py`) | Postgres (or Lakebase) via `FINAGENT_PG_DSN`; a queue worker can replace in-process asyncio without changing task semantics |
| Memory | Working memory = run findings; audit + checkpoints tables defined | Episodic (agent_runs/findings), semantic (metric catalog, policies), procedural (playbooks) in Phase 3 |
| Model | `llm.py`: Claude Opus 5.5, adaptive thinking, structured outputs, native async tools, server-side fallbacks | Per-agent effort tuning from eval data |
| Tools | 21 typed read-only tools; each declares its tables; results carry query IDs + window | Metric views in UC; same contracts |
| Data | Seeded generator → bronze JSON → silver (typed, dedup) → gold; same SQL locally and on Databricks | 1M locally (39 s measured), 10M via the Databricks job |
| Evaluation | Deterministic ground truth, grounding check, `mlflow.genai.evaluate` (13 seed cases) | 100+ cases, release gate (Phase 4) |
| Security | Scoped HMAC tokens, static policy, UC grants per agent principal, sanitizer, redaction, hash-chained audit | Per-agent service principals with OAuth M2M; Lakebase/Postgres state |

## Durable execution (Phase 2)

```
run ─► plan (checkpointed) ─► graph: ready nodes run concurrently ─► checkpoint after each node ─► report ─► review
                                  │
                                  └─ node = task record (idempotency key = hash(run, agent, inputs))
                                       queued ─► running ─► succeeded | failed | timed_out | cancelled
                                       timeout ─► retry transient errors (bounded, backoff) ─► first writer wins
```
Restart: `resume=True` (or `POST /api/runs/{id}/resume`) reloads the last checkpoint and the task table; finished
agents are restored, not re-run. Cancellation propagates to every in-flight task. A failed specialist yields a
`partial` run whose report names what is missing.

## Advanced patterns (Phase 3)

```
investigator:  metric_daily (confirm) ─► segment_breakdown × ≤4 dims ─► supported? ─► recurse with filter (depth ≤ 3)
                 └─ budgets: tool calls · wall time · tokens/cost · repeated-query set      └─ leaf: decline code + hour
                 ─► incident_log (corroborate) ─► findings → episodic memory (prior_unverified on recall)

monitor:       trigger (schedule | batch_landed) ─► state (cursor, paused) ─► window_kpis ─► 5 rules (+ z ≥ 3)
                 ─► upsert alert (dedup rule|entity|day, idempotent per window) ─► [escalate → investigator] ─► cursor
```

| Memory kind | Where | Used for | Never used for |
|---|---|---|---|
| Working | in-process run state | the current run | anything after the run |
| Episodic | `episodes`, `findings` (state store) | prior findings as hints, labelled `prior_unverified` | stating numbers |
| Semantic | metric catalog, decline codes, policies (`memory/store.py`) | definitions, retrieval | financial calculation |
| Procedural | `PLAYBOOKS` | which dimensions to test, thresholds | — |
| Checkpoints / monitor state | `checkpoints`, `tasks`, `monitor_state`, `monitor_alerts` | resume, restart recovery | — |

## Command Center (Phase 4)

```
 Next.js static UI (frontend/out, served at /) ──► /api/v1 (FastAPI, app/api_v1.py)
     │  SSE: /api/ask (agent runs), /api/v1/live/stream (batches)       │
     │                                                                  ├─ analytics.py   governed SQL over gold_* tables (query ids)
     │                                                                  ├─ alerts.py      monitor alerts + impact, severity, owner, action
     │                                                                  ├─ briefing.py    template briefing (no free-form model text)
     │                                                                  └─ live.py        simulator: private DB copy → bronze/silver/gold
     │                                                                                      └─ on each batch: Monitor("ops").run_until()
```
- Gold for dashboards: `gold_txn_hourly` (hour × merchant × sponsor bank × network × card category × processor × type),
  `gold_auth_latency_hourly` (p95 network latency excludes processor-side 96s), `gold_chargeback_daily`, `gold_settlement_daily`.
- Alerts are decided by deterministic rules (monitor), then sized: lost approvals vs the entity's own 7-day rate × average
  ticket × take rate, or disputed / unreconciled / fraud value. Delayed settlement funds are shown separately (not a loss).
- Health score = 100 − 15 per KPI off target − 6 per KPI >10% worse than baseline − 15/8/4 per active critical/high/medium alert.
- The simulator writes through a privileged `store.write()` path that agent tools cannot reach; agent queries still go
  through the read-only guard. Every API response carries `simulated: true`.
- Only decline/approval alerts escalate to the recursive investigator; others go to the owning team or the multi-agent team.

## Agent roster, routing and Agent Studio tree (Phase 4e)
See [AGENT_ARCHITECTURE.md](AGENT_ARCHITECTURE.md) for:
- the per-agent keep/add/merge review;
- the code-enforced routing rules;
- the topology event, the node states, durable event replay and the interactive tree.

In short:
- Two agents were added: Network & Processor, and Revenue & Profitability.
- Two deterministic control nodes were added: the data-quality gate and the policy review.
- The recursive investigator is now delegated by the orchestrator.
- No merchant agent and no data-quality agent were added.

## Key decisions

1. **Custom state machine by default, LangGraph as an option.** The graph is small, and we need checkpoint semantics we can test
   (restart recovery, idempotent node replays). `runtime/graph.py` is ~70 lines. LangGraph is a switchable second engine that adds follow-up questions; both give
   the same answers (docs/LANGGRAPH.md).
2. **Single schema with table-level grants (Phase 1).** Bronze, silver and gold live in one UC schema so local and
   Databricks SQL are identical. Agent principals are granted silver/gold tables only. Phase 4 option: split bronze
   into its own schema for defence in depth.
3. **Typed tools, never free-form SQL.** The model chooses tools and enum arguments; SQL text is fixed and reviewed.
   This is the main control against data exfiltration and prompt injection through the data path.
4. **Evidence-first answers.** Each tool result is stamped with `query_ids` (stable hash of SQL + params) and the
   business-time window, recorded in the audit log, and returned with the answer.
5. **Correlation is not causation.** The single agent tests competing hypotheses (processor vs issuer) and calls a
   cause "supported" only when an independent record (incident log) corroborates it.
6. **Tools are designed for the model that calls them.** Descriptions say when to use a tool, errors say how to fix the call,
   and results are shortened with a notice while the evidence trail keeps everything. See docs/TOOL_DESIGN.md.
7. **Labelled local mode.** Stand-in mode exists so the system is testable without credentials; it is reported in
   `/api/health` and in every answer and is never presented as a model.
