"""ToolGateway: the single choke point between agents and data. Policy-as-code + enforcement + audit.

Every call: verify signed token -> check tool is in the token scope AND the static policy -> enforce
per-agent call budget -> validate args against the strict schema -> run with timeout -> sanitise
untrusted output -> audit (metadata only, never row data).
"""
from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from finagent.config import SETTINGS, Settings
from finagent.security.audit import AuditLog, get_audit
from finagent.security.guardrails import sanitize_value
from finagent.security.identity import AuthError, verify_token
import finagent.tools  # noqa: F401  (registers all tools)
from finagent.tools.registry import TOOLS, ToolContext

# Least-privilege policy. Tables are derived from the tools, so the grant is exactly what the tools need.
AGENT_POLICY: dict[str, dict[str, Any]] = {
    # pattern 1: single agent
    "transaction_intel": {"tools": ["txn_volume_summary", "top_merchants", "daily_trend", "decline_breakdown",
                                    "metric_daily", "segment_breakdown", "incident_log"], "blackboard": []},
    # pattern 2: orchestrated specialists
    "orchestrator": {"tools": [], "blackboard": []},
    # Phase 2 benchmark: the plain Transactions specialist missed root causes the single agent found, so the
    # orchestrator's Transactions specialist now carries the Transaction Intelligence drill-down (same tools).
    "transactions": {"tools": ["txn_volume_summary", "top_merchants", "daily_trend", "decline_breakdown",
                               "metric_daily", "segment_breakdown", "incident_log"], "blackboard": []},
    "fraud": {"tools": ["fraud_model_performance", "missed_fraud_breakdown", "fraud_hotspot_merchants",
                        "deep_scan_missed_fraud"], "blackboard": []},
    "chargeback": {"tools": ["chargeback_rate", "chargeback_reasons", "chargeback_merchants"], "blackboard": []},
    "settlement": {"tools": ["settlement_summary", "settlement_exceptions"], "blackboard": []},
    "compliance": {"tools": ["screening_summary", "structuring_candidates"], "blackboard": []},
    # Phase 4e agent review: two data domains no specialist covered (network/processor health, unit economics).
    "network": {"tools": ["network_performance", "processor_performance", "incident_log"], "blackboard": []},
    "revenue": {"tools": ["revenue_summary", "merchant_profitability"], "blackboard": []},
    # Phase 5: knowledge-graph agent over gold_graph_* (built from the payments ontology) + typed graph tools.
    "graph": {"tools": ["graph_neighbourhood", "graph_path", "shared_card_rings", "incident_blast_radius"], "blackboard": []},
    "data_analysis": {"tools": ["cross_signal_overlap", "loss_exposure"], "blackboard": ["fraud", "chargeback"]},
    "report": {"tools": [], "blackboard": []},
    "judge": {"tools": [], "blackboard": []},
    # pattern 3: bounded recursive root-cause investigator
    "investigator": {"tools": ["metric_daily", "segment_breakdown", "incident_log"], "blackboard": [], "max_calls": 24},
    # pattern 4: persistent monitoring agent
    "monitor": {"tools": ["window_kpis", "business_signals"], "blackboard": []},
}


def tables_for(agent: str) -> tuple[str, ...]:
    return tuple(sorted({t for name in AGENT_POLICY[agent]["tools"] for t in TOOLS[name].tables}))


class PolicyViolation(PermissionError):
    pass


def _check(name: str, p: dict, v) -> None:
    t = p.get("type")
    if t == "integer" and (not isinstance(v, int) or isinstance(v, bool)):
        raise ValueError(f"{name} must be an integer")
    if t == "string":
        if not isinstance(v, str):
            raise ValueError(f"{name} must be a string")
        if "pattern" in p and not re.fullmatch(p["pattern"], v):
            raise ValueError(f"{name} does not match the allowed pattern")
    if "enum" in p and v not in p["enum"]:
        raise ValueError(f"{name} must be one of {p['enum']}")
    if t == "array":
        if not isinstance(v, list) or len(v) > p.get("maxItems", 50):
            raise ValueError(f"{name} must be a list of at most {p.get('maxItems', 50)} items")
        for i, x in enumerate(v):
            _check(f"{name}[{i}]", p["items"], x)
    if t == "object":
        validate_args(p, v)


