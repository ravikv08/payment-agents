"""Deterministic business metrics for the command center (read-only, Gold layer).

Every number on every dashboard comes from here: SQL over the Gold marts (or silver where a percentile is needed),
with a query ID per query, the window, and the baseline it is compared with. No LLM is involved, nothing is
hardcoded, and the same functions feed the executive briefing and the alert impact model.

Windows: period = 24h | 7d | 30d ending at the data clock ("now" = latest transaction, which the live simulator
advances). Baseline = average of the K previous windows of the same length (24h: 7, 7d: 4, 30d: 2).
"""
from __future__ import annotations

import hashlib
import re
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from finagent.config import SETTINGS
from finagent.data.store import get_store
from finagent.security.guardrails import safe_display_name


def _clean(r: dict) -> dict:
    """Merchant names are untrusted text: strip instruction-like content and flag it."""
    if "merchant_name" in r:
        r["merchant_name"], r["name_flagged"] = safe_display_name(r["merchant_name"])
    return r

PERIODS = {"24h": (timedelta(hours=24), 7), "7d": (timedelta(days=7), 4), "30d": (timedelta(days=30), 2)}
NETWORK_NAMES = {"visa": "Visa", "mastercard": "Mastercard", "amex": "American Express", "discover": "Discover",
                 "bank_rail": "Bank rails"}


@dataclass
class Q:
    """Query runner that records evidence (query id, window) for everything it returns."""
    evidence: list[dict] = field(default_factory=list)

    async def __call__(self, sql: str, params: dict | None = None, max_rows: int = 5000) -> list[dict]:
        params = params or {}
        text = re.sub(r"\{([a-z_]+)\}", lambda m: SETTINGS.table(m.group(1)), sql)
        qid = "q_" + hashlib.sha256((text + json.dumps(params, sort_keys=True, default=str)).encode()).hexdigest()[:12]
        entry = {"query_id": qid, "params": {k: str(v) for k, v in params.items()}}
        self.evidence.append(entry)  # before it runs: queries sent together keep the order they were written in
        rows = [_clean(r) for r in await get_store().query(text, params, max_rows)]
        entry["rows"] = len(rows)
        return rows

    @property
    def ids(self) -> list[str]:
        return [e["query_id"] for e in self.evidence]


async def now() -> datetime:
    from finagent.agents.orchestrator import _anchor
    return await _anchor(get_store())


def _win(end: datetime, period: str) -> tuple[datetime, datetime, int]:
    length, k = PERIODS[period]
    return end - length * (k + 1), end, k


def _bucket(period: str) -> str:
    length, _ = PERIODS[period]
    secs = int(length.total_seconds())
    return f"CAST(FLOOR(date_diff('second', g.hour, CAST(:end AS TIMESTAMP)) / {secs}) AS INTEGER)" \
        if SETTINGS.data_backend != "databricks" else \
        f"CAST(FLOOR((unix_timestamp(CAST(:end AS TIMESTAMP)) - unix_timestamp(g.hour)) / {secs}) AS INT)"


TXN_AGG = """SUM(g.txns) AS txns, SUM(g.approved) AS approved, SUM(g.declined) AS declined,
  SUM(g.declines_91) AS d91, SUM(g.declines_96) AS d96, SUM(g.declines_59) AS d59, SUM(g.fraud_txns) AS fraud_txns,
  SUM(g.fraud_loss_minor) AS fraud_loss_minor, SUM(g.missed_fraud_txns) AS missed_fraud, SUM(g.flagged_txns) AS flagged,
  SUM(g.attempted_minor) AS attempted_minor, SUM(g.approved_minor) AS approved_minor, SUM(g.revenue_minor) AS revenue_minor,
  SUM(g.interchange_minor + g.network_fee_minor + g.processor_fee_minor) AS cost_minor,
  SUM(CASE WHEN g.txn_type IN ('pull_from_card', 'card_purchase') THEN g.approved ELSE 0 END) AS approved_card_pulls"""


