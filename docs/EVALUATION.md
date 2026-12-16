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

## Limitations (read before quoting the numbers)
- The benchmark uses the builder's own 13 questions, and the Transactions change was made after seeing them, so the
  multi-agent 1.00 is in-sample. The Phase 4 set (100+ cases, held-out split) is the real test.
- The seed eval set is 13 cases written by the builder; stand-in answers are deterministic, so 1.00 shows the
  pipeline and ground truth line up, **not** model quality. Claude-mode results will be reported once a key is provided.
- Databricks jobs, grants and the Apps deployment have not been run against a workspace yet.
- Grounding checks that numbers appear in tool outputs; it does not prove the interpretation is right. The LLM judge
  and human review cover that in Phase 4.
