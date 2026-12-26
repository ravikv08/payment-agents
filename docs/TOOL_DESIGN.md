# Tool design

How the agents' tools are designed for a model to use, which decisions come from Anthropic's article
[Writing effective tools for agents](https://www.anthropic.com/research/writing-tools-for-agents), and which are ours.
Code: `backend/finagent/tools/`. Eval: `python -m evals.tool_eval`. Tests: `backend/tests/test_tool_design.py`.

## Audit and decisions

| Article guidance | What the audit found | Decision |
|---|---|---|
| Fewer tools, no overlap | `daily_trend` duplicated `metric_daily` with fewer options, and only unused code called it | Removed. `metric_daily` now also returns approved USD per day and the median day. 29 tools remain, 27 of them offered to a model |
| Describe a tool as you would to a new colleague | Descriptions said what a tool returns, rarely when to use it; several parameters had no description | Every description says when to use the tool, its limits, and which tool to use instead where two are close. A test checks that a description never points to a tool the reader is not granted |
| Errors should say how to fix the call | "days must be one of [...]" at best; timeouts produced an empty message; internal exceptions, which can contain SQL, went to the model as they were | All problems reported at once, with the value received, what is accepted, a close match and a working example. Timeouts and outages say whether to retry. Internal details stay in the audit log |
| Return only high-signal context; offer a `response_format` | Results carried cents next to dollars, plus table names; a 90-day series was sent in full | `response_format`: `concise` or `detailed`. The choice only affects the copy the model reads |
| Paginate or truncate with sensible defaults, and say so | Queries were cut at 200 rows without any sign | A cut-off result says so. One result is capped at 16,000 characters (`FINAGENT_MAX_TOOL_RESULT_CHARS`), and `_notes` says how to get the rest |
| Evaluate with realistic multi-step tasks and a held-out set | Evals covered answers and routing, not tool use | `evals/tool_eval.py`: 12 tasks (7 dev, 5 held out); records accuracy, calls, repeated calls, errors, tokens and runtime |
| Namespace tools by service and resource | Names are partly prefixed (`chargeback_*`, `graph_*`), others are not (`top_merchants`) | **Not changed.** Each agent sees at most 6 tools from one domain, and the article says the effect of naming varies and should be measured. Decide when the tools are exposed together through MCP |
| Consolidate steps that are always chained | `chargeback_rate`, `_reasons` and `_merchants` are usually called together | **Not changed.** They can run in parallel, and Data Analysis reads each result separately. Revisit with call counts from Claude runs |

## Decisions that are ours, not the article's

- **Full evidence, short context.** The gateway result stays complete for the audit trail, the grounding check, downstream
  agents and the UI. Only the copy sent to the model is shortened (`tools/presentation.py`). One consequence: the grounding
  check accepts a number that is in the full result even if the model saw the short version.
- **`response_format` never reaches the gateway.** It is removed before authorization and validation, so it cannot affect
  what an agent may read.
- **Strict schemas without `maxItems`.** Strict tool use
  [answers array limits with a 400](https://platform.claude.com/docs/en/build-with-claude/structured-outputs/schema-rules),
  and `metric_daily` and `segment_breakdown` had one, so by the documentation the Transactions agents could not have run with
  Claude. The limit is now stated in the description and enforced by the gateway.
- **Empty is not zero.** An empty window used to report 1 decline, 1 screening or 1 transaction (a divide-by-zero guard that
  leaked into the result). It now reports 0, and drill-down and graph tools say what to check.
- **No planted answers in definitions.** Examples use ids and dates that are not in `ground_truth.json`, so Claude cannot
  score on the eval by repeating an example. A test enforces it.
- **Lists that another agent joins ask for 10 rows or more.** `cross_signal_overlap` compares the fraud and chargeback
  merchant lists; with 5 rows each it finds 3 shared merchants on the 30-day data, with 10 it finds 4.
- **One result per call and message.** A slow tool is answered with `running` and its result follows later. If it finishes
  while the other tools of the same response still run, its result replaces the `running` one, because the API rejects two
  results for one call in a message. The scripted client in the tests enforces that rule.
- **Unchanged:** agent permissions, read-only access, typed arguments, call budgets, sanitizing and audit. Removing
  `daily_trend` changes no table grant.

## Measured (2026-12-23, local mode, 100k synthetic transactions)

| Check | Before | After |
|---|---|---|
| Malformed calls whose error names the argument and an accepted value (12 cases; the appended example does not count) | 4 / 12 | 12 / 12, each with an example that works when sent |
| Tool results in context, standard 30-day plan, 9 agents | 42,335 characters | 34,501 (19% less) |
| 90-day approval trend | 4,839 (`metric_daily`), 8,276 (`daily_trend`) | 1,338 concise, 6,561 detailed |
| Tool definitions, 9 agents | 21,691 characters | 34,729 (60% more) |
| Definitions plus results, 9 agents | 64,026 characters | 69,230 (8% more) |
| Planted facts still present in the concise view | n/a | 15 / 15 |

**Total context went up slightly on short plans.** Clearer definitions cost more than shorter results save at 30 days;
long windows and large lists come out ahead. The bet is that clearer definitions prevent wrong and repeated calls, which
only a Claude run can show. Characters are used because token counting needs an API key; 4 characters per token is a rough guide.

## Not measured

How well Claude uses these tools. No Claude credential was available, so the loop was tested with scripted responses, and
the 12 / 12 task result in offline mode comes from the deterministic stand-in: it shows that the tasks can be answered.
To measure (billed to the key in use):

```
cd backend && python -m evals.tool_eval --claude --limit 3 --max-usd 2   # a priced sample
cd backend && python -m evals.tool_eval --claude
```

Then read the transcripts, change descriptions using the dev tasks only, and report the held-out score. Tasks and labels
are builder-written.
