"""Executive daily briefing: assembled deterministically from the metrics layer and the alert queue.

Health, top risks (by estimated impact), positive developments (largest improvements vs baseline), estimated
financial impact, critical merchant / network issues and leadership actions. Every line carries the alert id or KPI
key it came from so the UI can link and "ask a follow-up". In Claude mode only the one-sentence headline is written by
the model, from this structured object, and it is grounding-checked; otherwise the headline is templated.
"""
from __future__ import annotations

from finagent import analytics
from finagent.alerts import list_alerts

POSITIVE = {"txns": ("Transaction volume", True), "approved_value": ("Payment value", True), "approval_rate": ("Approval rate", True),
            "net_revenue": ("Net revenue", True), "net_margin_rate": ("Net margin", True), "fraud_rate_bps": ("Fraud rate", False),
            "chargeback_rate_bps": ("Chargeback rate", False), "settlement_on_time": ("Settlement on time", True)}


def _fmt(k: dict) -> str:
    v, u = k["value"], k["unit"]
    if v is None:
        return "n/a"
    return {"ratio": f"{100 * v:.1f}%", "bps": f"{v:.0f} bps", "minor": f"${v / 100:,.0f}", "ms": f"{v:,.0f} ms"}.get(u, f"{v:,.0f}")


async def daily_briefing(monitor, alerts_state: str = "ready") -> dict:
    ov = await analytics.overview("24h")
    al = await list_alerts(monitor)
    kp = {k["key"]: k for k in ov["kpis"]}
    from datetime import datetime, timedelta
    end = datetime.fromisoformat(ov["as_of"])
    recent = [a for a in al["alerts"] if a["status"] != "resolved" and (a["active"] or
              datetime.fromisoformat(a["last_seen"]) >= end - timedelta(hours=72))]
    risks = (recent + [a for a in al["alerts"] if a not in recent and a["status"] != "resolved"])[:3]
    gains = []
    fraud_up = kp.get("fraud_rate_bps", {}).get("status") in ("watch", "breach")
    for key, (label, up) in POSITIVE.items():
        if fraud_up and key in ("txns", "approved_value"):
            continue  # extra volume during a fraud surge is attack traffic, not growth
        k = kp.get(key)
        if not k or k["value"] is None or not k["baseline"]:
            continue
        rel = (k["value"] - k["baseline"]) / abs(k["baseline"]) * (1 if up else -1)
        if rel > 0.01:
            gains.append({"kpi": key, "label": label, "text": f"{label} {_fmt(k)} vs {_fmt({**k, 'value': k['baseline']})} baseline",
                          "improvement": round(rel, 4)})
    nets = await analytics.networks("24h")
    for n in nets["networks"]:
        if n["approval_rate"] and n["baseline_approval_rate"] and n["approval_rate"] - n["baseline_approval_rate"] > 0.005 and n["txns"] >= 50:
            gains.append({"kpi": f"network:{n['network']}", "label": n["name"],
                          "text": f"{n['name']} approval {100 * n['approval_rate']:.1f}% vs {100 * n['baseline_approval_rate']:.1f}% baseline",
                          "improvement": round((n["approval_rate"] - n["baseline_approval_rate"]) / n["baseline_approval_rate"], 4)})
    gains.sort(key=lambda g: -g["improvement"])
    critical = [a for a in al["alerts"] if a["severity"] in ("critical", "high") and a["entity_type"] in ("merchant", "network", "processor")
                and a["status"] != "resolved"]
    actions, seen = [], set()
    for a in risks + critical:
        if a["recommended_action"] not in seen:
            seen.add(a["recommended_action"])
            actions.append({"action": a["recommended_action"], "owner": a["owner_team"], "alert_id": a["id"]})
    breaches = [k for k in ov["kpis"] if k["status"] == "breach"]
    # health = KPI score minus a penalty per ACTIVE alert, so an ongoing incident is visible in the 30-second read
    alert_pen = {"critical": 15, "high": 8, "medium": 4, "low": 0}
    active = [a for a in al["alerts"] if a["active"] and a["status"] not in ("resolved", "mitigated")]
    score = max(0, ov["health_score"] - sum(alert_pen[a["severity"]] for a in active))
    state = "healthy" if score >= 85 else "under pressure" if score >= 65 else "degraded"
    impact = sum(a["impact"]["impact_minor"] for a in al["alerts"] if a["active"])
    headline = (f"Business is {state} (health {score}/100). "
                + (f"{len([a for a in al['alerts'] if a['active']])} active alert(s) with ${impact / 100:,.0f} estimated impact; "
                   if impact else "No active incidents; ")
                + (f"{len(breaches)} KPI(s) below target." if breaches else "all KPIs within target."))
    if alerts_state != "ready":  # no alerts yet is not the same as no incidents, so give no all-clear
        state = "alerts pending" if alerts_state == "checking" else "alerts unavailable"
        headline = (("Still checking for incidents after a restart. " if alerts_state == "checking" else "Alerts are unavailable: the monitor failed to start. ")
                    + (f"{len(breaches)} KPI(s) below target." if breaches else "All KPIs are within target."))
    return {"as_of": ov["as_of"], "simulated": True, "alerts_state": alerts_state, "headline": headline, "headline_mode": "template",
            "health_score": score, "health_state": state, "kpis": ov["kpis"], "kpi_health_score": ov["health_score"],
            "health_formula": "100 - 15 per KPI off target - 6 per KPI >10% worse than baseline - 15/8/4 per active critical/high/medium alert",
            "top_risks": [{"alert_id": a["id"], "severity": a["severity"], "text": a["headline"], "impact_minor": a["impact"]["impact_minor"],
                           "owner": a["owner_team"], "active": a["active"]} for a in risks],
            "positives": gains[:3],
            "estimated_impact_minor": impact, "estimated_impact_all_open_minor": al["total_impact_minor"],
            "critical_issues": [{"alert_id": a["id"], "entity": a["entity_name"], "type": a["entity_type"], "text": a["headline"],
                                 "severity": a["severity"]} for a in critical[:5]],
            "leadership_actions": actions[:4], "evidence": ov["evidence"],
            "follow_ups": _follow_ups(risks)}


def _follow_ups(risks: list[dict]) -> list[dict]:
    """Suggested next questions; each one runs a real agent pattern when the user picks it."""
    from finagent.alerts import RECURSIVE_RULES, investigation_request
    out = []
    for a in risks[:2]:
        if a["rule"] in RECURSIVE_RULES:
            r = investigation_request(a, "recursive")
            out.append({"label": f"Why did this happen? ({a['entity_name']})", **r, "alert_id": a["id"]})
        else:
            r = investigation_request(a, "multi")
            out.append({"label": f"Deep-dive {a['entity_name']}", **r, "alert_id": a["id"]})
    out += [{"label": "How is fraud performing and are we missing fraud?", "pattern": "orchestrator",
             "question": "How is fraud performing and are we missing any fraudulent transactions?"},
            {"label": "What drives our chargebacks?", "pattern": "single",
             "question": "What is our chargeback rate and which reasons drive it?"}]
    return out