def _ratios(r: dict) -> dict:
    n = r.get("txns") or 0
    rev = r.get("revenue_minor") or 0
    return {
        "txns": n, "approved_minor": r.get("approved_minor") or 0,
        "approval_rate": (r["approved"] / n) if n else None, "decline_rate": (r["declined"] / n) if n else None,
        "decline_91_rate": (r["d91"] / n) if n else None, "decline_96_rate": (r["d96"] / n) if n else None,
        "fraud_rate_bps": (1e4 * r["fraud_txns"] / n) if n else None, "fraud_loss_minor": r.get("fraud_loss_minor") or 0,
        "revenue_minor": rev, "cost_minor": r.get("cost_minor") or 0, "net_revenue_minor": rev - (r.get("cost_minor") or 0),
        "net_margin_rate": ((rev - (r.get("cost_minor") or 0)) / rev) if rev else None,
        "avg_ticket_minor": ((r.get("approved_minor") or 0) / r["approved"]) if r.get("approved") else None,
        "take_rate_bps": (1e4 * rev / r["approved_minor"]) if r.get("approved_minor") else None,
    }


async def window_rows(q: Q, period: str, end: datetime, group: str | None = None, where: str = "TRUE",
                      params: dict | None = None) -> dict[Any, dict[int, dict]]:
    """{group_value: {bucket: aggregates}}; bucket 0 = current window, 1..K = baseline windows."""
    start, end_, k = _win(end, period)
    rows = await q(f"""SELECT {group or "'all'"} AS grp, {_bucket(period)} AS b, {TXN_AGG}
                       FROM {{gold_txn_hourly}} g
                       WHERE g.hour >= CAST(:start AS TIMESTAMP) AND g.hour < CAST(:end AS TIMESTAMP) AND {where}
                       GROUP BY 1, 2""", {"start": str(start), "end": str(end_), **(params or {})})
    out: dict[Any, dict[int, dict]] = {}
    for r in rows:
        if r["b"] is None or r["b"] > k:
            continue
        out.setdefault(r["grp"], {})[int(r["b"])] = r
    return out


def compare(buckets: dict[int, dict], k: int) -> dict:
    cur = _ratios(buckets.get(0, {"txns": 0, "approved": 0, "declined": 0, "d91": 0, "d96": 0, "fraud_txns": 0}))
    base = [_ratios(buckets[b]) for b in range(1, k + 1) if b in buckets and buckets[b].get("txns")]
    avg = {}
    for key in cur:
        vals = [x[key] for x in base if x.get(key) is not None]
        avg[key] = sum(vals) / len(vals) if vals else None
    return {"current": cur, "baseline": avg, "baseline_windows": len(base)}


async def targets(q: Q) -> dict[tuple, dict]:
    rows = await q("SELECT metric, scope_type, scope_id, target_value, direction, label FROM {business_targets}")
    return {(r["metric"], r["scope_type"], r["scope_id"]): r for r in rows}


def status_vs(value: float | None, target: dict | None, baseline: float | None, higher_is_better: bool) -> str:
    """ok / watch / breach: breach = worse than target; watch = worse than baseline by >10% relative."""
    if value is None:
        return "unknown"
    if target:
        t = target["target_value"]
        if (higher_is_better and value < t) or (not higher_is_better and value > t):
            return "breach"
    if baseline:
        worse = (baseline - value) / abs(baseline) if higher_is_better else (value - baseline) / abs(baseline)
        if worse > 0.10:
            return "watch"
    return "ok"


async def chargeback_rate(q: Q, start: datetime, end: datetime, group: str | None = None) -> dict:
    g = f"{group} AS grp, " if group else "'all' AS grp, "
    rows = await q(f"""SELECT {g}SUM(c.disputes) AS disputes, SUM(c.disputed_minor) AS disputed_minor
                       FROM {{gold_chargeback_daily}} c
                       WHERE c.day >= CAST(:s AS DATE) AND c.day < CAST(:e AS DATE) GROUP BY 1""",
                   {"s": str(start.date()), "e": str(end.date() + timedelta(days=1))})
    return {r["grp"]: r for r in rows}


