"""Pattern 1: single Transaction Intelligence agent (PRD section 04).

One agent, typed read-only tools, governed metrics, and a cited answer: every tool result carries the query IDs
and the business-time window it covered. Quality review (rubric + judge) and audit are the same as the
multi-agent path, so the patterns can be compared like for like.

Modes: "anthropic" when a Claude credential is configured, otherwise the deterministic local stand-in. The mode is
returned on every answer and shown in the UI; the stand-in is never presented as a model.
"""
from __future__ import annotations

import time
import uuid
from typing import Any

from finagent.agents.base import Runtime, Task
from finagent.agents.orchestrator import _anchor, standin_plan
from finagent.agents.specialists import TRANSACTION_INTEL
from finagent.config import SETTINGS
from finagent.data.store import get_store
from finagent.events import Emitter
from finagent.quality.review import RubricScore, confidence, grounding, judge, rubric, standin_judge
from finagent.memory.store import Memory
from finagent.runtime.checkpoints import get_checkpoints
from finagent.security.audit import get_audit
from finagent.security.gateway import RunScope, ToolGateway
from finagent.security.guardrails import check_input, redact
from finagent.tracing import last_trace_id, span


def evidence_list(findings: dict) -> list[dict]:
    out = []
    for key, v in findings.items():
        ev = v.get("_evidence") if isinstance(v, dict) else None
        if ev:
            out.append({"tool": key, "query_ids": ev["query_ids"], "window": ev["window"], "tables": ev["tables"]})
    return out


async def run_single(question: str, emitter: Emitter | None = None, user: str = "local-user",
                     slow_motion: float = 0.0) -> dict[str, Any]:
    run_id = emitter.run_id if emitter else uuid.uuid4().hex[:12]
    em = emitter or Emitter(run_id, slow_motion)
    provider = SETTINGS.resolved_llm
    audit = get_audit()
    t0 = time.perf_counter()
    cp = get_checkpoints()
    cp.start_run(run_id, "single", question)
    audit.write("run_start", run_id=run_id, user=user, question=question, provider=provider, pattern="single")

    with span("single.run", "CHAIN", inputs={"question": question}, run_id=run_id, provider=provider) as root:
        await em.node("user", "done", "asks a question", question=question)
        await em.emit("topology", pattern="single", nodes=[
            {"id": "user", "kind": "user", "label": "User", "deps": []},
            {"id": "transaction_intel", "kind": "agent", "label": "Transaction Intelligence", "deps": ["user"]},
            {"id": "rubric", "kind": "eval", "label": "Rubric (grounding)", "deps": ["transaction_intel"]},
            {"id": "judge", "kind": "eval", "label": "Independent judge", "deps": ["transaction_intel", "rubric"]},
            {"id": "summary", "kind": "summary", "label": "Final summary", "deps": ["judge"]}], parallel_groups=[])
        ok, why = check_input(question)
        if not ok:
            audit.write("guardrail_block", run_id=run_id, user=user, reason=why)
            await em.node("transaction_intel", "error", why)
            out = {"run_id": run_id, "pattern": "single", "blocked": True, "answer": f"Request blocked by guardrail: {why}",
                   "confidence": 0.0, "confidence_label": "n/a", "evidence": [], "mode": provider}
            cp.finish(run_id, "blocked")
            await em.emit("final", **out)
            return out

        scope_plan = standin_plan(question)  # window + wallet parsing only (deterministic, auditable)
        store = get_store()
        anchor = await _anchor(store)
        scope = RunScope(run_id, user, {}, anchor)
        rt = Runtime(ToolGateway(store), scope, em, provider)
        task = Task(question, scope_plan["days"], scope_plan["wallet"],
                    "Answer the operator directly. Cite the window for each figure.")
        r = await TRANSACTION_INTEL.run(task, rt)

        answer, redactions = redact(r.summary or (r.error or "No answer produced."))
        await em.node("rubric", "running", "automated checks")
        rb = rubric(r)
        g, bad = grounding(answer, r.findings)
        rubrics = [rb, RubricScore("answer", {"grounded_numbers": round(g, 3), "no_pii": 1.0 if not redactions else 0.0,
                                              "cites_evidence": 1.0 if evidence_list(r.findings) else 0.0}, bad)]
        await em.node("rubric", "done", " | ".join(f"{x.agent} {x.score:.2f}" for x in rubrics),
                      scores={x.agent: {"score": x.score, **x.checks, "ungrounded": x.ungrounded} for x in rubrics})
        await em.node("judge", "running", "relevance, clarity, honesty")
        try:
            j = await judge(question, answer, rubrics, provider)
        except Exception as e:  # noqa: BLE001
            j = standin_judge(question, answer, rubrics)
            j["rationale"] += f" (LLM judge failed: {type(e).__name__})"
        await em.node("judge", "done", f"relevance {j['relevance']}/5 | clarity {j['clarity']}/5 | honesty {j['honesty']}/5", judge=j)
        conf, label = confidence(rubrics, j, 1, 1 if r.status == "done" else 0)
        latency = round(1000 * (time.perf_counter() - t0), 1)
        evidence = evidence_list(r.findings)
        out = {"run_id": run_id, "pattern": "single", "question": question, "answer": answer, "confidence": conf,
               "confidence_label": label, "mode": provider, "window_days": task.days, "wallet": task.wallet,
               "evidence": evidence, "tool_calls": r.tool_calls, "denied_calls": r.denied_calls, "status": r.status,
               "error": r.error, "judge": j, "latency_ms": latency,
               "rubric": {x.agent: {"score": x.score, **x.checks, "ungrounded": x.ungrounded} for x in rubrics},
               "findings": r.findings, "trace_id": None}
        root.set_outputs({"answer": answer, "confidence": conf})
    out["trace_id"] = last_trace_id()
    audit.write("run_end", run_id=run_id, user=user, pattern="single", confidence=conf, latency_ms=latency,
                query_ids=[q for e in evidence for q in e["query_ids"]], redactions=redactions)
    await em.node("summary", "done", f"confidence {conf:.0%} ({label})")
    await em.emit("final", **{k: v for k, v in out.items() if k != "findings"})
    cp.finish(run_id, "completed" if r.status == "done" else "partial")
    Memory(cp).record_episode(run_id, "single", question, out["answer"], [])
    return out