def validate_args(schema: dict, args: dict) -> dict:
    if not isinstance(args, dict):
        raise ValueError("arguments must be an object")
    props = schema.get("properties", {})
    extra = set(args) - set(props)
    if extra:
        raise ValueError(f"unexpected arguments: {sorted(extra)}")
    for k in schema.get("required", []):
        if k not in args:
            raise ValueError(f"missing argument: {k}")
    for k, v in args.items():
        _check(k, props[k], v)
    return args


@dataclass
class RunScope:
    run_id: str
    user: str
    blackboard: dict[str, dict]
    anchor: datetime


class ToolGateway:
    def __init__(self, store: Any, settings: Settings = SETTINGS, audit: AuditLog | None = None):
        self.store = store
        self.s = settings
        self.audit = audit or get_audit()
        self._calls: dict[tuple[str, str], int] = {}

    async def invoke(self, token: str, tool_name: str, args: dict, scope: RunScope) -> dict:
        t0 = time.perf_counter()
        agent = "unknown"
        try:
            tok = verify_token(token, self.s.token_secret)
            agent = tok.agent
            if tok.run_id != scope.run_id:
                raise AuthError("token bound to a different run")
            if tool_name not in tok.tools or tool_name not in AGENT_POLICY.get(agent, {}).get("tools", []):
                raise PolicyViolation(f"agent '{agent}' is not entitled to tool '{tool_name}'")
            key = (scope.run_id, agent)
            self._calls[key] = self._calls.get(key, 0) + 1
            if self._calls[key] > AGENT_POLICY[agent].get("max_calls", self.s.max_tool_calls_per_agent):
                raise PolicyViolation(f"tool-call budget exceeded for '{agent}'")
            tool = TOOLS[tool_name]
            validate_args(tool.input_schema, args)
            bb = {k: scope.blackboard.get(k, {}) for k in AGENT_POLICY[agent]["blackboard"]}
            ctx = ToolContext(self.s, self.store, tool.tables, bb, scope.anchor)
            if self.s.sim_tool_latency_ms:
                await asyncio.sleep(self.s.sim_tool_latency_ms / 1000)
            raw = await asyncio.wait_for(tool.fn(ctx, args), timeout=60)
            out, flagged = sanitize_value(raw)
            out["_evidence"] = {"query_ids": [q["query_id"] for q in ctx.queries], "window": evidence_window(args, scope.anchor),
                                "tables": list(tool.tables), "tool": tool_name}
            self.audit.write("tool_call", run_id=scope.run_id, user=scope.user, agent=agent, tool=tool_name, args=args,
                             outcome="ok", sanitized_untrusted_text=flagged, tables=list(tool.tables),
                             queries=ctx.queries,
                             ms=round(1000 * (time.perf_counter() - t0), 1))
            return out
        except (AuthError, PolicyViolation, ValueError, KeyError) as e:
            self.audit.write("tool_call", run_id=scope.run_id, user=scope.user, agent=agent, tool=tool_name, args=args,
                             outcome="denied", reason=str(e), ms=round(1000 * (time.perf_counter() - t0), 1))
            raise
        except Exception as e:  # noqa: BLE001 - audited and re-raised
            self.audit.write("tool_call", run_id=scope.run_id, user=scope.user, agent=agent, tool=tool_name, args=args,
                             outcome="error", reason=f"{type(e).__name__}: {e}")
            raise


def evidence_window(args: dict, anchor) -> dict:
    """The business-time window a tool call covered, for citation next to every number."""
    from datetime import datetime, timedelta
    if "start" in args and "end" in args:
        return {"start": args["start"], "end": args["end"]}
    if "day" in args:
        return {"start": f"{args['day']} 00:00:00", "end": f"{args['day']} 23:59:59",
                "baseline_days": args.get("baseline_days")}
    if "days" in args:
        a = anchor if isinstance(anchor, datetime) else datetime.fromisoformat(str(anchor))
        return {"start": (a - timedelta(days=args["days"])).strftime("%Y-%m-%d %H:%M:%S"), "end": a.strftime("%Y-%m-%d %H:%M:%S")}
    return {"start": None, "end": None}