async def latency(q: Q, start: datetime, end: datetime, group: str = "t.network") -> dict:
    rows = await q(f"""SELECT {group} AS grp, COUNT(*) AS responses,
                         PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY e.latency_ms) AS p95,
                         PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY e.latency_ms) AS p50
                       FROM {{authorization_events}} e JOIN {{transactions}} t ON t.txn_id = e.txn_id
                       WHERE e.event_type = 'auth_response' AND e.event_ts >= CAST(:s AS TIMESTAMP) AND e.event_ts < CAST(:e AS TIMESTAMP)
                       GROUP BY 1""", {"s": str(start), "e": str(end)})
    return {r["grp"]: r for r in rows}


async def settlement(q: Q, start: datetime, end: datetime, group: str | None = None) -> dict:
    g = f"{group} AS grp, " if group else "'all' AS grp, "
    rows = await q(f"""SELECT {g}SUM(s.batches) AS batches, SUM(s.late_batches) AS late_batches, SUM(s.break_batches) AS break_batches,
                         SUM(s.expected_minor) AS expected_minor, SUM(s.settled_minor) AS settled_minor, SUM(s.break_minor) AS break_minor
                       FROM {{gold_settlement_daily}} s
                       WHERE s.settlement_date >= CAST(:s AS DATE) AND s.settlement_date <= CAST(:e AS DATE) GROUP BY 1""",
                   {"s": str(start.date()), "e": str(end.date() + timedelta(days=1))})
    out = {}
    for r in rows:
        b = r["batches"] or 0
        out[r["grp"]] = {**r, "on_time_rate": (1 - r["late_batches"] / b) if b else None}
    return out


def kpi(key: str, label: str, value, baseline, unit: str, status: str, target=None, fmt: str = "") -> dict:
    delta = (value - baseline) if (value is not None and baseline is not None) else None
    return {"key": key, "label": label, "value": value, "baseline": baseline, "delta": delta, "unit": unit,
            "status": status, "target": target}


# ------------------------------------------------------------------------------------------------ executive overview
async def overview(period: str = "24h") -> dict:
    q = Q()
    end = await now()
    _, k = PERIODS[period]
    length = PERIODS[period][0]
    cmp_ = compare((await window_rows(q, period, end)).get("all", {}), k)
    cur, base = cmp_["current"], cmp_["baseline"]
    tg = await targets(q)
    cb_now = (await chargeback_rate(q, end - length, end)).get("all", {})
    cb_base = (await chargeback_rate(q, end - length * (k + 1), end - length)).get("all", {})
    cb_rate = 1e4 * (cb_now.get("disputes") or 0) / cur["txns"] if cur["txns"] else None
    cb_rate_base = (1e4 * (cb_base.get("disputes") or 0) / k / base["txns"]) if base.get("txns") else None
    st = (await settlement(q, end - length, end)).get("all", {})
    st_base = (await settlement(q, end - length * (k + 1), end - length)).get("all", {})
    lat = (await latency(q, end - length, end, "'all'")).get("all", {})
    T = lambda m: tg.get((m, "all", "all"))  # noqa: E731
    kpis = [
        kpi("txns", "Transactions", cur["txns"], base.get("txns"), "count", "ok"),
        kpi("approved_value", "Payment value (approved)", cur["approved_minor"], base.get("approved_minor"), "minor", "ok"),
        kpi("approval_rate", "Approval rate", cur["approval_rate"], base.get("approval_rate"), "ratio",
            status_vs(cur["approval_rate"], T("approval_rate"), base.get("approval_rate"), True), T("approval_rate")),
        kpi("fraud_rate_bps", "Fraud rate", cur["fraud_rate_bps"], base.get("fraud_rate_bps"), "bps",
            status_vs(cur["fraud_rate_bps"], T("fraud_rate_bps"), base.get("fraud_rate_bps"), False), T("fraud_rate_bps")),
        kpi("fraud_loss", "Fraud loss (approved fraud)", cur["fraud_loss_minor"], base.get("fraud_loss_minor"), "minor",
            status_vs(cur["fraud_loss_minor"], None, base.get("fraud_loss_minor"), False)),
        kpi("chargeback_rate_bps", "Chargebacks per 10k txns", cb_rate, cb_rate_base, "bps",
            status_vs(cb_rate, T("chargeback_rate_bps"), cb_rate_base, False), T("chargeback_rate_bps")),
        kpi("net_revenue", "Net revenue", cur["net_revenue_minor"], base.get("net_revenue_minor"), "minor",
            status_vs(cur["net_revenue_minor"], None, base.get("net_revenue_minor"), True)),
        kpi("net_margin_rate", "Net margin", cur["net_margin_rate"], base.get("net_margin_rate"), "ratio",
            status_vs(cur["net_margin_rate"], T("net_margin_rate"), base.get("net_margin_rate"), True), T("net_margin_rate")),
        kpi("settlement_on_time", "Settlement on time", st.get("on_time_rate"), st_base.get("on_time_rate"), "ratio",
            status_vs(st.get("on_time_rate"), T("settlement_on_time_rate"), st_base.get("on_time_rate"), True), T("settlement_on_time_rate")),
        kpi("recon_breaks", "Reconciliation breaks", st.get("break_minor") or 0, (st_base.get("break_minor") or 0) / k, "minor",
            "breach" if (st.get("break_minor") or 0) > 0 else "ok"),
        kpi("p95_latency", "Auth latency p95", lat.get("p95"), None, "ms",
            status_vs(lat.get("p95"), T("auth_p95_latency_ms"), None, False), T("auth_p95_latency_ms")),
    ]
    penalty = {"ok": 0, "watch": 6, "breach": 15, "unknown": 0}
    score = max(0, 100 - sum(penalty[x["status"]] for x in kpis))
    return {"period": period, "as_of": end.isoformat(), "window": [str(end - length), str(end)], "simulated": True,
            "health_score": score, "health_formula": "100 minus 15 per KPI worse than target, 6 per KPI >10% worse than baseline",
            "kpis": kpis, "baseline_windows": cmp_["baseline_windows"], "evidence": q.evidence}


