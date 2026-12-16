"""Alerts v2: business impact, severity, root cause, recommended action, owner and status for every monitor alert.

The persistent monitor decides THAT something is wrong (deterministic rules). This module adds WHAT IT COSTS and
WHAT TO DO, from Gold / silver data and a reviewed playbook. Everything is computed, nothing is generated free-form:
  impact      lost approved value (expected approvals from the entity's own baseline minus actual, x average ticket),
              revenue at risk (x take rate), fraud loss, settlement break or delayed funds, disputed value
  customers   distinct cards declined by the incident, merchants affected
  severity    impact relative to an average day's payment value, or customers affected (bands below)
  priority    impact x severity weight x (1.5 while still active)
  action      playbook by rule (recommendations only: a human approves; nothing is executed automatically)
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import Any

from finagent.analytics import NETWORK_NAMES, Q, now
from finagent.security.guardrails import safe_display_name

SEVERITY_BANDS = [("critical", 0.02, 500), ("high", 0.005, 100), ("medium", 0.0005, 10), ("low", 0.0, 0)]
SEV_WEIGHT = {"critical": 8, "high": 4, "medium": 2, "low": 1}
STATUSES = ["new", "investigating", "mitigated", "resolved"]

ENTITY = {  # rule -> (entity type, SQL predicate on transactions t)
    "approval_drop": ("portfolio", "TRUE"),
    "processor_decline_96_spike": ("processor", "t.processor_id = :ent"),
    "issuer_decline_91_spike": ("issuer", "t.issuer_id = :ent"),
    "wallet_decline_91_spike": ("wallet", "t.wallet = :ent"),
    "network_decline_91_spike": ("network", "t.network = :ent"),
    "merchant_decline_14_spike": ("merchant", "t.merchant_id = :ent"),
    "merchant_flagged_spike": ("merchant", "t.merchant_id = :ent"),
    "flagged_rate_spike": ("portfolio", "TRUE"),
    "settlement_break": ("merchant", None), "late_settlement": ("rail", None), "chargeback_spike": ("merchant", None),
    "network_latency_spike": ("network", None), "merchant_fraud_loss_spike": ("merchant", None),
}
PLAYBOOK = {
    "processor_decline_96_spike": ("Payment Operations", "Fail over card traffic from {name} to the secondary processor and open a "
                                   "sev-2 with the processor. Hold automatic retries to avoid duplicate pushes."),
    "network_decline_91_spike": ("Network & Issuer Relations", "Confirm the {name} outage on the network status channel, switch "
                                 "eligible dual-network debit to the alternate network, and notify top merchants."),
    "issuer_decline_91_spike": ("Network & Issuer Relations", "Contact {name} through the network issuer-operations channel; show "
                                "'try again later' messaging for affected cardholders instead of hard declines."),
    "wallet_decline_91_spike": ("Payment Operations", "Check the {name} token service status and defer token re-provisioning "
                                "until it recovers."),
    "approval_drop": ("Payment Operations", "Open an incident, run the root-cause investigation, and brief merchant success if it "
                      "lasts more than one hour."),
    "merchant_decline_14_spike": ("Merchant Success", "Contact {name}'s integration team: a spike in code 14 (invalid card) "
                                  "usually means a card-data or token-mapping fault after a release. Offer a rollback."),
    "merchant_flagged_spike": ("Fraud & Risk", "Tighten velocity limits for {name} and review the flagged tokens; any merchant "
                               "restriction needs a human decision."),
    "flagged_rate_spike": ("Fraud & Risk", "Review the fraud model's flagged queue and find the concentrated merchant or BIN range."),
    "settlement_break": ("Settlement & Treasury", "Raise a funding exception with the sponsor bank for {name} and hold payout "
                         "reconciliation sign-off until the break is explained."),
    "late_settlement": ("Settlement & Treasury", "Escalate late funding on the {name} rail with the sponsor bank and tell affected "
                        "merchants their expected funding time."),
    "chargeback_spike": ("Disputes & Risk", "Review {name}'s fulfilment and refund policy; consider a reserve under the merchant "
                         "agreement (human decision)."),
    "network_latency_spike": ("Platform Engineering", "Check {name} latency at the network edge and the processor links; confirm "
                              "timeouts are not causing duplicate requests."),
    "merchant_fraud_loss_spike": ("Fraud & Risk", "Investigate {name}'s fraud pattern and recover funds where the scheme allows."),
}
HYPOTHESIS = {
    "processor_decline_96_spike": "Processor-side failure (response 96, system malfunction) concentrated on one processor.",
    "network_decline_91_spike": "Card network or switch unavailable (response 91) across many issuers.",
    "issuer_decline_91_spike": "One issuer's authorisation host or token service unavailable (response 91).",
    "wallet_decline_91_spike": "Wallet token service degradation (response 91 on tokenised transactions).",
    "approval_drop": "Broad approval drop; run the investigation to locate the cause.",
    "merchant_decline_14_spike": "Merchant-side integration fault: invalid card data after a change.",
    "merchant_flagged_spike": "Card-testing or attack traffic at one merchant (fraud model flags rising).",
    "flagged_rate_spike": "Fraud attack in progress somewhere in the portfolio.",
    "settlement_break": "Funded amount differs from the ledger: short pay or missing transactions.",
    "late_settlement": "Funding delayed on one rail.",
    "chargeback_spike": "Fulfilment or fraud problem driving disputes at one merchant.",
    "network_latency_spike": "Network-side latency degradation.",
    "merchant_fraud_loss_spike": "Fraud losses concentrated at one merchant.",
}
_cache: dict[tuple, dict] = {}


def severity(impact_minor: float, customers: int, daily_value_minor: float) -> str:
    share = impact_minor / daily_value_minor if daily_value_minor else 0
    for name, s, c in SEVERITY_BANDS:
        if share >= s or customers >= c and c > 0:
            return name
    return "low"


async def _names(q: Q) -> dict[str, str]:
    rows = await q("SELECT merchant_id AS k, merchant_name AS v FROM {merchants}")
    rows += await q("SELECT processor_id AS k, processor_name AS v FROM {processors}")
    out = {r["k"]: safe_display_name(r["v"])[0] for r in rows}
    out.update(NETWORK_NAMES)
    out["all"] = "Portfolio"
    return out


async def _daily_value(q: Q, end: datetime) -> float:
    r = await q("SELECT SUM(g.approved_minor) AS v FROM {gold_txn_hourly} g WHERE g.hour >= CAST(:s AS TIMESTAMP)",
                {"s": str(end - timedelta(days=30))})
    return (r[0]["v"] or 0) / 30


async def _hourly_impact(q: Q, rule: str, ent: str, lo: datetime, hi: datetime) -> dict:
    pred = ENTITY[rule][1]
    params = {"lo": str(lo), "hi": str(hi)}
    if ":ent" in pred:
        params["ent"] = ent
    cur = (await q(f"""SELECT COUNT(*) AS n, SUM(CASE WHEN t.status = 'approved' THEN 1 ELSE 0 END) AS approved,
                          COUNT(DISTINCT CASE WHEN t.status = 'declined' THEN t.card_token END) AS declined_cards,
                          SUM(CASE WHEN t.is_fraud AND t.status = 'approved' THEN t.amount_minor ELSE 0 END) AS fraud_loss,
                          SUM(CASE WHEN t.is_fraud THEN t.amount_minor ELSE 0 END) AS fraud_attempted
                        FROM {{transactions}} t WHERE t.txn_ts >= CAST(:lo AS TIMESTAMP) AND t.txn_ts < CAST(:hi AS TIMESTAMP)
                          AND {pred}""", params))[0]
    bp = {**params, "blo": str(lo - timedelta(days=7)), "bhi": str(lo)}
    base = (await q(f"""SELECT COUNT(*) AS n, SUM(CASE WHEN t.status = 'approved' THEN 1 ELSE 0 END) AS approved,
                           SUM(CASE WHEN t.status = 'approved' THEN t.amount_minor ELSE 0 END) AS approved_minor,
                           SUM(COALESCE(f.merchant_fee_minor, 0)) AS revenue_minor
                         FROM {{transactions}} t LEFT JOIN {{processing_fees}} f ON f.txn_id = t.txn_id
                         WHERE t.txn_ts >= CAST(:blo AS TIMESTAMP) AND t.txn_ts < CAST(:bhi AS TIMESTAMP) AND {pred}""",
                    {k: v for k, v in bp.items() if k != "lo" and k != "hi"}))[0]
    merchants = await q(f"""SELECT t.merchant_id, COUNT(*) AS declines FROM {{transactions}} t
                           WHERE t.txn_ts >= CAST(:lo AS TIMESTAMP) AND t.txn_ts < CAST(:hi AS TIMESTAMP) AND {pred}
                             AND t.status = 'declined' GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 5""", params)
    n, appr = cur["n"] or 0, cur["approved"] or 0
    brate = (base["approved"] / base["n"]) if base["n"] else None
    ticket = (base["approved_minor"] / base["approved"]) if base["approved"] else 0
    take = (base["revenue_minor"] / base["approved_minor"]) if base["approved_minor"] else 0
    lost = max(0.0, (brate or 0) * n - appr)
    out = {"attempts": n, "approval_rate": (appr / n) if n else None, "baseline_approval_rate": brate,
           "lost_approvals": round(lost), "lost_value_minor": round(lost * ticket), "revenue_at_risk_minor": round(lost * ticket * take),
           "customers_affected": cur["declined_cards"] or 0, "affected_merchants": merchants,
           "fraud_loss_minor": cur["fraud_loss"] or 0, "fraud_attempted_minor": cur["fraud_attempted"] or 0}
    if rule in ("merchant_flagged_spike", "flagged_rate_spike"):
        out["impact_minor"] = out["fraud_loss_minor"] + out["revenue_at_risk_minor"]
        out["impact_basis"] = "approved fraud loss + revenue at risk"
    else:
        out["impact_minor"] = out["lost_value_minor"]
        out["impact_basis"] = "lost approved payment value vs the entity's 7-day approval rate"
    return out


async def _daily_impact(q: Q, a: dict) -> dict:
    rule, ent, d = a["rule"], a["entity"], a["details"]["peak"]
    first = datetime.fromisoformat(a["first_window"]).date()
    last = datetime.fromisoformat(a["last_window"]).date()
    if rule == "settlement_break":
        r = (await q("""SELECT SUM(s.break_minor) AS v, SUM(s.break_batches) AS b FROM {gold_settlement_daily} s
                        WHERE s.merchant_id = :m AND s.settlement_date >= CAST(:a AS DATE) AND s.settlement_date <= CAST(:b AS DATE)""",
                     {"m": ent, "a": str(first), "b": str(last)}))[0]
        return {"impact_minor": r["v"] or 0, "impact_basis": "unreconciled settlement value (expected minus funded)",
                "customers_affected": 0, "affected_merchants": [{"merchant_id": ent, "batches": r["b"]}]}
    if rule == "late_settlement":
        r = (await q("""SELECT SUM(CASE WHEN s.late_batches > 0 THEN s.expected_minor ELSE 0 END) AS v, COUNT(DISTINCT s.merchant_id) AS m
                        FROM {gold_settlement_daily} s WHERE s.rail = :r AND s.settlement_date >= CAST(:a AS DATE)
                          AND s.settlement_date <= CAST(:b AS DATE)""", {"r": ent, "a": str(first), "b": str(last)}))[0]
        return {"impact_minor": r["v"] or 0, "impact_basis": "merchant funds delayed > 24h", "customers_affected": 0,
                "merchants_affected": r["m"] or 0, "affected_merchants": []}
    if rule == "chargeback_spike":
        r = (await q("""SELECT SUM(c.disputed_minor) AS v, SUM(c.disputes) AS n FROM {gold_chargeback_daily} c
                        WHERE c.merchant_id = :m AND c.day > CAST(:a AS DATE) - INTERVAL 7 DAY AND c.day <= CAST(:b AS DATE)""",
                     {"m": ent, "a": str(first), "b": str(last)}))[0]
        return {"impact_minor": r["v"] or 0, "impact_basis": "disputed value in the alert period", "customers_affected": r["n"] or 0,
                "affected_merchants": [{"merchant_id": ent, "disputes": r["n"]}]}
    if rule == "merchant_fraud_loss_spike":
        return {"impact_minor": d["current"], "impact_basis": "approved fraud loss on the day", "customers_affected": d["n"],
                "affected_merchants": [{"merchant_id": ent}]}
    return {"impact_minor": 0, "impact_basis": "service degradation (no direct monetary loss measured)",
            "customers_affected": 0, "affected_auths": d["n"], "affected_merchants": []}


def headline(a: dict, names: dict, imp: dict) -> str:
    r, ent, p = a["rule"], a["entity"], a["details"]["peak"]
    nm = names.get(ent, ent)
    pct = lambda x: f"{100 * x:.1f}%"  # noqa: E731
    usd = lambda m: f"${m / 100:,.0f}"  # noqa: E731
    return {
        "processor_decline_96_spike": f"{nm} ({ent}) failing card authorisations: {pct(p['current'])} return code 96 vs {pct(p['baseline'])} normally",
        "network_decline_91_spike": f"{nm} network outage: {pct(p['current'])} of authorisations return code 91 vs {pct(p['baseline'])} normally",
        "issuer_decline_91_spike": f"Issuer {ent} unavailable: {pct(p['current'])} of its authorisations return code 91 vs {pct(p['baseline'])}",
        "wallet_decline_91_spike": f"{ent.replace('_', ' ').title()} token failures: {pct(p['current'])} code 91 vs {pct(p['baseline'])}",
        "approval_drop": f"Portfolio approval rate fell to {pct(p['current'])} from {pct(p['baseline'])}",
        "merchant_decline_14_spike": f"{nm}: {pct(p['current'])} of transactions failing with code 14 (invalid card) vs {pct(p['baseline'])}",
        "merchant_flagged_spike": f"Likely card-testing attack at {nm}: {pct(p['current'])} of attempts flagged vs {pct(p['baseline'])}",
        "flagged_rate_spike": f"Fraud model flag rate jumped to {pct(p['current'])} from {pct(p['baseline'])}",
        "settlement_break": f"{nm} settlement short by {usd(imp['impact_minor'])} against the ledger",
        "late_settlement": f"{ent.replace('_', ' ').title()} settlements funded late: {pct(p['current'])} of batches over 24h",
        "chargeback_spike": f"{nm} disputes up: {p['current']} in 7 days vs {p['baseline']} a week normally",
        "network_latency_spike": f"{nm} authorisation latency p95 {p['current']:,.0f} ms vs {p['baseline']:,.0f} ms normally",
        "merchant_fraud_loss_spike": f"{nm} fraud loss {usd(p['current'])} in a day vs {usd(p['baseline'])} normally",
    }.get(r, a["description"])


async def enrich(a: dict, q: Q, names: dict, daily_value: float, end: datetime) -> dict:
    key = (a["dedup_key"], a["last_window"], a["status"], a["investigation_run_id"], a["occurrences"])
    if key in _cache:
        return _cache[key]
    lo = datetime.fromisoformat(a["first_window"])
    hi = datetime.fromisoformat(a["last_window"]) + timedelta(hours=1)
    imp = await (_hourly_impact(q, a["rule"], a["entity"], lo, hi) if ENTITY[a["rule"]][1] else _daily_impact(q, a))
    for m in imp.get("affected_merchants", []):
        m["merchant_name"] = names.get(m["merchant_id"], m["merchant_id"])
    weighted = imp["impact_minor"]
    if a["rule"] == "late_settlement":  # delayed funds are not lost funds: shown separately, weighted 10% for severity
        imp = {**imp, "funds_delayed_minor": imp["impact_minor"], "impact_minor": 0,
               "impact_basis": "no direct loss; merchant funds delayed > 24h (weighted at 10% for severity)"}
        weighted = imp["funds_delayed_minor"] * 0.1
    sev = severity(weighted, imp.get("customers_affected", 0), daily_value)
    active = (end - hi) <= timedelta(hours=2) if ENTITY[a["rule"]][1] else (end.date() - hi.date()).days <= 1
    owner, action = PLAYBOOK[a["rule"]]
    nm = names.get(a["entity"], a["entity"])
    root = {"status": "hypothesis", "text": HYPOTHESIS[a["rule"]], "evidence": a["details"]["peak"].get("query_ids", [])}
    if a.get("investigation_run_id"):
        from finagent.memory.store import Memory
        from finagent.runtime.checkpoints import get_checkpoints
        f = Memory(get_checkpoints()).findings_for_run(a["investigation_run_id"])
        if f:
            root = {"status": f[-1]["verdict"], "text": "; ".join(x["claim"] for x in f),
                    "evidence": [qid for x in f for qid in x["evidence"].get("query_ids", [])],
                    "investigation_run_id": a["investigation_run_id"]}
    status = {"open": "new", "acknowledged": "investigating"}.get(a["status"], a["status"])
    out = {"id": a["dedup_key"], "rule": a["rule"], "description": a["description"], "entity": a["entity"],
           "entity_type": ENTITY[a["rule"]][0], "entity_name": nm, "headline": headline(a, names, imp),
           "severity": sev, "status": status, "active": active,
           "started": lo.isoformat(), "last_seen": hi.isoformat(), "windows": a["occurrences"],
           "impact": imp, "priority": round(weighted / 100 * SEV_WEIGHT[sev] * (1.5 if active else 1.0), 1),
           "root_cause": root, "recommended_action": action.format(name=nm), "owner_team": owner,
           "requires_human_approval": True, "related": a["details"]["peak"].get("related", []),
           "evidence": a["details"]["peak"].get("query_ids", []) + q.ids[-4:]}
    _cache[key] = out
    return out


async def list_alerts(monitor, include_resolved: bool = False) -> dict:
    q = Q()
    end = await now()
    names = await _names(q)
    dv = await _daily_value(q, end)
    out = []
    for a in monitor.alerts():
        e = await enrich(a, q, names, dv, end)
        if include_resolved or e["status"] != "resolved":
            out.append(e)
    out.sort(key=lambda x: (-x["active"], -x["priority"]))
    counts = {s: sum(1 for x in out if x["severity"] == s) for s in SEV_WEIGHT}
    return {"as_of": end.isoformat(), "daily_value_minor": dv, "counts": counts,
            "total_impact_minor": sum(x["impact"]["impact_minor"] for x in out if x["status"] != "resolved"),
            "severity_bands": "critical >= 2% of an average day's payment value or 500 customers; high >= 0.5% or 100; "
                              "medium >= 0.05% or 10", "alerts": out, "computed_at": time.time()}


from finagent.agents.monitor import ESCALATABLE as RECURSIVE_RULES  # noqa: E402  (one definition)


def investigation_request(alert: dict, mode: str) -> dict:
    """Recursive root-cause drilling applies to approval/decline anomalies; everything else (disputes, fraud loss,
    settlement, latency) goes to the multi-agent orchestrator, whose specialists own those domains."""
    day = alert["started"][:10]
    if mode == "recursive" and alert["rule"] in RECURSIVE_RULES:
        return {"pattern": "investigator", "question": f"Investigate the approval drop on {day} ({alert['headline']})"}
    return {"pattern": "orchestrator",
            "question": f"Give me a full end-to-end health report for the last 7 days, focusing on {alert['entity_name']} "
                        f"({alert['entity_type']}) and the alert: {alert['headline']}"}
