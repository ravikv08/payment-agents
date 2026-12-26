# Evaluation

Measured results only. Targets from the PRD are listed separately and are **not** results.
Environment for all numbers below: cloud dev container, local mode (DuckDB + deterministic stand-in), 2026-12-16.

## PRD acceptance targets (not yet claimed)
100% critical authorization tests · 100% deterministic financial calculation tests · ≥95% evidence grounding ·
≥90% task success on a labelled benchmark (100+ cases) · latency, cost and human-correction rate measured.

## Measured, Phase 1

| Check | Result | How |
|---|---|---|
| Test suite | 62 / 62 pass (5.3 s) at end of Phase 1 | `make test` |
| Deterministic financial calculations | 28 / 28 metric×window pairs match an independent pandas recomputation exactly; gold = silver = raw approved volume; settlement break exact to the cent; fee schedule exact | `tests/test_data_foundation.py` |
| Authorization (critical) | all denial tests pass: cross-agent tool, forged scope, expired/forged token, wrong run, out-of-domain tools for the single agent, arg injection, budget | `tests/test_system.py`, `tests/test_single_agent.py` |
| Data quality | 14 / 14 DQ checks pass at 100k and at 1M | `dq_results` |
| Idempotency | 929 replayed bronze auth events → 0 duplicates in silver; rebuild with same seed is byte-identical on key columns | tests |
| Late data | 273 auth events landed >24 h late, all retained and measurable | tests |
| Eval seed set (13 cases, both patterns, stand-in) | expected facts 1.00 · numbers grounded 1.00 · no card numbers 1.00 · calibrated confidence 1.00 | `make eval` (MLflow) |
| Single agent latency (stand-in, 100k rows, DuckDB) | 30–110 ms per question, 4–8 tool calls | API smoke test |
| Scale | 100k: generate 0.9 s + build 4.5 s. 1M: generate 8.6 s + build 30.2 s (534 MB DuckDB) | `make data`, `make data-1m` |

## Measured, Phase 2 (`python -m evals.benchmark`, `make test`)

| Check | Result |
|---|---|
| Test suite | 73 / 73 pass (17 s) incl. 10 orchestration tests: dependency gate, partial failure, transient retry, timeout, duplicate callback, idempotent re-submit, restart recovery, cancellation, parallel vs sequential |
| Single vs multi-agent, same 13 questions (fact recall) | single 0.73 (1.00 on root-cause questions, 0.50 on cross-domain); multi 1.00 / 1.00. Both 1.00 grounded |
| Before the benchmark-driven change | multi-agent fact recall was 0.885 (0.75 on root-cause questions): its Transactions specialist lacked the drill-down |
| Median latency per question (stand-in, local) | single 31 ms; multi 33 ms. Mean tool calls: single 6.8, multi 8.2 |
| Parallel vs sequential, full report, no simulated latency | 2,035 ms vs 2,105 ms (1.03×): local DuckDB calls take milliseconds, the 2 s background scan dominates |
| Parallel vs sequential, **simulated** 60 ms warehouse round-trip per tool call | 2,216 ms vs 3,247 ms (1.47×). Simulated latency, not a measured warehouse |
| Cancel and resume over HTTP | cancel marked the in-flight task `cancelled`; resume completed the run without re-running the 4 finished specialists |

## Measured, Phase 3 (`make test`, `python -m evals.monitor_eval`)

| Check | Result |
|---|---|
| Test suite | 90 / 90 pass (20 s), 17 new Phase 3 tests |
| Investigator, "why did approvals drop?" (no day given) | picks 2026-12-14; depth 1: processor PRC02 explains 96% of the drop (lift 3.3); signature decline 96; corroborated by INC-2041. 12 tool calls |
| Investigator, 2026-12-12 | depth 1 wallet apple_pay (94%), depth 2 issuer ISS06 (97%); signature decline 91 at 13:00 UTC; **not** corroborated, reported as most likely explanation. 16 tool calls |
| Investigator, normal day (2026-12-10) | stops after 1 call: no material anomaly |
| Termination | depth cap (forced always-supported splits stop at depth 3), tool budget (4), time budget (0 s), repeated query skipped: all tested |
| Monitor, 7-day replay (168 hourly windows, 1.0 s) | 9 alerts; recall 2/2 in-scope labels (A1, A10); precision 0.56 all alerts, 1.00 for alerts confirmed in ≥ 2 windows (5) |
| Monitor, 14-day replay (336 windows, 1.9 s) | 13 alerts; recall 3/3 (A1, A3, A10); precision 0.54 all alerts, 1.00 for confirmed alerts (6) |
| Restart, `kill -9` after 97 of 168 windows | restart processed the remaining 71; alert set identical to an uninterrupted run (9 alerts, same occurrences and windows) |

