# Interview guide

Short answers to the questions this project is built to provoke.

**Why start with one agent?** The PRD's rule: expand only when evaluation shows more agents add value. Pattern 1 sets
the baseline for accuracy, latency and cost that Pattern 2 must beat on the same eval set.

**Where does authorization live?** Outside the model, twice: the gateway's static policy plus scoped run tokens in
the app, and per-agent service principals with table-level grants in Unity Catalog. Either alone blocks a call.

**How do you stop prompt injection through data?** Typed tools only (no SQL from the model), enum/pattern-validated
args, and a sanitizer on every tool result. The dataset plants an injected merchant name to prove it.

**How do you know the numbers are right?** SQL computes, the model explains. Each governed metric is recomputed
independently in pandas in the tests; every figure in an answer must appear in a tool result and carries query IDs.

**Correlation vs causation?** The agent tests competing hypotheses and only calls a cause "supported" when an
independent record corroborates it. Demo 2 shows the agent declining to overclaim.

**Why a custom state machine, not LangGraph?** Small graph, and checkpoint/restart semantics we can test directly.

**What is not done?** Databricks and Claude runs (credentials pending), the 100+ case benchmark, the Next.js UI,
recursion and monitoring. Each is in docs/IMPLEMENTATION_PLAN.md with its exit test.