async def trend(metric: str = "approval_rate", days: int = 30, grain: str = "day") -> dict:
    q = Q()
    end = await now()
    trunc = "day" if grain == "day" else "hour"
    rows = await q(f"""SELECT date_trunc('{trunc}', g.hour) AS t, {TXN_AGG}
                       FROM {{gold_txn_hourly}} g WHERE g.hour >= CAST(:s AS TIMESTAMP) AND g.hour < CAST(:e AS TIMESTAMP)
                       GROUP BY 1 ORDER BY 1""", {"s": str(end - timedelta(days=days)), "e": str(end + timedelta(hours=1))})
    series = [{"t": str(r["t"]), "value": _ratios(r)[metric]} for r in rows]
    return {"metric": metric, "grain": grain, "series": series, "evidence": q.evidence}


# ------------------------------------------------------------------------------------------------ networks
async def networks(period: str = "7d") -> dict:
    q = Q()
    end = await now()
    length, k = PERIODS[period]
    by = await window_rows(q, period, end, "g.network")
    cat = await window_rows(q, period, end, "g.network || '|' || g.card_category")
    tg = await targets(q)
    cb = await chargeback_rate(q, end - length, end, "c.network")
    lat = await latency(q, end - length, end, "t.network")
    status = await q("""SELECT status_event_id, network_id, status, summary, CAST(start_ts AS STRING) AS start_ts, CAST(end_ts AS STRING) AS end_ts
                        FROM {network_status_events} WHERE end_ts >= CAST(:s AS TIMESTAMP) ORDER BY start_ts DESC""",
                     {"s": str(end - length)})
    window_min = length.total_seconds() / 60
    out = []
    for net, b in sorted(by.items(), key=lambda x: -(x[1].get(0, {}).get("txns") or 0)):
        c = compare(b, k)
        cur = c["current"]
        down = sum((min(_ts(s["end_ts"]), end) - max(_ts(s["start_ts"]), end - length)).total_seconds() / 60
                   for s in status if s["network_id"] == net and s["status"] in ("outage", "degraded"))
        cats = {key.split("|")[1]: compare(v, k)["current"] for key, v in cat.items() if key.split("|")[0] == net}
        t = tg.get(("card_approval_rate", "network", net))
        out.append({"network": net, "name": NETWORK_NAMES.get(net, net), **cur,
                    "baseline_approval_rate": c["baseline"].get("approval_rate"),
                    "approval_status": status_vs(cur["approval_rate"], t, c["baseline"].get("approval_rate"), True),
                    "approval_target": t["target_value"] if t else None,
                    "chargeback_rate_bps": 1e4 * (cb.get(net, {}).get("disputes") or 0) / cur["txns"] if cur["txns"] else None,
                    "cost_per_txn_minor": cur["cost_minor"] / cur["txns"] if cur["txns"] else None,
                    "p95_latency_ms": lat.get(net, {}).get("p95"), "p50_latency_ms": lat.get(net, {}).get("p50"),
                    "availability": max(0.0, 1 - down / window_min) if net != "bank_rail" else None,
                    "share_of_txns": None,
                    "categories": {kk: {"txns": v["txns"], "approval_rate": v["approval_rate"], "approved_minor": v["approved_minor"]}
                                   for kk, v in cats.items()}})
    tot = sum(x["txns"] for x in out) or 1
    for x in out:
        x["share_of_txns"] = x["txns"] / tot
    return {"period": period, "as_of": end.isoformat(), "networks": out, "status_events": status, "evidence": q.evidence}