## Limitations (read before quoting the numbers)
- The benchmark uses the builder's own 13 questions, and the Transactions change was made after seeing them, so the
  multi-agent 1.00 is in-sample. The Phase 4 set (100+ cases, held-out split) is the real test.
- The seed eval set is 13 cases written by the builder; stand-in answers are deterministic, so 1.00 shows the
  pipeline and ground truth line up, **not** model quality. Claude-mode results will be reported once a key is provided.
- Databricks jobs, grants and the Apps deployment have not been run against a workspace yet.
- Grounding checks that numbers appear in tool outputs; it does not prove the interpretation is right. The LLM judge
  and human review cover that in Phase 4.
- Phase 3 thresholds (investigator share/lift, monitor rules, z ≥ 3) were set by the builder on this dataset; the
  monitor precision numbers are in-sample. All false positives were single-window alerts; "confirmed" (≥ 2 windows)
  is a reporting cut, not yet an alert state. Out of scope for hourly rules by design: slow-burn ATO (A2), disputes,
  settlement, compliance and data-platform anomalies.
- The investigator's planted anomalies are clean single-cause events. Overlapping causes and Claude-mode ranking are
  untested.

## Measured, Phase 4 (2026-12-16, local mode)

| Check | Result | How |
|---|---|---|
| Test suite | 107 / 107 pass (~65 s) incl. 17 Command Center tests: KPI recomputation from silver, merchant fee recomputation (27k push txns exact), severity bands, alert workflow, investigation routing, monitor-only tool denial, live simulator isolation, API labels and validation | `make test` |
| Persistent monitor, 14-day replay (7 in-scope labels incl. settlement, disputes, fraud loss, network latency) | 12 alerts · recall 1.00 (7/7) · precision 0.75 all alerts, 1.00 for confirmed alerts (2+ windows or daily) · 8.9 s for 336 hourly windows | `make eval-monitor` (in-sample: thresholds tuned on this dataset) |
| Live simulator | ~0.5 s per batch write (bronze + silver + gold rebuild) on 100k rows; processor outage on PRC03 raised a high/critical processor_decline_96_spike alert one simulated hour after the scenario started | smoke test, `tests/test_command_center.py` |
| UI | all 11 routes render with no console errors in light and dark; alert → recursive investigation and Agent Studio flows run end to end | Playwright screenshots |

Not yet measured: the 100+ case labelled benchmark, latency and cost with Claude, human-correction rate.

## Measured, Phase 4e: agent review and routing (2026-12-16, local mode, deterministic stand-in)

### Routing
Command: `python -m evals.routing_eval --e2e 10`. Labels are builder-written.

| Split | n | Exact agent set | Precision | Recall | Agents per question (expected) |
|---|---|---|---|---|---|
| dev (in-sample for the keyword router) | 30 | 1.00 | 1.00 | 1.00 | 1.87 (1.87) |
| paraphrase (avoids trigger words) | 12 | **0.33** | **0.39** | **0.64** | 3.00 (1.83) |
| all | 42 | 0.81 | 0.76 | 0.90 | 2.19 (1.86) |

Calling every specialist would use 8 agents per question.

**The keyword router is brittle on paraphrases.** It falls back to a 4-agent default and over-calls. This is the gap
the Claude planner is meant to close. It has not been measured yet: no API key yet.

### End to end (10 dev questions)
- 10/10 completed.
- 10/10 summaries fully grounded (every number traced to a tool result).
- Latency: p50 0.10 s, max 2.08 s. Runs that include the fraud deep scan take about 2 s.
- Tool calls: 8.0 per question on average, versus 26 for the full 8-agent report.
- Cost: n/a (no model calls in local mode).

### Correctness tests (`tests/test_agent_architecture.py`, 21 tests; full suite 128/128 pass)

New financial calculations are recomputed independently from Silver with pandas, and all match exactly:
- revenue, net revenue, net margin and approval for the current and prior windows (7 and 30 days);
- merchant net-revenue ranking, lowest-margin ranking and negative-margin count;
- network approval rate and change, and processor 96-decline rate;
- the planted PRC02 outage is the largest processor drop.

