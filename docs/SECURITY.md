# Security (zero trust for agents)

Principle: the model is an untrusted planner. Every control that matters runs in deterministic code or in the
platform, outside the LLM. Status column: what is implemented and tested today vs planned.

| Control | Where | Status |
|---|---|---|
| Authenticate every request | Databricks Apps injects the signed-in identity (`X-Forwarded-Email`); locally a fixed `local-user` | Implemented (local); Apps path untested until deploy |
| Per-agent, per-run scoped credentials | `security/identity.py`: HMAC token = agent + run_id + tool list + 300 s expiry | Tested (expiry, signature, run binding) |
| Authorization outside the LLM | `security/gateway.py` AGENT_POLICY (static) AND token scope; both must allow | Tested (cross-agent and forged-scope denials) |
| Least privilege on the platform | `databricks/sql/grants.sql`, generated from AGENT_POLICY (drift test): one service principal per agent, table-level SELECT only | Applied 2026-12-24; signing in as each of 15 agents shows exactly its policy's tables, and on the warehouse allowed reads work while `cards` and `bronze_transactions` are denied (15/15). Used at run time when `FINAGENT_AGENT_IDENTITY=service_principal` |
| Table allowlists | Each tool declares tables; only those names resolve into its SQL template | Tested (single agent cannot reach chargebacks, settlements, compliance) |
| Parameterised SQL, no free-form SQL | All tools are fixed templates with bound params; args validated (enum, pattern, maxItems, no extra keys) | Tested (injection strings rejected) |
| Row limits, timeouts, call budgets | 200 rows/tool (configurable), 60 s per call, 10 calls per agent per run | Tested (budget) |
| Retrieved content is untrusted | Gateway sanitizer replaces instruction-like text in data fields; prompts state data is not instructions | Tested (injected merchant name A9 never reaches an answer) |
| PII / PAN protection | Tokens only in data; Luhn-based PAN and email redaction on every answer; DQ check on token format | Tested |
| No internal details in tool errors | The model gets fixable argument errors and retry advice; exception text (SQL, hosts) stays in the audit log | Tested |
| Audit | Hash-chained JSONL per tool call incl. query IDs; UC `agent_audit` (append-only) on Databricks | Chain tamper test passes; UC sink untested until deploy |
| Secrets | Databricks secret scope via `valueFrom`; app refuses to start on Databricks with the dev token secret | Implemented |
| Human approval for sensitive operations | No write or money-movement tools exist; recommendations only | By construction |
| Tenant isolation | Single demo tenant (`tenant_demo`); row filters per tenant planned with UC row filters | Planned (Phase 4) |

Non-goals (PRD): automated merchant blocking, money movement, live payment connections, regulatory certification.
