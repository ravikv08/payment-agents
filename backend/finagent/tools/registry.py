"""Tool registry: typed, read-only, parameterised tools. There is no free-form SQL tool anywhere.

Each tool declares the tables it touches. The gateway only resolves those table names into the SQL
template, so a tool that tried to read an undeclared table fails closed (KeyError) before it runs.
"""
from __future__ import annotations

import asyncio
import hashlib
import re
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable

from finagent.config import Settings


@dataclass
class ToolContext:
    settings: Settings
    store: Any
    tables: tuple[str, ...]
    blackboard: dict[str, Any]  # read-only view of upstream agents' findings (Data Analysis agent only)
    anchor: datetime
    queries: list[dict] = field(default_factory=list)  # evidence: every query this tool ran, with a stable id

    async def sql(self, template: str, params: dict[str, Any], max_rows: int | None = None) -> list[dict]:
        names = {t: self.settings.table(t) for t in self.tables}
        text = template.format(**names)
        text, params = expand_list_params(text, params)
        qid = "q_" + hashlib.sha256((text + json.dumps(params, sort_keys=True, default=str)).encode()).hexdigest()[:12]
        rows = await self.store.query(text, params, max_rows or self.settings.max_rows_per_tool)
        self.queries.append({"query_id": qid, "sql_sha256": hashlib.sha256(text.encode()).hexdigest()[:16],
                             "params": params, "rows": len(rows)})
        return rows

    def start(self, days: int) -> str:
        return (self.anchor - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")


def expand_list_params(text: str, params: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Portable IN-lists: `x IN (:ids)` with a list value becomes `x IN (:ids_0, :ids_1, ...)`, still fully bound.
    DuckDB and Databricks SQL disagree on array parameters (unnest vs explode), so lists never reach the driver."""
    lists = {k: v for k, v in params.items() if isinstance(v, (list, tuple))}
    if not lists:
        return text, params
    out = {k: v for k, v in params.items() if k not in lists}
    for k, vals in lists.items():
        keys = [f"{k}_{i}" for i in range(len(vals))]
        out.update(zip(keys, vals))
        text = re.sub(rf"\(:{k}\)", "(" + (", ".join(":" + x for x in keys) or "NULL") + ")", text)
    return text, out


@dataclass
class Tool:
    name: str
    description: str
    input_schema: dict
    tables: tuple[str, ...]
    fn: Callable[[ToolContext, dict], Awaitable[dict]]
    slow: bool = False  # answered with an async "running" result; see agents/base.py

    def api_schema(self) -> dict:
        return {"name": self.name, "description": self.description, "input_schema": self.input_schema, "strict": True}


TOOLS: dict[str, Tool] = {}


def tool(name: str, description: str, props: dict, required: list[str] | None = None,
         tables: tuple[str, ...] = (), slow: bool = False):
    schema = {"type": "object", "properties": props, "required": required or list(props), "additionalProperties": False}

    def deco(fn):
        TOOLS[name] = Tool(name, description, schema, tables, fn, slow)
        return fn
    return deco


DAYS = {"type": "integer", "enum": [1, 7, 14, 30, 60, 90], "description": "Look-back window in days"}
WALLET = {"type": "string", "enum": ["any", "apple_pay", "google_pay", "samsung_pay", "none"],
          "description": "Filter to one wallet, 'none' for non-wallet, or 'any' for all"}
LIMIT = {"type": "integer", "enum": [5, 10, 20], "description": "Number of rows"}
W = "(:wallet = 'any' OR t.wallet = :wallet)"
SINCE = "t.txn_ts >= CAST(:start AS TIMESTAMP)"


def _r(x: Any, n: int = 4) -> Any:
    return round(float(x), n) if x is not None else None


# --------------------------------------------------------------------------- transactions agent
@tool("txn_volume_summary", "Totals for the window: count, approval rate, approved USD volume, average ticket, "
      "and the same split by transaction type (push_to_card, pull_from_card, a2a_transfer, card_purchase).",
      {"days": DAYS, "wallet": WALLET}, tables=("transactions",))
async def txn_volume_summary(ctx: ToolContext, a: dict) -> dict:
    p = {"start": ctx.start(a["days"]), "wallet": a["wallet"]}
    q = f"""SELECT t.txn_type, COUNT(*) AS txns,
              AVG(CASE WHEN t.status='approved' THEN 1.0 ELSE 0.0 END) AS approval_rate,
              SUM(CASE WHEN t.status='approved' THEN (t.amount_minor / 100.0) ELSE 0 END) AS approved_usd,
              AVG((t.amount_minor / 100.0)) AS avg_ticket_usd,
              MEDIAN(t.funds_available_seconds) AS median_funds_available_s
            FROM {{transactions}} t WHERE {SINCE} AND {W} GROUP BY t.txn_type ORDER BY approved_usd DESC, 1, 2"""
    rows = await ctx.sql(q, p)
    tot = sum(r["txns"] for r in rows)
    appr = sum(r["txns"] * r["approval_rate"] for r in rows)
    return {"window_days": a["days"], "wallet": a["wallet"], "total_txns": tot,
            "approval_rate": _r(appr / tot if tot else 0), "approved_usd": _r(sum(r["approved_usd"] for r in rows), 2),
            "by_type": [{**r, "approval_rate": _r(r["approval_rate"]), "approved_usd": _r(r["approved_usd"], 2),
                         "avg_ticket_usd": _r(r["avg_ticket_usd"], 2)} for r in rows]}


@tool("top_merchants", "Top merchants by approved USD volume in the window with count and approval rate.",
      {"days": DAYS, "wallet": WALLET, "limit": LIMIT}, tables=("transactions", "merchants"))
async def top_merchants(ctx: ToolContext, a: dict) -> dict:
    q = f"""SELECT m.merchant_id, m.merchant_name, m.segment, COUNT(*) AS txns,
              SUM(CASE WHEN t.status='approved' THEN (t.amount_minor / 100.0) ELSE 0 END) AS approved_usd,
              AVG(CASE WHEN t.status='approved' THEN 1.0 ELSE 0.0 END) AS approval_rate
            FROM {{transactions}} t JOIN {{merchants}} m ON t.merchant_id = m.merchant_id
            WHERE {SINCE} AND {W} GROUP BY m.merchant_id, m.merchant_name, m.segment
            ORDER BY approved_usd DESC, 1, 2 LIMIT {int(a['limit'])}"""
    rows = await ctx.sql(q, {"start": ctx.start(a["days"]), "wallet": a["wallet"]})
    return {"window_days": a["days"], "merchants": [{**r, "approved_usd": _r(r["approved_usd"], 2),
                                                      "approval_rate": _r(r["approval_rate"])} for r in rows]}


@tool("daily_trend", "Per-day transaction count, approval rate and approved USD for the window.",
      {"days": DAYS, "wallet": WALLET}, tables=("transactions",))
async def daily_trend(ctx: ToolContext, a: dict) -> dict:
    q = f"""SELECT CAST(t.txn_ts AS DATE) AS day, COUNT(*) AS txns,
              AVG(CASE WHEN t.status='approved' THEN 1.0 ELSE 0.0 END) AS approval_rate,
              SUM(CASE WHEN t.status='approved' THEN (t.amount_minor / 100.0) ELSE 0 END) AS approved_usd
            FROM {{transactions}} t WHERE {SINCE} AND {W} GROUP BY 1 ORDER BY 1"""
    rows = await ctx.sql(q, {"start": ctx.start(a["days"]), "wallet": a["wallet"]})
    rows = [{**r, "approval_rate": _r(r["approval_rate"]), "approved_usd": _r(r["approved_usd"], 2)} for r in rows]
    ns = sorted(r["txns"] for r in rows)
    eligible = [r for r in rows if ns and r["txns"] >= ns[len(ns) // 2] / 2]  # skip thin partial days at the window edge
    worst = min(eligible, key=lambda r: r["approval_rate"]) if eligible else None
    return {"window_days": a["days"], "wallet": a["wallet"], "days": rows, "worst_day": worst}


@tool("decline_breakdown", "Declines in the window by ISO decline code, with the day each code peaked.",
      {"days": DAYS, "wallet": WALLET}, tables=("transactions",))
async def decline_breakdown(ctx: ToolContext, a: dict) -> dict:
    p = {"start": ctx.start(a["days"]), "wallet": a["wallet"]}
    q = f"""SELECT t.decline_code, t.decline_reason, COUNT(*) AS declines
            FROM {{transactions}} t WHERE {SINCE} AND {W} AND t.status='declined'
            GROUP BY 1, 2 ORDER BY declines DESC, 1, 2"""
    rows = await ctx.sql(q, p)
    q2 = f"""SELECT t.decline_code, CAST(t.txn_ts AS DATE) AS day, COUNT(*) AS n
             FROM {{transactions}} t WHERE {SINCE} AND {W} AND t.status='declined' GROUP BY 1, 2"""
    peaks: dict[str, dict] = {}
    for r in await ctx.sql(q2, p, max_rows=5000):
        if r["n"] > peaks.get(r["decline_code"], {}).get("n", -1):
            peaks[r["decline_code"]] = {"day": r["day"], "n": r["n"]}
    tot = sum(r["declines"] for r in rows) or 1
    return {"window_days": a["days"], "wallet": a["wallet"], "total_declines": tot,
            "codes": [{**r, "share": _r(r["declines"] / tot), "peak_day": peaks.get(r["decline_code"], {}).get("day"),
                       "peak_day_count": peaks.get(r["decline_code"], {}).get("n")} for r in rows]}


# --------------------------------------------------------------------------- fraud agent
@tool("fraud_model_performance", "Fraud outcomes vs. the fraud model in the window: confirmed fraud count and USD, "
      "fraud rate in basis points of volume, model precision and recall at the production threshold, missed fraud.",
      {"days": DAYS, "wallet": WALLET}, tables=("transactions",))
async def fraud_model_performance(ctx: ToolContext, a: dict) -> dict:
    q = f"""SELECT COUNT(*) AS txns, SUM((t.amount_minor / 100.0)) AS usd,
              SUM(CASE WHEN t.is_fraud THEN 1 ELSE 0 END) AS fraud_txns,
              SUM(CASE WHEN t.is_fraud THEN (t.amount_minor / 100.0) ELSE 0 END) AS fraud_usd,
              SUM(CASE WHEN t.model_flagged THEN 1 ELSE 0 END) AS flagged,
              SUM(CASE WHEN t.model_flagged AND t.is_fraud THEN 1 ELSE 0 END) AS true_pos,
              SUM(CASE WHEN t.is_fraud AND NOT t.model_flagged THEN 1 ELSE 0 END) AS missed,
              SUM(CASE WHEN t.is_fraud AND NOT t.model_flagged THEN (t.amount_minor / 100.0) ELSE 0 END) AS missed_usd
            FROM {{transactions}} t WHERE {SINCE} AND {W}"""
    r = (await ctx.sql(q, {"start": ctx.start(a["days"]), "wallet": a["wallet"]}))[0]
    f = r["fraud_txns"] or 0
    return {"window_days": a["days"], "wallet": a["wallet"], "txns": r["txns"], "fraud_txns": f,
            "fraud_usd": _r(r["fraud_usd"], 2), "fraud_bps_of_volume": _r(1e4 * (r["fraud_usd"] or 0) / (r["usd"] or 1), 2),
            "precision": _r((r["true_pos"] or 0) / (r["flagged"] or 1)), "recall": _r((r["true_pos"] or 0) / (f or 1)),
            "missed_fraud_txns": r["missed"], "missed_fraud_usd": _r(r["missed_usd"], 2), "threshold": 0.7}


@tool("missed_fraud_breakdown", "Where the model misses fraud: confirmed-fraud transactions the model did not flag, "
      "grouped by wallet and fraud type, with average model score.", {"days": DAYS}, tables=("transactions",))
async def missed_fraud_breakdown(ctx: ToolContext, a: dict) -> dict:
    q = f"""SELECT t.wallet, t.fraud_type, COUNT(*) AS missed_txns, SUM((t.amount_minor / 100.0)) AS missed_usd,
              AVG(t.fraud_score) AS avg_score
            FROM {{transactions}} t WHERE {SINCE} AND t.is_fraud AND NOT t.model_flagged
            GROUP BY 1, 2 ORDER BY missed_usd DESC, 1, 2"""
    rows = await ctx.sql(q, {"start": ctx.start(a["days"])})
    return {"window_days": a["days"], "segments": [{**r, "missed_usd": _r(r["missed_usd"], 2),
                                                    "avg_score": _r(r["avg_score"], 3)} for r in rows]}


@tool("fraud_hotspot_merchants", "Merchants with the most confirmed fraud in the window (count, USD, share caught).",
      {"days": DAYS, "limit": LIMIT}, tables=("transactions", "merchants"))
async def fraud_hotspot_merchants(ctx: ToolContext, a: dict) -> dict:
    q = f"""SELECT m.merchant_id, m.merchant_name, m.segment, COUNT(*) AS fraud_txns, SUM((t.amount_minor / 100.0)) AS fraud_usd,
              AVG(CASE WHEN t.model_flagged THEN 1.0 ELSE 0.0 END) AS share_caught
            FROM {{transactions}} t JOIN {{merchants}} m ON t.merchant_id = m.merchant_id
            WHERE {SINCE} AND t.is_fraud GROUP BY 1, 2, 3 ORDER BY fraud_txns DESC, 1, 2 LIMIT {int(a['limit'])}"""
    rows = await ctx.sql(q, {"start": ctx.start(a["days"])})
    return {"window_days": a["days"], "merchants": [{**r, "fraud_usd": _r(r["fraud_usd"], 2),
                                                     "share_caught": _r(r["share_caught"])} for r in rows]}


@tool("deep_scan_missed_fraud", "Slow batch scan (runs in the background; result arrives later): model recall by "
      "wallet x token age bucket, to locate blind spots such as newly provisioned wallet tokens.",
      {"days": DAYS}, tables=("transactions",), slow=True)
async def deep_scan_missed_fraud(ctx: ToolContext, a: dict) -> dict:
    await asyncio.sleep(ctx.settings.slow_scan_seconds)  # stands in for a long-running Databricks job / scoring batch
    q = f"""SELECT t.wallet,
              CASE WHEN t.token_age_days < 0 THEN 'no_token' WHEN t.token_age_days < 3 THEN '0-2d'
                   WHEN t.token_age_days < 30 THEN '3-29d' ELSE '30d+' END AS token_age,
              SUM(CASE WHEN t.is_fraud THEN 1 ELSE 0 END) AS fraud_txns,
              AVG(CASE WHEN t.is_fraud THEN (CASE WHEN t.model_flagged THEN 1.0 ELSE 0.0 END) END) AS recall
            FROM {{transactions}} t WHERE {SINCE} GROUP BY 1, 2 HAVING SUM(CASE WHEN t.is_fraud THEN 1 ELSE 0 END) > 0
            ORDER BY recall ASC"""
    rows = await ctx.sql(q, {"start": ctx.start(a["days"])})
    rows = [{**r, "recall": _r(r["recall"])} for r in rows]
    worst = [r for r in rows if r["fraud_txns"] >= 20][:1]
    return {"window_days": a["days"], "cells": rows, "blind_spot": worst[0] if worst else None}


# --------------------------------------------------------------------------- chargeback agent
@tool("chargeback_rate", "Disputes filed in the window: count, USD, rate in basis points of approved card "
      "transactions (count based), and outcome mix (won/lost/open).", {"days": DAYS}, tables=("transactions", "chargebacks"))
async def chargeback_rate(ctx: ToolContext, a: dict) -> dict:
    p = {"start": ctx.start(a["days"])}
    cb = (await ctx.sql("""SELECT COUNT(*) AS disputes, SUM((c.amount_minor / 100.0)) AS disputed_usd,
              SUM(CASE WHEN c.status='won' THEN 1 ELSE 0 END) AS won, SUM(CASE WHEN c.status='lost' THEN 1 ELSE 0 END) AS lost,
              SUM(CASE WHEN c.status IN ('open','in_representment') THEN 1 ELSE 0 END) AS open_
            FROM {chargebacks} c WHERE c.dispute_ts >= CAST(:start AS TIMESTAMP)""", p))[0]
    base = (await ctx.sql(f"""SELECT COUNT(*) AS n FROM {{transactions}} t WHERE {SINCE} AND t.status='approved'
              AND t.txn_type IN ('card_purchase','pull_from_card')""", p))[0]["n"]
    d = cb["disputes"] or 0
    decided = (cb["won"] or 0) + (cb["lost"] or 0)
    return {"window_days": a["days"], "disputes": d, "disputed_usd": _r(cb["disputed_usd"] or 0, 2),
            "chargeback_rate_bps": _r(1e4 * d / (base or 1), 2), "eligible_card_txns": base,
            "win_rate_decided": _r((cb["won"] or 0) / (decided or 1)), "open_or_representment": cb["open_"]}


@tool("chargeback_reasons", "Disputes in the window by network reason code with category, count, USD and share.",
      {"days": DAYS}, tables=("chargebacks",))
async def chargeback_reasons(ctx: ToolContext, a: dict) -> dict:
    rows = await ctx.sql("""SELECT c.network, c.reason_code, c.reason_category, c.reason_description,
              COUNT(*) AS disputes, SUM((c.amount_minor / 100.0)) AS disputed_usd
            FROM {chargebacks} c WHERE c.dispute_ts >= CAST(:start AS TIMESTAMP)
            GROUP BY 1, 2, 3, 4 ORDER BY disputes DESC, 1, 2""", {"start": ctx.start(a["days"])})
    tot = sum(r["disputes"] for r in rows) or 1
    return {"window_days": a["days"], "reasons": [{**r, "disputed_usd": _r(r["disputed_usd"], 2),
                                                   "share": _r(r["disputes"] / tot)} for r in rows]}


@tool("chargeback_merchants", "Merchants with the most disputes in the window, with their dominant reason code.",
      {"days": DAYS, "limit": LIMIT}, tables=("chargebacks", "merchants"))
async def chargeback_merchants(ctx: ToolContext, a: dict) -> dict:
    rows = await ctx.sql("""SELECT m.merchant_id, m.merchant_name, m.segment, c.reason_code, COUNT(*) AS disputes,
              SUM((c.amount_minor / 100.0)) AS disputed_usd
            FROM {chargebacks} c JOIN {merchants} m ON c.merchant_id = m.merchant_id
            WHERE c.dispute_ts >= CAST(:start AS TIMESTAMP) GROUP BY 1, 2, 3, 4""", {"start": ctx.start(a["days"])},
                         max_rows=5000)
    agg: dict[str, dict] = {}
    for r in rows:
        x = agg.setdefault(r["merchant_id"], {"merchant_id": r["merchant_id"], "merchant_name": r["merchant_name"],
                                              "segment": r["segment"], "disputes": 0, "disputed_usd": 0.0, "_rc": {}})
        x["disputes"] += r["disputes"]
        x["disputed_usd"] += r["disputed_usd"]
        x["_rc"][r["reason_code"]] = x["_rc"].get(r["reason_code"], 0) + r["disputes"]
    out = sorted(agg.values(), key=lambda x: -x["disputes"])[: int(a["limit"])]
    for x in out:
        rc = x.pop("_rc")
        top = max(rc, key=rc.get)
        x.update(top_reason_code=top, top_reason_share=_r(rc[top] / x["disputes"]), disputed_usd=_r(x["disputed_usd"], 2))
    return {"window_days": a["days"], "merchants": out}


# --------------------------------------------------------------------------- data analysis agent (no table access)
@tool("cross_signal_overlap", "Join the Fraud and Chargeback agents' findings: merchants that are both fraud "
      "hotspots and top dispute sources, and whether fraud reason codes dominate disputes.", {})
async def cross_signal_overlap(ctx: ToolContext, a: dict) -> dict:
    fr = ctx.blackboard.get("fraud", {}).get("fraud_hotspot_merchants", {}).get("merchants", [])
    cb = ctx.blackboard.get("chargeback", {}).get("chargeback_merchants", {}).get("merchants", [])
    reasons = ctx.blackboard.get("chargeback", {}).get("chargeback_reasons", {}).get("reasons", [])
    fids = {m["merchant_id"]: m for m in fr}
    overlap = [{"merchant_id": m["merchant_id"], "merchant_name": m["merchant_name"], "disputes": m["disputes"],
                "dispute_top_reason": m["top_reason_code"], "fraud_txns": fids[m["merchant_id"]]["fraud_txns"]}
               for m in cb if m["merchant_id"] in fids]
    fraud_share = sum(r["share"] for r in reasons if r["reason_category"] == "fraud")
    non_fraud_concentration = [m for m in cb if m["top_reason_code"] not in ("10.4", "4837") and m["top_reason_share"] >= 0.5
                               and m["disputes"] >= 10]
    return {"overlap_merchants": overlap, "fraud_coded_dispute_share": _r(fraud_share),
            "non_fraud_dispute_concentration": non_fraud_concentration,
            "inputs_available": {"fraud": bool(fr), "chargeback": bool(cb)}}


@tool("loss_exposure", "Estimate USD exposure from the upstream findings: missed fraud plus lost disputes, and "
      "the saving if the worst model blind spot reached the model's overall recall.", {})
async def loss_exposure(ctx: ToolContext, a: dict) -> dict:
    perf = ctx.blackboard.get("fraud", {}).get("fraud_model_performance", {})
    scan = ctx.blackboard.get("fraud", {}).get("deep_scan_missed_fraud", {})
    cbr = ctx.blackboard.get("chargeback", {}).get("chargeback_rate", {})
    missed_usd = perf.get("missed_fraud_usd") if perf else None
    dispute_loss = (cbr.get("disputed_usd") or 0) * (1 - (cbr.get("win_rate_decided") or 0)) if cbr else None
    bs = scan.get("blind_spot")
    recall = perf.get("recall") or 0
    saving = None
    if bs and perf.get("missed_fraud_txns"):
        avg_missed = (missed_usd or 0) / perf["missed_fraud_txns"]
        saving = _r(bs["fraud_txns"] * max(0.0, recall - (bs["recall"] or 0)) * avg_missed, 2)
    total = None if missed_usd is None or dispute_loss is None else missed_usd + dispute_loss
    return {"missed_fraud_usd": _r(missed_usd, 2), "expected_dispute_loss_usd": _r(dispute_loss, 2),
            "total_exposure_usd": _r(total, 2), "blind_spot": bs,
            "saving_if_blind_spot_fixed_usd": saving}
