# Agent architecture review (Phase 4e, 2026-12-16)

Principle: there is no industry-standard agent roster. An agent earns its place only if it owns a data domain or a
judgement no other component covers; anything that is a rule, a check or a calculation is code. The orchestrator then
calls the minimum set a question needs.

## Review of every component

| Component | Verdict | Why |
|---|---|---|
| Transactions (authorization / declines / volume / merchants) | **Keep** | Owns `transactions`; carries the Transaction Intelligence drill-down (worst day, processor vs issuer split, decline codes, incident check). |
| Fraud & Risk | **Keep** | Owns fraud labels and the model's precision/recall; finds the new-token blind spot. |
| Disputes (Chargeback) | **Keep** | Owns `chargebacks`; reason codes lag transactions, so it needs its own window rules. |
| Settlement & Recon | **Keep** | Owns settlement batches; a different system and owner (finance ops). |
| Compliance (AML / sanctions) | **Keep** | Owns screenings and structuring; output is a referral a human decides on. |
| Data Analysis | **Keep, narrowed** | Has no table access; joins Fraud + Dispute findings. It was being called for fraud-only questions where it had nothing to join. It now runs only when both run. |
| Network & Processor Performance | **Added** | `gold_auth_latency_hourly` and `network_status_events` had no agent. Network questions (Visa vs Mastercard, outages, latency) had no agent to answer them. One agent, not two: networks and processors come from the same marts and the same comparison. Keeping them apart is a labelling rule, not a separate line of reasoning. |
| Revenue & Profitability | **Added** | Fee and cost data (`revenue_minor`, interchange, network and processor fees) was only on dashboards. No agent could answer "are we making money on this merchant?". |
| Merchant agent | **Not added** | Merchant is a dimension, not a domain. Transactions, Disputes and Revenue each rank merchants from their own data, and the Merchant page is deterministic. A merchant agent would re-query the same tables. |
| Incident investigation | **Not a new agent** | The existing bounded recursive investigator is now delegated by the orchestrator for root-cause questions ("why did approvals drop…"). It runs as one node of the graph and its hypothesis tree is streamed. |
| Data quality | **Code, not an agent** | `data_quality` pre-flight gate: freshness (gold vs silver lag), bronze→gold reconciliation, null keys, non-positive amounts, day coverage. |
| Policy / compliance review of the answer | **Code, not an agent** | `policy_review` sits after the report, beside the rubric and judge. It checks: no PII, no claim of autonomous action, sensitive actions (SAR referral, merchant restriction, pricing change, traffic re-routing) routed to a human, the synthetic-data label, query ids on every finding, and no real company attached to a metric. Any sensitive action turns the final summary into **Human review**. |
| Report, Rubric, Judge | **Keep** | Synthesis, deterministic grounding check, independent judge. |
| Persistent Monitor | **Keep** | Long-running pattern; escalates approval/decline alerts to the investigator. |

## Routing (code-enforced, whoever plans)

`finalize_plan()` runs on every plan, from the Claude planner or the keyword stand-in:
- Wallet-scoped questions drop settlement, compliance, network and revenue. Their data is not wallet-attributed, so
  running them would report portfolio numbers as wallet numbers. Example: the Apple Wallet report runs Transactions,
  Fraud, Disputes and Data Analysis, and shows the other four as skipped with that reason.
- Data Analysis runs only with both Fraud and Disputes.
- The investigator supersedes Transactions on root-cause questions.
- **Every agent that does not run is shown as skipped, with a reason.**

## Execution topology and states

At run start the orchestrator emits a `topology` event with the graph it actually built: nodes, real dependency edges
and skipped nodes with reasons. Edges are dependencies, not decoration:
- `data_analysis ← fraud, chargeback`
- `report ← every leaf`
- `judge ← report, rubric`
- `summary ← judge, policy_review`

Node states come only from emitted events:
- waiting
- running
- completed
- skipped (with reason)
- failed (partial run: downstream still runs and the report says what is missing)
- human review

The investigator emits one `hypothesis` event per state change (testing → supported, rejected, inconclusive or
skipped). The UI draws the recursion tree from those events.

## Durable events and replay

`Emitter(persist=True)` writes every event to `run_events` in the checkpoint store (SQLite locally, Postgres or
Lakebase in production). `GET /api/runs/{id}/events` returns the log. Agent Studio replays it with play/pause, 0.25× to
4× speed and a scrubber, labelled "recorded · replay only". Replay re-renders the log; no agent, tool or query runs again.

## Agent Studio

- Interactive SVG tree with layered dependency layout: a node sits under the mean of its dependencies, so long edges
  never pass through unrelated nodes.
- Zoom (wheel, buttons), pan (drag), fit and full screen.
- Expand a node to see its tool calls. Collapsed group of not-called agents. Hypothesis sub-tree for the investigator.
- Inspector panel: status, why skipped, start offset and duration, dependencies, tool calls with arguments and query
  ids, findings, rubric checks, judge scores, data-quality and policy checks.
- Patterns: single agent, orchestrator, recursive investigator, and persistent monitor (built from the monitor's
  checkpointed state: schedule → rule sets → alert episodes → escalations).

## Measured results

See docs/EVALUATION.md, "Measured, Phase 4e".