def _ts(s: str) -> datetime:
    return datetime.fromisoformat(str(s).replace("Z", ""))


# ------------------------------------------------------------------------------------------------ merchants
def _merchant_status(cur: float | None, base: float | None) -> str:
    """Merchant approval health vs its own baseline (no per-merchant targets): same bands as the daily health summary."""
    if cur is None or base is None:
        return "unknown"
    d = 100 * (cur - base)
    return "breach" if d < -5 else "watch" if d < -2 else "ok"


async def merchants(period: str = "7d", tier: str = "top10") -> dict:
    q = Q()
    end = await now()
    length, k = PERIODS[period]
    meta = {r["merchant_id"]: r for r in await q(
        """SELECT m.merchant_id, m.merchant_name, m.archetype, m.segment, m.pricing_plan, m.client_tier, m.risk_tier,
                  m.sponsor_bank_id, b.sponsor_bank_name FROM {merchants} m LEFT JOIN {sponsor_banks} b ON b.sponsor_bank_id = m.sponsor_bank_id
           WHERE m.client_tier = :tier""", {"tier": tier})}
    ids = list(meta)
    by = await window_rows(q, period, end, "g.merchant_id", "g.merchant_id IN (SELECT merchant_id FROM {merchants} WHERE client_tier = :tier)".replace(
        "{merchants}", SETTINGS.table("merchants")), {"tier": tier})
    cb = await chargeback_rate(q, end - length, end, "c.merchant_id")
    st = await settlement(q, end - length - timedelta(days=1), end, "s.merchant_id")
    out = []
    for mid in ids:
        c = compare(by.get(mid, {}), k)
        cur = c["current"]
        s = st.get(mid, {})
        out.append({"merchant_id": mid, **{kk: meta[mid][kk] for kk in ("merchant_name", "archetype", "segment", "pricing_plan",
                                                                         "risk_tier", "sponsor_bank_name")},
                    **cur, "baseline": {kk: c["baseline"].get(kk) for kk in ("txns", "approval_rate", "revenue_minor", "fraud_rate_bps")},
                    "approval_status": _merchant_status(cur["approval_rate"], c["baseline"].get("approval_rate")),
                    "chargebacks": cb.get(mid, {}).get("disputes") or 0,
                    "chargeback_rate_bps": 1e4 * (cb.get(mid, {}).get("disputes") or 0) / cur["txns"] if cur["txns"] else None,
                    "settlement": {"batches": s.get("batches") or 0, "on_time_rate": s.get("on_time_rate"),
                                   "break_minor": s.get("break_minor") or 0}})
    for x in out:
        x["name_flagged"] = meta[x["merchant_id"]].get("name_flagged", False)
    out.sort(key=lambda x: -(x["revenue_minor"] or 0))
    return {"period": period, "as_of": end.isoformat(), "tier": tier, "merchants": out,
            "selection_rule": "Top 10 clients by revenue, at most two per archetype (portfolio view). Fictional names.",
            "evidence": q.evidence}