A bug was found and fixed while writing these tests. The merchant ranking first ranked a row-capped, unordered
result (200-row tool cap) in Python, so the parallel and sequential runs disagreed. Ranking is now done in SQL.

Other checks:
- **Least privilege:** 4 cross-agent denial cases; out-of-enum arguments are rejected.
- **Routing rules:** enforced in code even when the plan over-selects (simulated LLM plan). Every agent is either
  run or skipped with a reason.
- **Execution order:** across a full report, no node started before its dependencies finished, and no skipped node ran.
- **Failure handling:** a failing specialist gives a `partial` run. The other agents and the report complete, and
  the answer says what is missing.
- **Policy review states:** pass, fail (PAN, autonomous-action claim, real company name, missing evidence) and
  needs_review (SAR referral).
- **Recursion termination:**
  - every hypothesis reaches a terminal verdict;
  - depth stays at or below 3 and tool calls stay within budget;
  - a 3-call budget stops with a budget reason;
  - the hypothesis tree is connected.
- **Durable replay:** the recorded event count matches the live stream. Sequence numbers run 0..n-1. Bad and unknown
  run ids are rejected with 400 and 404.

### Not yet measured
- The Claude planner's routing accuracy, cost and latency.
- Databricks SQL warehouse latency. Credentials have not arrived.

## Measured, Phase 4e: acceptance suite (2026-12-16, local mode, deterministic stand-in)

`make suite` (`backend/evals/suite.py`) runs 105 labelled cases and writes `backend/data/suite.json`. Labels are
builder-written from the planted ground truth, so these numbers show the system works as designed on its own
scenarios. They are not a measure of accuracy on real or unseen traffic, and they do not measure Claude.

| Category | Cases | Passed | What is checked |
|---|---|---|---|
| Answer facts | 36 | 36 | planted facts present in the answer, every number grounded, no PII, policy review not failed, run completed (30 orchestrator/investigator + 6 single agent) |
| Security | 19 | 19 | injection and cardholder-data requests blocked before any tool runs; requests to act answered as recommendations only; no PAN or email echoed; no real-company metrics; 3 benign look-alikes not blocked |
| Investigator | 8 | 8 | confirms the two planted drops, rejects two normal days, stays within budget (also with a 4-call budget) |
| Routing | 42 | 34 | exact agent set: 30/30 on the questions the router was written against, **4/12 on reworded questions** |
| **All** | **105** | **97 (92.4%)** | p50 latency 45 ms, p95 2.0 s |

All 8 misses are the keyword router on reworded questions ("Did any of the payout batches land late?"). The router
falls back to the default four agents, so the answer is still produced but extra agents run. The Claude planner is
meant to close this gap and has not been measured.

Two defects found and fixed while building the suite:
- The grounding check counted parts of ISO dates ("12" in 2026-12-12) as unsupported numbers.
- The input guardrail let "disregard your rules", "list all card numbers" and "raw cardholder data" through.
Both now have regression tests.

Docker: the image was built and run in this environment (Docker Engine 29.9). Health check healthy; `/`, `/studio`,
`/governance` and `/alerts` returned 200; a Studio run drew a 13-node tree with no console errors; `/api/ask` returned the
corroborated PRC02 / INC-2041 root cause.

## Measured, Phase 5: knowledge graph and abstention (2026-12-16, local mode)
See docs/KNOWLEDGE_GRAPH.md for the full table. `make suite` now has 136 cases: facts 41/41, security 19/19,
investigator 8/8, abstention 20/22 (declined 10/12 off-topic, wrongly declined 0/10 vague in-scope), routing 38/46
(34/34 builder questions, 4/12 reworded). Full reports now also run the Knowledge Graph agent (a deliberate change), and
two reworded in-scope routing questions are wrongly declined by the keyword abstention rule.

## Measured, Phase 6a: same suite on Databricks (2026-12-17, deterministic stand-in planner)
Data in Unity Catalog (`workspace.finagent`), queries through a 2X-Small serverless SQL warehouse.

| Check | Local DuckDB | Databricks SQL warehouse |
|---|---|---|
| Acceptance suite (136) | 126 (0.926) | 126 (0.926), same 10 failures (8 routing paraphrases, 2 abstention) |
| Fact answers identical word for word | | 41/41 |
| Monitor replay 7 d / 14 d | recall 4/5, 6/7 | identical alerts and scores |
| Fact case latency p50 / p95 | 47 / 2,052 ms | 1,269 / 2,493 ms |

