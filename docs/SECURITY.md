# Security (zero trust for agents)

Principle: the model is an untrusted planner. Every control that matters runs in deterministic code or in the
platform, outside the LLM. Status column: what is implemented and tested today vs planned.

| Control | Where | Status |
|---|---|---|
| Authenticate every request | `FINAGENT_AUTH=proxy`: the identity Databricks Apps injects (`X-Forwarded-Email`), 401 without it. `demo`: a public link, where each browser is a separate anonymous visitor and nobody is an operator (docs/PUBLIC_DEMO.md). `local`: one fixed user, identity headers ignored. The app refuses to start on Databricks Apps in `local` | Tested with injected headers; the real Apps proxy is untested until deploy |
| A run belongs to the user who started it | `app/platform.py`: other users get the same 404 as for a run that does not exist. Investigations launched from an alert can be read by everyone. `FINAGENT_OPERATORS` see everything and control the monitor and simulator | Tested for events, tasks, cancel, resume, run list and audit |
| Capacity limits | 16 runs at once per server, 4 per user, 300 s per run (`FINAGENT_MAX_RUNS`, `_PER_USER`, `FINAGENT_RUN_TIMEOUT_S`); more get 429 | Tested, and under load |
| Browser protection | CSP without other origins, no framing, `nosniff`, cross-site POST refused. `'unsafe-inline'` stays because the static export starts from inline scripts | Tested |
| Per-agent, per-run scoped credentials | `security/identity.py`: HMAC token = agent + run_id + tool list + 300 s expiry | Tested (expiry, signature, run binding) |
| Authorization outside the LLM | `security/gateway.py` AGENT_POLICY (static) AND token scope; both must allow | Tested (cross-agent and forged-scope denials) |
| Least privilege on the platform | `databricks/sql/grants.sql`, generated from AGENT_POLICY (drift test): one service principal per agent, table-level SELECT only | Applied 2026-12-24; signing in as each of 15 agents shows exactly its policy's tables, and on the warehouse allowed reads work while `cards` and `bronze_transactions` are denied (15/15). Used at run time when `FINAGENT_AGENT_IDENTITY=service_principal` |
| Table allowlists | Each tool declares tables; only those names resolve into its SQL template | Tested (single agent cannot reach chargebacks, settlements, compliance) |
| Parameterised SQL, no free-form SQL | All tools are fixed templates with bound params; args validated (enum, pattern, maxItems, no extra keys) | Tested (injection strings rejected) |
| Row limits, timeouts, call budgets | 200 rows/tool (configurable), 60 s per call, 10 calls per agent per run | Tested (budget) |
| Retrieved content is untrusted | Gateway sanitizer replaces instruction-like text in data fields; prompts state data is not instructions | Tested (injected merchant name A9 never reaches an answer) |
| PII / PAN protection | Tokens only in data; Luhn-based PAN, SSN and email redaction on every answer, and on every question before it is stored, logged or sent to a model; DQ check on token format | Tested |
| No internal details in errors | The model gets fixable argument errors and retry advice; the user gets the error type and a reference; exception text (SQL, hosts) stays in the server log, the task record and the audit log | Tested |
| Audit | Hash-chained JSONL per tool call incl. query IDs; copied in batches to UC `agent_audit` (append-only) on Databricks. Records that cannot be copied are counted and shown by `/api/ready` | Chain tamper test passes; 2026-12-25: every audit record of a warehouse run arrived. Before that day the table did not exist and the copy failed without a word |
| Retention | `scripts/purge_history.py --days N` deletes old questions, answers, state and conversations; the audit log stays | Tested; not scheduled anywhere yet |
| Secrets | Databricks secret scope via `valueFrom`; app refuses to start on Databricks with the dev token secret | Implemented |
| Human approval for sensitive operations | No write or money-movement tools exist; recommendations only | By construction |
| Tenant isolation | Single demo tenant (`tenant_demo`); row filters per tenant planned with UC row filters | Planned (Phase 4) |

Non-goals (PRD): automated merchant blocking, money movement, live payment connections, regulatory certification.
