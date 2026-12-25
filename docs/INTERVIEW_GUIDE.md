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

**How do you design a tool for an agent rather than for a developer?** Say when to use it, return little, announce what was
left out, and make every error lead to a working call. The honest trade-off here: clearer definitions added more context
than shorter results saved on 30-day plans. docs/TOOL_DESIGN.md has the numbers and what is still unmeasured.

**Correlation vs causation?** The agent tests competing hypotheses and only calls a cause "supported" when an
independent record corroborates it. Demo 2 shows the agent declining to overclaim.

**Why a custom state machine, not LangGraph?** The graph is small and its restart behaviour is easy to test. LangGraph is a
switchable second engine: same answers on 12 of 12 questions, about 30 ms more per run, and saved conversations for
follow-up questions (docs/LANGGRAPH.md).

**Did multi-agent beat single-agent?** Only after a change the benchmark forced. First run: multi-agent won on breadth
(fraud, disputes) but lost on root cause, because its Transactions specialist could not drill down. Giving it the
same drill-down fixed that. The numbers are in-sample, which is why Phase 4 adds a held-out set.

**What happens if an agent hangs or the process dies?** Each specialist is a durable task with a timeout, bounded
retries for transient errors, and first-writer-wins completion. The graph checkpoints after every node, so a restart
resumes without re-running finished agents or re-spending their tool calls.

**What is not done?** Databricks and Claude runs (credentials pending), the 100+ case benchmark, the Next.js UI,
recursion and monitoring. Each is in docs/IMPLEMENTATION_PLAN.md with its exit test.