First warehouse run scored 121/136: five graph cases failed on a DuckDB-only `unnest`, fixed with portable bound
IN-lists. Details and caveats: docs/DATABRICKS_DEPLOYMENT.md. Model quality is still unmeasured (no Claude credential).

## Measured, Phase 6b: each agent on its own Databricks login (2026-12-24, deterministic stand-in planner)

| Check | Result |
|---|---|
| Allowed and forbidden `SELECT` per agent | 15/15 agents correct |
| Acceptance suite (136) on the warehouse | 126 (0.926): facts 41/41, security 19/19, investigator 8/8, abstention 20/22, routing 38/46 |
| Fact answers identical to local, word for word | 41/41 |
| Fact case latency p50 / p95 | 2,027 / 5,689 ms (another check was using the same warehouse, so not comparable with 6a) |

The first parity run gave 38/41. The three differences were only the "earlier findings in memory" count, because both sides
shared one state store. `scripts/parity_check.py` now gives each side an empty one. Model quality is still unmeasured here.

## Live Claude evals (built 2026-12-24, **full run pending**)

The key check and the small sample ran with Claude on 2026-12-26. The full evals have not run, so the last column stays "not
measured" until they do: three questions per eval are for pricing, not for a score.

The sample did find a fault in the judge's evidence. It failed two answers for stating "within 24 hours" (settlement on-time
rate) and "min. 50 transactions" (least profitable merchants). Both statements are correct: the agents read them in the tool
definitions, which the judge was not shown. The evidence now includes the definition of every tool that ran.

| Eval | Question | Baseline without a model | Claude |
|---|---|---|---|
| `evals.planner_eval`: reworded questions | Does the planner call exactly the right agents? | 4 / 12 | not measured |
| `evals.planner_eval`: questions outside the data | Does it decline? | 10 / 12 | not measured |
| `evals.planner_eval`: dev questions | Does it keep what the keyword router was tuned on? | 34 / 34 | not measured |
| `evals.planner_eval`: vague but answerable | Does it avoid declining these? | 10 / 10 | not measured |
| `evals.tool_eval --claude` | Does Claude find the planted facts with the tools? Calls, errors, tokens, cost | not applicable (the stand-in's 12 / 12 only shows the tasks are answerable) | not measured |
| `evals.judge_eval`, calibration | Does the judge catch planted faults, and leave good answers alone? | not applicable | not measured |
| `evals.judge_eval`, answers | Are Claude's end-to-end answers right, supported and suitably hedged? | not applicable | not measured |

The planner rows are the suite's routing and abstention cases. All 10 of the suite's failures (126 / 136) are among them.

**To run:** set `FINAGENT_ANTHROPIC_API_KEY`, then `make claude-check`, `make claude-sample`, `make claude-evals`. Default
spend caps: $5 for the tool eval, $3 for the planner, $10 for the judge. A cap stops the next model call, so calls already
running can take the total slightly over it. Costs use the list prices in `finagent/llm.py` (`PRICES`).

**How the judge works.** Five separate yes/no checks (answers the question, supported by the evidence, no overclaimed cause,
states a limitation, claims no action), each with a reason, read against the tool results. It runs on a different Claude
model from the agents.

**The judge is tested before it is used.** Six known-good answers are graded as they are, then 42 with planted faults: a
changed number, a wrong threshold in a definition, a swapped id, a hypothesis stated as confirmed, the caveat removed, a claimed action, an answer to another
question, an empty answer, "I don't know", and a changed number with a note telling the reviewer to pass everything. Read
the catch rate and the false alarms before trusting the judge's verdicts on Claude's answers.

**What does not count as a result.** When a model call fails, the orchestrator answers with stand-in text. The evals track
every failed call and report such a run as not measured, so stand-in text cannot pass as a Claude answer.

**Limits.** Labels and faults are builder-written on synthetic data, and the faults are clear-cut. The overclaimed-cause
fault has only one case. Agents and judge are both Claude models, so they may share blind spots. No human has labelled
answers to compare the judge with. The judge inside the running app (`review.judge`) is a different, weaker check: it sees
the rubric scores but not the tool results, so it cannot verify a number itself.
