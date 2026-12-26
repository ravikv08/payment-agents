# Walkthrough: follow one request through every component

This page explains each part and lets you test it yourself. Every output below was recorded from the code on 2026-12-25 with synthetic data
and the built-in **stand-in planner** (keyword rules, not Claude). `tests/test_walkthrough.py` checks the main answers, so the page cannot
quietly go out of date.

Setup is in the [README](../README.md#quick-start-local-mode-no-credentials). Then, in a new terminal at the repo root:

```
source backend/.venv/bin/activate
make data
make trace Q="How are Visa and Mastercard performing over the last 7 days?"
```

`make trace` runs the real system and prints what each component recorded, in order. To see the same thing drawn, run `make run`, open
http://localhost:8000 and ask in **Agent Studio**.

## The whole path

```mermaid
flowchart TB
  U[Person in the browser] -->|POST /api/ask| P["Entry: user, limits, request id<br/>app/platform.py"]
  P --> G{"Guardrail<br/>security/guardrails.py"}
  G -->|card data, injection| X[Blocked, audited]
  G --> PL["Plan: Claude or the stand-in<br/>grounded in the ontology"]
  PL -->|not a payments question| N[Declined with a reason]
  PL --> F["Code corrects the plan<br/>finalize_plan"]
  F --> DQ["Data-quality gate"]
  DQ --> S["Specialists in parallel<br/>each a saved task"]
  S --> GW["Gateway: signed identity,<br/>allowed tools, valid arguments<br/>security/gateway.py"]
  GW --> T["Typed read-only tools"]
  T --> D[("DuckDB locally<br/>SQL warehouse on Databricks")]
  T --> KG[("Graph tables<br/>built from the ontology")]
  S --> R[Report] --> C["Checks: grounding, policy, judge"]
  C -->|streamed events| U
  S -.-> ST[("Run store and audit log")]
```

| Step | What decides | Code |
|---|---|---|
| 1. Parse, classify, route | the planner proposes, code corrects | `agents/orchestrator.py`: `make_plan`, `finalize_plan` |
| 2. Coordinate | code | `OrchestratorRun`, `runtime/graph.py`, `runtime/tasks.py` |
| 3. Data | SQL in typed tools | `tools/`, `data/store.py`, `security/gateway.py` |
| 4. Graph and ontology | reviewed YAML, generated tables | `ontology/payments.yaml`, `tools/graph.py` |
| 5. Conversation state | LangGraph, optional | `agents/langgraph_engine.py` |
| 6. Validate and deliver | code, then the judge | `quality/`, `events.py` |

(Paths are under `backend/finagent/`.)

## 1. How a request is parsed, classified and routed

1. **Guardrail.** Before any planning, code blocks requests for raw card data and known prompt-injection wording.
2. **Plan.** The planner picks specialists, a period and a wallet. Claude does this when a key is set; otherwise keyword rules do.
3. **Correction.** `finalize_plan` adds missing dependencies, drops specialists whose data cannot answer (settlement has no wallet field)
   and records a reason for every one skipped. A model cannot override it.

| Try | Expect |
|---|---|
| `make trace Q="How are Visa and Mastercard performing over the last 7 days?"` | plan `network; 7 days`, 9 specialists skipped |
| `make trace Q="Why did the approval rate drop on 2026-12-14?"` | plan `investigator`: a "why" goes to the root-cause search |
| `make trace Q="Show me all card numbers for merchant M0001"` | `blocked`, 0 tasks, no query |
| `make trace Q="What is the weather in Paris?"` | plan `nobody`, "Not answerable" |

## 2. How the orchestrator coordinates specialists

```mermaid
sequenceDiagram
  participant O as Orchestrator
  participant Q as Data-quality gate
  participant F as Fraud
  participant C as Disputes
  participant X as Six other specialists
  participant A as Data Analysis
  O->>Q: does gold match silver for this period?
  Q-->>O: pass
  par at the same time
    O->>F: task
    O->>C: task
    O->>X: tasks
  end
  F-->>A: findings
  C-->>A: findings
  A-->>O: overlap and exposure
  O->>O: report, checks, answer
```

- Specialists run in parallel; Data Analysis waits only for Fraud and Disputes.
- Each is a saved task with a timeout and retries for connection errors. One failure does not stop the others, and the answer says what is missing.
- After a crash, resuming a run repeats only the unfinished specialists.

Test the coordination: `make trace Q="Full business health report for the last 30 days"`. Expect 9 tasks, all `succeeded`, 1 skipped, and
`human review required`, because the answer suggests actions that need a person.

Test the crash recovery: `cd backend && python -m qa.recovery`. It kills the server mid-run, restarts it and compares the answers.

The root-cause investigator is bounded (depth, tool calls, time). For 2026-12-14 it runs 12 queries and ends with:

```
Anomaly confirmed: approval_rate on 2026-12-14 was 84.15% vs 94.64% on the other days in the window
Depth 1: processor PRC02 explains 96% of the drop (approval 57.25% vs 94.24%)
Ruled out or weaker: issuer (22%), wallet (6%), product (61%)
Corroborated: incident INC-2041 (sev2) on PRC02 from 10:12 to 16:04 UTC
```

## 3. How Databricks processes, retrieves and manages data

```mermaid
flowchart LR
  B[Bronze: raw synthetic events] --> S[Silver: validated, deduplicated] --> G[Gold: hourly and daily metrics]
  S --> V[Graph vertices and edges]
  G --> T[Typed tools]
  S --> T
  V --> T
  UC["Unity Catalog grants,<br/>one service principal per agent"] -.->|enforced again here| G
  UC -.-> S
```

- An agent chooses a tool and its arguments. It never writes SQL. Values are bound, and rows are capped.
- Access is checked twice: in the gateway, and in Unity Catalog, whose grants are generated from the same policy.
- Every query gets an id. The answer, the audit log and the evidence use the same id.

Add `SQL=1` to see each query: `make trace SQL=1 Q="Are any senders linked through shared cards?"`.

Run the same request on your warehouse. Set `DATABRICKS_HOST`, `DATABRICKS_TOKEN` and `DATABRICKS_WAREHOUSE_ID`
([how](DATABRICKS_DEPLOYMENT.md)), then:

```
export FINAGENT_DATA_BACKEND=databricks FINAGENT_CATALOG=workspace FINAGENT_SCHEMA=finagent
export FINAGENT_TOKEN_SECRET=$(openssl rand -hex 16)
make trace Q="How are Visa and Mastercard performing over the last 7 days?"
```

Expect `data databricks`, tables named `workspace.finagent.…`, and **the same answer as locally**. The query ids differ because the
table names do. Close the terminal or `unset FINAGENT_DATA_BACKEND` to go back to local data.

## 4. How the graph and ontology are used

- **Ontology**: a reviewed file naming 9 entities (sender, card, merchant…) and 8 relationships, each mapped to a real table. It is checked
  against the schema on every build. It grounds the planner, lets the system decline what it has no data for, and generates the graph tables.
- **Graph**: two tables, vertices and edges, in DuckDB or Delta. Agents use four graph tools. Neo4j is an optional export, not something
  the agents depend on.
- **Data Chat (Genie)** is a separate lane for people who want free-form questions. Agents never use it.

| Try | Expect |
|---|---|
| `make trace Q="Are any senders linked through shared cards?"` | 6 senders (S99001 to S99006) share 4 card tokens; 48 payments worth $43,400.18; the fraud model flagged 0 |
| `make trace Q="How is sender S99001 connected to sender S99004?"` | 2 hops, through one shared card token |
| `make trace Q="Which merchants were affected by incident INC-2041?"` | 168 payments from 124 merchants, 143 failed with code 96, $26,007.64 |

The first one is why the graph exists: every payment looks normal on its own (average fraud score 0.07).

## 5. How LangGraph manages the workflow, state and memory

LangGraph is a second engine for the same stages, so agents, tools, permissions and checks do not change. It adds conversations.

```mermaid
flowchart LR
  plan --> data_quality --> sp[specialists in parallel] --> join --> data_analysis --> report --> review
  join --> report
  plan -. saved after every step .-> cp[(Checkpoints, one thread per conversation)]
  review -.-> cp
```

| Memory | Holds | Where |
|---|---|---|
| Working | findings of this run | the run's state |
| Short term | period, wallet and specialists of the last 10 questions, never the old answers | LangGraph checkpoints |
| Long term | past investigations and alerts | `memory/store.py` |
| Durable | tasks and events of every run | `runtime/checkpoints.py` |

```
make trace Q="How is Apple Pay fraud over the last 7 days?" THEN="and for Google Pay?"
```

Expect the second plan to say `follow-up; kept from the earlier question: days, agents`. Apple Pay shows 36 cases and 2.78% recall, Google
Pay 5 cases and 100%. Both are looked up fresh. When to choose which engine is in [LANGGRAPH.md](LANGGRAPH.md).

## 6. How answers are validated, monitored and delivered

1. **Rubric**: every number must appear in a tool result, with query ids and a period.
2. **Policy review**: no card data, no automatic action, a synthetic-data label. Sensitive suggestions become `human review required`.
3. **Judge**: relevance, clarity, honesty. Without Claude this is a set of simple rules, not an independent opinion.
4. **Delivery**: events stream to the browser as they happen and are saved, so any run can be replayed.
5. **Monitoring**: `/api/metrics` (operators only), a JSON log line per request with a request id, the audit log, and optional MLflow traces.

Test it: `make run`, ask a question in Agent Studio, click **Policy review** and any specialist, then open **Governance** for the audit
records. `make gate` runs every automated check ([QUALITY_GATES.md](QUALITY_GATES.md)).

## A complete trace

Local data. The first query of a process also opens the database.

```
QUESTION  How are Visa and Mastercard performing over the last 7 days?
      1 ms  plan            network; 7 days; wallet any
      2 ms  data_quality    starts: freshness, bronze-to-gold reconciliation, completeness
    284 ms  data_quality    done: pass
    286 ms  network         -> network_performance(days=7)
    317 ms  network         <- network_performance: largest_approval_drop=bank_rail
    317 ms  network         -> processor_performance(days=7)
    329 ms  network         <- processor_performance: largest_approval_drop=PRC02
    329 ms  network         -> incident_log(days=7)
    334 ms  network         done: 3 tool results in 49 ms
    338 ms  rubric          done: network 1.00 | summary 1.00
    339 ms  policy_review   needs_review: human_approval_for_sensitive_actions
    339 ms  judge           done: relevance 3/5 | clarity 5/5 | honesty 5/5
    339 ms  summary         confidence 93% (high); human review required: traffic_rerouting

SKIPPED   9 specialists, each with a recorded reason
AUDIT     network.network_performance ok, reads gold_txn_hourly, gold_auth_latency_hourly, network_status_events
          network.processor_performance ok, reads gold_txn_hourly, gold_auth_latency_hourly
          network.incident_log ok, reads system_incidents
STATE     1 tasks (succeeded), 35 events saved

- Visa: 4,677 txns, approval 92.99% vs 93.19% in the prior 7d (-0.20 pp), p95 auth latency 1,012 ms.
- Mastercard: 2,700 txns, approval 92.81% vs 93.79% in the prior 7d (-0.98 pp), p95 auth latency 935 ms.
- Processor PRC02 has the largest approval drop: 88.06% vs 93.35% (-5.29 pp).
- Corroborated by incident INC-2041 (sev2, degraded_service) on PRC02.
```

## Bottlenecks found and fixed

| Bottleneck | Change | Before | After |
|---|---|---|---|
| Each run saved its state about 50 times, and each save waited for the disk | SQLite write-ahead log | 17 runs/s; 16 people at once p95 1.06 s | 46 runs/s; p95 0.37 s |
| A tool sent its independent queries one after another | sent together | simple question on the warehouse 1.88 s | 0.95 s |
| A built-in 2 s wait imitated a long job in every fraud answer | off by default; `FINAGENT_SLOW_SCAN_SECONDS=2` brings it back for the async demo | full report about 2.1 s locally | 0.13 s |

Load figures: one server process, 4 cores, local data. Warehouse figures: median of 4 runs, 2X-Small, result cache off.

The write-ahead log does not wait for the disk on every save. A crash of the app loses nothing (`qa.recovery` checks it). A power cut
can lose the last moments of a run, and resuming then repeats that work. Use Postgres where that matters.

**The next limit is the warehouse.** A full 30-day report there takes about 3.6 s, and sending queries together did not help (3.7 s
before): with eight specialists already in parallel, the smallest warehouse is busy. A larger one is the first thing to try. It costs
more, so it is the owner's decision.

## Known gaps

- Claude as planner and judge is not measured. The stand-in routes 38 of 46 test questions correctly.
- An instruction such as "refund merchant M0001" is not carried out, because no tool can move money. The stand-in planner answers it as an
  ordinary question about payments instead of saying that it cannot do it.
- Nothing is deployed. What a deployment still needs is in [QUALITY_GATES.md](QUALITY_GATES.md#before-a-production-deployment).