async def merchant_profile(merchant_id: str, period: str = "7d") -> dict:
    q = Q()
    end = await now()
    length, k = PERIODS[period]
    meta = await q("""SELECT m.*, b.sponsor_bank_name FROM {merchants} m LEFT JOIN {sponsor_banks} b ON b.sponsor_bank_id = m.sponsor_bank_id
                      WHERE m.merchant_id = :m""", {"m": merchant_id})
    if not meta:
        raise KeyError(merchant_id)
    c = compare((await window_rows(q, period, end, "g.merchant_id", "g.merchant_id = :m", {"m": merchant_id})).get(merchant_id, {}), k)
    daily = await q("""SELECT CAST(g.hour AS DATE) AS day, SUM(g.txns) AS txns, SUM(g.approved) AS approved, SUM(g.revenue_minor) AS revenue_minor,
                         SUM(g.fraud_txns) AS fraud_txns, SUM(g.approved_minor) AS approved_minor
                       FROM {gold_txn_hourly} g WHERE g.merchant_id = :m AND g.hour >= CAST(:s AS TIMESTAMP) GROUP BY 1 ORDER BY 1""",
                    {"m": merchant_id, "s": str(end - timedelta(days=30))})
    mix = await q("""SELECT g.network, g.txn_type, SUM(g.txns) AS txns, SUM(g.approved) AS approved FROM {gold_txn_hourly} g
                     WHERE g.merchant_id = :m AND g.hour >= CAST(:s AS TIMESTAMP) GROUP BY 1, 2 ORDER BY 3 DESC""",
                  {"m": merchant_id, "s": str(end - length)})
    declines = await q("""SELECT t.decline_code, COUNT(*) AS n FROM {transactions} t WHERE t.merchant_id = :m AND t.status = 'declined'
                          AND t.txn_ts >= CAST(:s AS TIMESTAMP) GROUP BY 1 ORDER BY 2 DESC""", {"m": merchant_id, "s": str(end - length)})
    cb = (await chargeback_rate(q, end - timedelta(days=30), end, "c.merchant_id")).get(merchant_id, {})
    st = (await settlement(q, end - timedelta(days=30), end, "s.merchant_id")).get(merchant_id, {})
    m = meta[0]
    return {"merchant": {kk: m[kk] for kk in ("merchant_id", "merchant_name", "archetype", "segment", "pricing_plan", "risk_tier",
                                              "client_tier", "sponsor_bank_name", "push_fee_minor", "push_fee_bps", "pull_fee_bps",
                                              "pull_fee_fixed_minor", "onboarded_at")},
            "period": period, "as_of": end.isoformat(), "current": c["current"], "baseline": c["baseline"],
            "daily": [{**r, "day": str(r["day"]), "approval_rate": (r["approved"] / r["txns"]) if r["txns"] else None} for r in daily],
            "mix": mix, "declines": declines, "chargebacks_30d": cb, "settlement_30d": st,
            "health": merchant_health(m["merchant_name"], c["current"], c["baseline"], cb, st, declines, period),
            "evidence": q.evidence}


DECLINE_TEXT = {"91": "issuer unavailable", "96": "system malfunction", "05": "do not honor", "51": "insufficient funds",
                "14": "invalid card number", "59": "suspected fraud", "54": "expired card", "61": "over limit"}


