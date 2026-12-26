"""Network & processor performance and revenue & profitability tools (Phase 4e agent review).

Same rules as registry.py: typed, templated, read-only, every query gets an id. Windows compare the last `days`
against the `days` immediately before them, so every delta has an explicit baseline. Money stays in integer minor
units in SQL and is converted to USD only at the edge. Margin = (merchant fees - interchange - network fees -
processor fees) / merchant fees, the same definition as analytics._ratios (the Command Center KPI).
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

from finagent.tools.registry import DAYS, LIMIT, ToolContext, _r, tool

AGG = """SUM(g.txns) AS txns, SUM(g.approved) AS approved, SUM(g.declined) AS declined,
  SUM(g.declines_91) AS d91, SUM(g.declines_96) AS d96, SUM(g.approved_minor) AS approved_minor,
  SUM(g.revenue_minor) AS revenue_minor, SUM(g.interchange_minor) AS interchange_minor,
  SUM(g.network_fee_minor) AS network_fee_minor, SUM(g.processor_fee_minor) AS processor_fee_minor"""
WIN = "CASE WHEN g.hour >= CAST(:cur AS TIMESTAMP) THEN 'cur' ELSE 'base' END"


def _bounds(ctx: ToolContext, days: int) -> dict:
    return {"base": (ctx.anchor - timedelta(days=2 * days)).strftime("%Y-%m-%d %H:%M:%S"), "cur": ctx.start(days)}


def rates(r: dict | None) -> dict:
    r = r or {}
    n = r.get("txns") or 0
    rev = r.get("revenue_minor") or 0
    cost = (r.get("interchange_minor") or 0) + (r.get("network_fee_minor") or 0) + (r.get("processor_fee_minor") or 0)
    return {"txns": n, "approval_rate": _r(r["approved"] / n) if n else None,
            "decline_91_rate": _r(r["d91"] / n) if n else None, "decline_96_rate": _r(r["d96"] / n) if n else None,
            "approved_usd": _r((r.get("approved_minor") or 0) / 100, 2), "revenue_minor": rev, "cost_minor": cost,
            "revenue_usd": _r(rev / 100, 2), "cost_usd": _r(cost / 100, 2), "net_revenue_usd": _r((rev - cost) / 100, 2),
            "net_margin_rate": _r((rev - cost) / rev) if rev else None,
            "take_rate_bps": _r(1e4 * rev / r["approved_minor"], 2) if r.get("approved_minor") else None}


def _pp(cur: float | None, base: float | None) -> float | None:
    return _r(100 * (cur - base), 2) if cur is not None and base is not None else None


async def _grouped(ctx: ToolContext, group: str, days: int) -> dict[str, dict[str, dict]]:
    rows = await ctx.sql(f"""SELECT {group} AS grp, {WIN} AS w, {AGG} FROM {{gold_txn_hourly}} g
              WHERE g.hour >= CAST(:base AS TIMESTAMP) GROUP BY 1, 2""", _bounds(ctx, days))
    out: dict[str, dict[str, dict]] = {}
    for r in rows:
        out.setdefault(str(r["grp"]), {})[r["w"]] = r
    return out


async def _latency(ctx: ToolContext, group: str, days: int) -> dict[str, dict]:
    # p95 over hourly p95s is an approximation; we report the worst hour and the response-weighted mean of hourly p95s.
    rows = await ctx.sql(f"""SELECT {group} AS grp, SUM(a.responses) AS responses,
              SUM(a.p95_latency_ms * a.responses) / NULLIF(SUM(a.responses), 0) AS p95_ms_weighted,
              MAX(a.p95_latency_ms) AS worst_hour_p95_ms, SUM(a.slow_responses) AS slow_responses
            FROM {{gold_auth_latency_hourly}} a WHERE a.hour >= CAST(:cur AS TIMESTAMP) GROUP BY 1""", {"cur": ctx.start(days)})
    return {str(r["grp"]): r for r in rows}


def _ts(v) -> datetime:
    return v if isinstance(v, datetime) else datetime.fromisoformat(str(v).replace("Z", ""))


# --------------------------------------------------------------------------- network & processor performance agent
@tool("network_performance", "Card networks (Visa, Mastercard, Amex, Discover) and the bank rail in the window vs the "
      "prior window of equal length: volume, approval rate, issuer-unavailable (91) and system-error (96) decline "
      "rates, auth latency, network status events and availability. Use it for Visa/Mastercard comparisons. A drop in one "
      "network can come from the processor carrying it, so check processor_performance before blaming the network.", {"days": DAYS},
      tables=("gold_txn_hourly", "gold_auth_latency_hourly", "network_status_events"))
async def network_performance(ctx: ToolContext, a: dict) -> dict:
    days = a["days"]
    by, lat, ev = await asyncio.gather(
        _grouped(ctx, "g.network", days), _latency(ctx, "a.network", days),
        ctx.sql("""SELECT status_event_id, network_id, status, summary, start_ts, end_ts FROM {network_status_events}
              WHERE end_ts >= CAST(:cur AS TIMESTAMP) ORDER BY start_ts""", {"cur": ctx.start(days)}))
    w0, w1 = ctx.anchor - timedelta(days=days), ctx.anchor
    minutes = days * 24 * 60
    nets = []
    for net, w in sorted(by.items(), key=lambda x: -(x[1].get("cur", {}).get("txns") or 0)):
        cur, base = rates(w.get("cur")), rates(w.get("base"))
        down = sum(max(0.0, (min(_ts(e["end_ts"]), w1) - max(_ts(e["start_ts"]), w0)).total_seconds() / 60)
                   for e in ev if e["network_id"] == net and e["status"] in ("outage", "degraded"))
        nets.append({"network": net, "txns": cur["txns"], "approval_rate": cur["approval_rate"],
                     "baseline_approval_rate": base["approval_rate"], "approval_change_pp": _pp(cur["approval_rate"], base["approval_rate"]),
                     "decline_91_rate": cur["decline_91_rate"], "decline_96_rate": cur["decline_96_rate"],
                     "p95_latency_ms": _r(lat.get(net, {}).get("p95_ms_weighted"), 0),
                     "worst_hour_p95_ms": _r(lat.get(net, {}).get("worst_hour_p95_ms"), 0),
                     "degraded_minutes": _r(down, 0),
                     "availability": None if net == "bank_rail" else _r(max(0.0, 1 - down / minutes))})
    worst = min((n for n in nets if n["approval_change_pp"] is not None), key=lambda n: n["approval_change_pp"], default=None)
    return {"window_days": days, "baseline": f"prior {days} days", "networks": nets,
            "largest_approval_drop": worst["network"] if worst and worst["approval_change_pp"] < 0 else None,
            "status_events": [{"status_event_id": e["status_event_id"], "network": e["network_id"], "status": e["status"],
                               "summary": e["summary"], "start_ts": str(e["start_ts"]), "end_ts": str(e["end_ts"])} for e in ev]}


@tool("processor_performance", "Processors (PRC01-PRC05) in the window vs the prior window of equal length: volume, "
      "approval rate, system-error (96) decline rate and auth latency. Use it for 'is a processor down'. Averages over a long "
      "window hide short outages: use days 1 or 7, and incident_log to corroborate.", {"days": DAYS},
      tables=("gold_txn_hourly", "gold_auth_latency_hourly"))
async def processor_performance(ctx: ToolContext, a: dict) -> dict:
    days = a["days"]
    by, lat = await asyncio.gather(_grouped(ctx, "g.processor_id", days), _latency(ctx, "a.processor_id", days))
    out = []
    for p, w in sorted(by.items()):
        cur, base = rates(w.get("cur")), rates(w.get("base"))
        out.append({"processor_id": p, "txns": cur["txns"], "approval_rate": cur["approval_rate"],
                    "baseline_approval_rate": base["approval_rate"], "approval_change_pp": _pp(cur["approval_rate"], base["approval_rate"]),
                    "decline_96_rate": cur["decline_96_rate"], "baseline_decline_96_rate": base["decline_96_rate"],
                    "p95_latency_ms": _r(lat.get(p, {}).get("p95_ms_weighted"), 0),
                    "worst_hour_p95_ms": _r(lat.get(p, {}).get("worst_hour_p95_ms"), 0)})
    worst = min((x for x in out if x["approval_change_pp"] is not None), key=lambda x: x["approval_change_pp"], default=None)
    return {"window_days": days, "baseline": f"prior {days} days", "processors": out,
            "largest_approval_drop": worst["processor_id"] if worst and worst["approval_change_pp"] < 0 else None}


# --------------------------------------------------------------------------- revenue & profitability agent
@tool("revenue_summary", "Revenue (merchant fees), costs (interchange, network, processor fees), net revenue, net margin "
      "and take rate for the window vs the prior window of equal length, overall and by product. Use it for revenue, margin "
      "or cost questions. For which merchants earn or lose money, use merchant_profitability.", {"days": DAYS},
      tables=("gold_txn_hourly",))
async def revenue_summary(ctx: ToolContext, a: dict) -> dict:
    days = a["days"]
    tot, prod = await asyncio.gather(_grouped(ctx, "'all'", days), _grouped(ctx, "g.txn_type", days))
    cur, base = rates(tot.get("all", {}).get("cur")), rates(tot.get("all", {}).get("base"))
    strip = ("revenue_minor", "cost_minor", "decline_91_rate", "decline_96_rate")

    def chg(c, b):
        return _r((c - b) / b) if c is not None and b else None
    products = sorted(({"txn_type": k, **{kk: v for kk, v in rates(w.get("cur")).items() if kk not in strip}} for k, w in prod.items()),
                      key=lambda x: -(x["revenue_usd"] or 0))
    return {"window_days": days, "baseline": f"prior {days} days",
            "current": {k: v for k, v in cur.items() if k not in strip},
            "baseline_window": {k: v for k, v in base.items() if k not in strip},
            "revenue_change_rate": chg(cur["revenue_usd"], base["revenue_usd"]),
            "net_revenue_change_rate": chg(cur["net_revenue_usd"], base["net_revenue_usd"]),
            "margin_change_pp": _pp(cur["net_margin_rate"], base["net_margin_rate"]),
            "by_product": products}


@tool("merchant_profitability", "Merchant clients ranked by net revenue in the window (fees minus pass-through costs), "
      "plus the lowest-margin merchants with at least 50 transactions. Use it for 'who is least profitable'. Returns two "
      "lists of `limit` rows each. Merchant names are fictional.", {"days": DAYS, "limit": LIMIT},
      tables=("gold_txn_hourly", "merchants"), concise_drop=("archetype", "pricing_plan"))
async def merchant_profitability(ctx: ToolContext, a: dict) -> dict:
    # Ranking and totals are done in SQL (ORDER BY + LIMIT): never rank a row-capped, unordered result in Python.
    per = f"""SELECT g.merchant_id, m.merchant_name, m.archetype, m.pricing_plan, {AGG},
                SUM(g.revenue_minor - g.interchange_minor - g.network_fee_minor - g.processor_fee_minor) AS net_minor
              FROM {{gold_txn_hourly}} g JOIN {{merchants}} m ON m.merchant_id = g.merchant_id
              WHERE g.hour >= CAST(:cur AS TIMESTAMP) GROUP BY 1, 2, 3, 4"""
    p = {"cur": ctx.start(a["days"])}
    n = int(a["limit"])
    top, low, tot = await asyncio.gather(
        ctx.sql(f"SELECT * FROM ({per}) x ORDER BY net_minor DESC, merchant_id LIMIT {n}", p),
        ctx.sql(f"""SELECT * FROM ({per}) x WHERE txns >= 50 AND revenue_minor > 0
              ORDER BY CAST(net_minor AS DOUBLE) / revenue_minor, merchant_id LIMIT {n}""", p),
        ctx.sql(f"""SELECT COUNT(*) AS merchants, SUM(net_minor) AS net_minor,
              SUM(CASE WHEN net_minor < 0 THEN 1 ELSE 0 END) AS negative FROM ({per}) x""", p))
    tot = tot[0]
    tot_net = tot["net_minor"] or 0

    def row(r: dict) -> dict:
        x = rates(r)
        return {"merchant_id": r["merchant_id"], "merchant_name": r["merchant_name"], "archetype": r["archetype"],
                "pricing_plan": r["pricing_plan"], "txns": x["txns"], "revenue_usd": x["revenue_usd"],
                "net_revenue_usd": x["net_revenue_usd"], "net_margin_rate": x["net_margin_rate"], "take_rate_bps": x["take_rate_bps"]}
    return {"window_days": a["days"], "merchants_in_window": tot["merchants"], "net_revenue_usd": _r(tot_net / 100, 2),
            "top_by_net_revenue": [row(r) for r in top],
            "top_share_of_net_revenue": _r(sum(r["net_minor"] for r in top) / tot_net) if tot_net else None,
            "lowest_margin": [row(r) for r in low], "negative_margin_merchants": tot["negative"] or 0}
