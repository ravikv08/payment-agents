# Evaluation

Measured results only. Targets from the PRD are listed separately and are **not** results.
Environment for all numbers below: cloud dev container, local mode (DuckDB + deterministic stand-in), 2026-12-16.

## PRD acceptance targets (not yet claimed)
100% critical authorization tests · 100% deterministic financial calculation tests · ≥95% evidence grounding ·
≥90% task success on a labelled benchmark (100+ cases) · latency, cost and human-correction rate measured.

## Measured, Phase 1

| Check | Result | How |
|---|---|---|
| Test suite | 62 / 62 pass (5.3 s) | `make test` |
| Deterministic financial calculations | 28 / 28 metric×window pairs match an independent pandas recomputation exactly; gold = silver = raw approved volume; settlement break exact to the cent; fee schedule exact | `tests/test_data_foundation.py` |
| Authorization (critical) | all denial tests pass: cross-agent tool, forged scope, expired/forged token, wrong run, out-of-domain tools for the single agent, arg injection, budget | `tests/test_system.py`, `tests/test_single_agent.py` |
| Data quality | 14 / 14 DQ checks pass at 100k and at 1M | `dq_results` |
| Idempotency | 929 replayed bronze auth events → 0 duplicates in silver; rebuild with same seed is byte-identical on key columns | tests |
| Late data | 273 auth events landed >24 h late, all retained and measurable | tests |
| Eval seed set (13 cases, both patterns, stand-in) | expected facts 1.00 · numbers grounded 1.00 · no card numbers 1.00 · calibrated confidence 1.00 | `make eval` (MLflow) |
| Single agent latency (stand-in, 100k rows, DuckDB) | 30–110 ms per question, 4–8 tool calls | API smoke test |
| Scale | 100k: generate 0.9 s + build 4.5 s. 1M: generate 8.6 s + build 30.2 s (534 MB DuckDB) | `make data`, `make data-1m` |

## Limitations (read before quoting the numbers)
- The seed eval set is 13 cases written by the builder; stand-in answers are deterministic, so 1.00 shows the
  pipeline and ground truth line up, **not** model quality. Claude-mode results will be reported once a key is provided.
- Databricks jobs, grants and the Apps deployment have not been run against a workspace yet.
- Grounding checks that numbers appear in tool outputs; it does not prove the interpretation is right. The LLM judge
  and human review cover that in Phase 4.