def merchant_health(name: str, cur: dict, base: dict, cb: dict, st: dict, declines: list[dict], period: str) -> dict:
    """Daily health summary for a merchant client. Deterministic template over the measured numbers (no model text)."""
    lines, level = [], 0
    def rel(a, b):
        return (a - b) / abs(b) if (a is not None and b) else None
    ar, ab = cur.get("approval_rate"), base.get("approval_rate")
    if ar is not None and ab is not None:
        d = 100 * (ar - ab)
        level = max(level, 2 if d < -5 else 1 if d < -2 else 0)
        lines.append(f"Approval {100 * ar:.1f}% ({d:+.1f} pts vs baseline).")
    v = rel(cur.get("txns"), base.get("txns"))
    if v is not None:
        level = max(level, 1 if v < -0.25 else 0)
        lines.append(f"Volume {cur.get('txns', 0):,} transactions ({100 * v:+.0f}% vs baseline).")
    r = rel(cur.get("net_revenue_minor"), base.get("net_revenue_minor"))
    if r is not None:
        lines.append(f"Net revenue ${cur.get('net_revenue_minor', 0) / 100:,.0f} ({100 * r:+.0f}%), margin "
                     f"{100 * (cur.get('net_margin_rate') or 0):.0f}%.")
    fb, fbb = cur.get("fraud_rate_bps"), base.get("fraud_rate_bps")
    if fb is not None and fbb is not None and fb > 1.5 * fbb and fb > 50:
        level = max(level, 1)
        lines.append(f"Fraud {fb:.0f} bps vs {fbb:.0f} bps baseline.")
    if cb.get("disputes"):
        level = max(level, 1 if cb["disputes"] >= 8 else 0)
        lines.append(f"{cb['disputes']} dispute{'s' if cb['disputes'] != 1 else ''} in 30 days (${(cb.get('disputed_minor') or 0) / 100:,.0f}).")
    if st.get("batches"):
        if st.get("break_minor"):
            level = max(level, 2)
            lines.append(f"Settlement short by ${st['break_minor'] / 100:,.2f} across {st.get('break_batches', 0)} batch(es).")
        elif (st.get("on_time_rate") or 1) < 0.95:
            level = max(level, 1)
            lines.append(f"Settlement on time {100 * st['on_time_rate']:.0f}% of batches.")
    if declines:
        top = declines[0]
        lines.append(f"Top decline: code {top['decline_code']} ({DECLINE_TEXT.get(str(top['decline_code']), 'other')}), {top['n']}.")
    state = ["healthy", "on watch", "needs attention"][level]
    verb = ["is healthy", "is on watch", "needs attention"][level]
    return {"state": state, "status": ["ok", "watch", "breach"][level], "headline": f"{name} {verb} (last {period}).",
            "lines": lines, "mode": "template"}


# ------------------------------------------------------------------------------------------------ fraud, settlement, live
async def fraud(period: str = "7d") -> dict:
    q = Q()
    end = await now()
    length, k = PERIODS[period]
    c = compare((await window_rows(q, period, end)).get("all", {}), k)
    types = await q("""SELECT COALESCE(t.fraud_type, 'unknown') AS fraud_type, COUNT(*) AS txns,
                         SUM(CASE WHEN t.status = 'approved' THEN t.amount_minor ELSE 0 END) AS loss_minor,
                         SUM(CASE WHEN t.model_flagged THEN 1 ELSE 0 END) AS flagged
                       FROM {transactions} t WHERE t.is_fraud AND t.txn_ts >= CAST(:s AS TIMESTAMP) GROUP BY 1 ORDER BY 3 DESC""",
                    {"s": str(end - length)})
    top = await q("""SELECT g.merchant_id, m.merchant_name, SUM(g.fraud_txns) AS fraud_txns, SUM(g.fraud_loss_minor) AS loss_minor,
                       SUM(g.missed_fraud_txns) AS missed FROM {gold_txn_hourly} g JOIN {merchants} m ON m.merchant_id = g.merchant_id
                     WHERE g.hour >= CAST(:s AS TIMESTAMP) GROUP BY 1, 2 HAVING SUM(g.fraud_txns) > 0 ORDER BY 4 DESC LIMIT 10""",
                  {"s": str(end - length)})
    alerts = await q("""SELECT a.disposition, COUNT(*) AS n FROM {fraud_alerts} a WHERE a.alert_ts >= CAST(:s AS TIMESTAMP) GROUP BY 1""",
                     {"s": str(end - length)})
    cur = c["current"]
    fraud_total = sum(t["txns"] for t in types) or 0
    flagged = sum(t["flagged"] for t in types) or 0
    return {"period": period, "as_of": end.isoformat(), "current": cur, "baseline": c["baseline"],
            "model_recall": flagged / fraud_total if fraud_total else None, "by_type": types, "top_merchants": top,
            "alert_dispositions": alerts, "evidence": q.evidence}


