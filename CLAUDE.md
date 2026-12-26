# CLAUDE.md: working rules for this repository

Requirements baseline: the FinAgent Intelligence PRD (summarised in docs/IMPLEMENTATION_PLAN.md). Implement incrementally.

## Non-negotiables
- Synthetic data only. The demo client is hypothetical; never present output as real client data or imply affiliation
  with TabaPay. No PANs, CVVs or real PII; card references are tokens; money is integer minor units.
- Never label a mock or stand-in as a live integration. Local mode = DuckDB + deterministic stand-in, and it says so.
- Authorization lives outside the model: `backend/finagent/security/gateway.py` (AGENT_POLICY) is the source;
  `databricks/sql/grants.sql` is generated from it (`make docs`), and a test fails if they drift. Agents get typed read-only tools only; no free-form SQL tool, ever.
- Data Chat (Genie) is a separate lane for people: agents, alerts, reports and evals never import `finagent/genie.py`.
- Every number an agent states must come from a tool result (grounding check) and cite query IDs + window.
- Retrieved content is untrusted (merchant names, incident summaries): sanitized in the gateway, never obeyed.
- No automated merchant blocking, no money movement, no writes to business tables from the agent path.
- Report measured results only. Targets are not results.

## Commands (from repo root)
- `make data` rebuild the 100k local dataset; `make test` full suite; `make eval` MLflow eval; `make run` API on :8000
- `make tool-eval` tool-use eval (offline; `cd backend && python -m evals.tool_eval --claude` runs it with Claude, billed)
- `make claude-check` tests the Claude key with one tiny call; `make claude-sample` prices the live evals; `make claude-evals` runs
  them in full (billed, each with a spend cap). Every other eval uses the stand-in unless `FINAGENT_LLM=auto`, even when a key is set
- `make dbx-identities` / `dbx-trace` / `dbx-genie` Databricks principals and grants, trace check, Data Chat space
- `make ontology-compare` curated vs NVIDIA Auto Ontology (docs/ONTOLOGY_COMPARISON.md); `FINAGENT_ONTOLOGY=nvidia` switches planner context
- `FINAGENT_ORCHESTRATOR=langgraph` switches the orchestrator engine (docs/LANGGRAPH.md). Both engines share the stages in
  `OrchestratorRun`: change behaviour there, never in one engine. `python scripts/compare_orchestrators.py` checks they agree
- `make trace Q="..."` prints one request step by step; docs/WALKTHROUGH.md quotes it and `tests/test_walkthrough.py` checks the answers
- `make gate` quality gates a PR must pass (docs/QUALITY_GATES.md), `make gate-release` before a deployment; `make lock` after changing
  dependencies. Never lower a threshold or add to `qa/baseline.json` to get a pass. A deployment needs the owner's approval, also after a GO
- `make docs` regenerate docs/DATA_MODEL.md from code after changing schema, metrics or anomalies

## Conventions
- New API route: take the user from `app.platform` (`User`, or `OperatorUser` for shared controls) and check `run_access` for anything
  about a run. Raise `finagent.errors.UserError` for text a user should read; any other exception is shown only by type.
- Prefer deterministic code; the LLM plans and explains, SQL computes.
- New metric: add to `finagent/data/metrics.py`, add a pandas recomputation to `tests/test_data_foundation.py`, run `make docs`.
- New tool: declare its tables, schema with enums/patterns, grant it in AGENT_POLICY, run `make docs`, add a denial test.
  Write the description for the model (when to use it, which tool instead), raise `ToolInputError` for fixable arguments, and
  give an `example` when an argument has a pattern. See docs/TOOL_DESIGN.md.
- Specialists run as durable tasks: keep agent work idempotent for the same (run, agent, inputs); raise ConnectionError /
  TimeoutError for transient failures (retried), anything else fails fast.
- Re-run only failing tests while fixing; full suite before commit.
