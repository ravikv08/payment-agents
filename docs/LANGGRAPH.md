# LangGraph as a second orchestrator

`FINAGENT_ORCHESTRATOR=langgraph`, or the Engine switch in Agent Studio, runs the multi-agent orchestrator on
[LangGraph](https://docs.langchain.com/oss/python/langgraph/overview). **The built-in engine stays the default.** Both engines call
the same stages (`OrchestratorRun` in `finagent/agents/orchestrator.py`), so agents, tools, grants, limits and checks are identical.

```mermaid
graph LR
  plan --> data_quality --> S["chosen specialists, in parallel"] --> join
  plan -.->|declined| done([end])
  join --> data_analysis --> report --> review --> done
  join --> report
```

## What it adds

- **Follow-up questions.** After "How is Apple Pay fraud over the last 7 days?" you can ask "and for Google Pay?". LangGraph saves the
  state of each conversation, which is the agents' short-term memory.
- **Only scope is reused.** A follow-up sees the last 10 questions with their agents, period and wallet, never their answers. Every
  figure is looked up again. The saved state does hold the latest run's results, so an interrupted run can continue.
- **Finer restart points.** State is saved after every step, including the plan, the data-quality gate and the report.

Long-term memory (past investigations, `finagent/memory/store.py`) is shared by both engines and unchanged.

## Measured 2026-12-25

Local synthetic data, deterministic stand-in planner (no Claude calls). `python scripts/compare_orchestrators.py`:

| Check | Built-in | LangGraph |
|---|---|---|
| 12 questions: answer, plan, scores and tool calls | reference | identical on 12 of 12 |
| 136-case suite | 126 | 126, the same 10 failures |
| Full 30-day report, median | 0.13 s | 0.17 s |
| Short question (settlement breaks), median | 17 ms | 46 ms |
| Saved state for a full report | 316 KB | 424 KB |

LangGraph added about 25 to 40 ms per run. Killing the process (`kill -9`) in the middle of a run and resuming repeated only the unfinished
agents, in both places tested. A traced run on Databricks MLflow had the same 41 spans and 27 tool calls on each engine.

## When to use which

| Prefer the built-in engine | Prefer LangGraph |
|---|---|
| Single questions, reports and alerts | Conversations with follow-ups |
| Few dependencies, small code to audit | A team that already uses LangGraph and its tools |

LangGraph works in steps: data_analysis waits for all parallel specialists, while the built-in engine starts it as soon as fraud and
disputes are done. With a slow unrelated specialist, LangGraph would finish later.

## Safety

- A conversation can be continued or resumed only by the user who started it.
- Saved state is plain data. Loading it cannot rebuild arbitrary Python objects.
- LangGraph can send traces to LangSmith when a shell variable enables it. That is switched off here; traces go to MLflow.
- Runs have a fixed step limit, and one conversation answers one question at a time within a server process.

## Storage

SQLite: a file next to the run store, `data/checkpoints.langgraph.db`. Postgres (`FINAGENT_PG_DSN`, needs the `postgres` extra): a separate
`langgraph` schema, because LangGraph and this app both have a table named `checkpoints`. Conversations are kept until
`scripts/purge_history.py` removes the old ones. Nothing runs it on a schedule yet.

## Limits

- Follow-ups with Claude as the planner are implemented but not measured. The stand-in uses a narrow rule: a follow-up names a new topic,
  period or wallet. Other wording is treated as a new question.
- On the SQL warehouse only one conversation (a question and its follow-up) was compared: the same answers as locally.
- With several server processes, two questions sent to one conversation at the same moment are not blocked.