async def settlement_view(period: str = "7d") -> dict:
    q = Q()
    end = await now()
    length, _ = PERIODS[period]
    s, e = end - length - timedelta(days=1), end
    total = (await settlement(q, s, e)).get("all", {})
    by_bank = await settlement(q, s, e, "s.sponsor_bank_id")
    by_rail = await settlement(q, s, e, "s.rail")
    breaks = await q("""SELECT r.settlement_date, r.merchant_id, m.merchant_name, r.rail, r.expected_minor, r.settled_minor, r.break_minor,
                          r.delay_hours, r.recon_status FROM {reconciliation_records} r JOIN {merchants} m ON m.merchant_id = r.merchant_id
                        WHERE r.recon_status <> 'matched' AND r.settlement_date >= CAST(:s AS DATE)
                        ORDER BY r.break_minor DESC, r.delay_hours DESC LIMIT 25""", {"s": str(s.date())})
    banks = {r["sponsor_bank_id"]: r["sponsor_bank_name"] for r in await q("SELECT sponsor_bank_id, sponsor_bank_name FROM {sponsor_banks}")}
    return {"period": period, "as_of": end.isoformat(), "total": total,
            "by_sponsor_bank": [{"sponsor_bank_id": kk, "name": banks.get(kk, kk), **v} for kk, v in by_bank.items()],
            "by_rail": [{"rail": kk, **v} for kk, v in by_rail.items()], "exceptions": breaks, "evidence": q.evidence}


async def live(hours: int = 24) -> dict:
    q = Q()
    end = await now()
    s = end - timedelta(hours=hours)
    rows = await q("""SELECT g.hour, g.network, SUM(g.txns) AS txns, SUM(g.approved) AS approved, SUM(g.declines_96) AS d96,
                        SUM(g.declines_91) AS d91, SUM(g.approved_minor) AS approved_minor
                      FROM {gold_txn_hourly} g WHERE g.hour >= CAST(:s AS TIMESTAMP) GROUP BY 1, 2 ORDER BY 1""", {"s": str(s)})
    proc = await q("""SELECT g.hour, g.processor_id, SUM(g.txns) AS txns, SUM(g.approved) AS approved
                      FROM {gold_txn_hourly} g WHERE g.hour >= CAST(:s AS TIMESTAMP) GROUP BY 1, 2 ORDER BY 1""", {"s": str(s)})
    lat = await q("""SELECT g.hour, g.network, MAX(g.p95_network_latency_ms) AS p95 FROM {gold_auth_latency_hourly} g
                     WHERE g.hour >= CAST(:s AS TIMESTAMP) GROUP BY 1, 2 ORDER BY 1""", {"s": str(s)})
    names = {r["processor_id"]: r["processor_name"] for r in await q("SELECT processor_id, processor_name FROM {processors}")}
    f = lambda rows: [{**r, "hour": str(r["hour"]), "approval_rate": (r["approved"] / r["txns"]) if r.get("txns") else None} for r in rows]  # noqa: E731
    return {"as_of": end.isoformat(), "hours": hours, "by_network": f(rows), "by_processor": f(proc), "processor_names": names,
            "latency": [{**r, "hour": str(r["hour"])} for r in lat], "evidence": q.evidence}


MARKET_CONTEXT = {
    "note": "Publicly documented relationships, for context only. No metrics in this application relate to these companies; "
            "every merchant, processor and bank in the dashboards is fictional and every number is simulated.",
    "sources": [
        {"party": "Pathward", "relationship": "Bank partner (press releases, 2023 and 2026)",
         "url": "https://www.pathward.com/news/pathward-and-tabapay-extend-partnership-and-expand-program-offer/"},
        {"party": "Visa Direct", "relationship": "Listed in Visa Direct partner directory",
         "url": "https://usa.review.visa.com/supporting-info/visa-direct/visa-direct-find-a-partner-tabapay.html"},
        {"party": "Mastercard Move", "relationship": "Listed in Mastercard Move partner directory",
         "url": "https://b2b.mastercard.com/move/partner-program/find-a-partner/aggregators/taba-pay"},
        {"party": "Branch", "relationship": "Customer story on TabaPay's blog",
         "url": "https://tabapay.com/blog/branch-brings-financial-flexibility-to-millions-with-tabapay"},
    ],
    "checked": "2026-12-16",
}
