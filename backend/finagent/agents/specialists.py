"""The orchestrated specialists. Each = mission prompt (Claude mode) + deterministic plan/narrative (stand-in mode)."""
from __future__ import annotations

import re

from finagent.agents.base import SpecialistAgent, Task, pct, usd

WALLET_NAMES = {"apple_pay": "Apple Pay", "google_pay": "Google Pay", "samsung_pay": "Samsung Pay", "none": "non-wallet",
                "any": "all channels"}


def _w(t: Task) -> str:
    return WALLET_NAMES.get(t.wallet, t.wallet)


# ----------------------------------------------------------------------------- Transactions
def _tx_plan(t: Task):
    return [("txn_volume_summary", {"days": t.days, "wallet": t.wallet}),
            ("top_merchants", {"days": t.days, "wallet": t.wallet, "limit": 5}),
            ("decline_breakdown", {"days": t.days, "wallet": t.wallet}),
            ("daily_trend", {"days": t.days, "wallet": t.wallet})]


def _tx_narrate(t: Task, f: dict) -> str:
    v, tm, d, tr = (f.get(k, {}) for k in ("txn_volume_summary", "top_merchants", "decline_breakdown", "daily_trend"))
    lines = []
    if v:
        lines.append(f"- {v['total_txns']:,} transactions ({_w(t)}, last {t.days}d), approval rate {pct(v['approval_rate'])}, "
                     f"approved volume {usd(v['approved_usd'])}.")
        if v["by_type"]:
            b = v["by_type"][0]
            lines.append(f"- Largest product: {b['txn_type']} with {usd(b['approved_usd'])} approved "
                         f"({b['txns']:,} txns, {pct(b['approval_rate'])} approval).")
    if tm.get("merchants"):
        top = "; ".join(f"{m['merchant_name']} ({m['merchant_id']}) {usd(m['approved_usd'])}" for m in tm["merchants"][:3])
        lines.append(f"- Top merchants by approved volume: {top}.")
    if d.get("codes"):
        c = d["codes"][0]
        lines.append(f"- Top decline code {c['decline_code']} ({c['decline_reason']}): {c['declines']:,} declines, "
                     f"{pct(c['share'], 1)} of all declines, peaking on {c['peak_day']} ({c['peak_day_count']:,}).")
        c91 = next((c for c in d["codes"] if c["decline_code"] == "91"), None)
        if c91 and c91 is not c:
            lines.append(f"- Issuer-unavailable (91) declines: {c91['declines']:,}, peak {c91['peak_day']} "
                         f"({c91['peak_day_count']:,}) - check token service / issuer connectivity.")
    if tr.get("worst_day"):
        w = tr["worst_day"]
        lines.append(f"- Worst day: {w['day']} at {pct(w['approval_rate'])} approval.")
    lines.append("Caveat: synthetic dataset; approval rate counts reversals as non-approved.")
    return "\n".join(lines)


TRANSACTIONS = SpecialistAgent(
    "transactions", "Transactions Agent",
    "Mission: volume, approval rate, product mix (push-to-card, pull, A2A, issued-card purchases), top merchants, "
    "declines and daily trend. Use decline codes to separate issuer/network incidents from risk declines (59).",
    _tx_plan, _tx_narrate)


# ----------------------------------------------------------------------------- Fraud
def _fr_plan(t: Task):
    return [("deep_scan_missed_fraud", {"days": max(t.days, 30)}),  # slow: kicked off first, runs in background
            ("fraud_model_performance", {"days": t.days, "wallet": t.wallet}),
            ("missed_fraud_breakdown", {"days": max(t.days, 30)}),
            ("fraud_hotspot_merchants", {"days": max(t.days, 30), "limit": 10})]


def _fr_narrate(t: Task, f: dict) -> str:
    p, m, h, s = (f.get(k, {}) for k in ("fraud_model_performance", "missed_fraud_breakdown",
                                          "fraud_hotspot_merchants", "deep_scan_missed_fraud"))
    lines = []
    if p:
        lines.append(f"- Fraud ({_w(t)}, last {t.days}d): {p['fraud_txns']:,} confirmed cases, {usd(p['fraud_usd'])}, "
                     f"{p['fraud_bps_of_volume']} bps of volume. Model performance: precision {pct(p['precision'])}, "
                     f"recall {pct(p['recall'])} at threshold {p['threshold']}.")
        lines.append(f"- Missed (not flagged) fraud: {p['missed_fraud_txns']:,} txns, {usd(p['missed_fraud_usd'])}.")
    if m.get("segments"):
        g = m["segments"][0]
        lines.append(f"- Biggest miss segment (last {m['window_days']}d): {g['fraud_type']} on {WALLET_NAMES.get(g['wallet'], g['wallet'])} - "
                     f"{g['missed_txns']:,} txns, {usd(g['missed_usd'])}, avg model score {g['avg_score']}.")
    if s.get("blind_spot"):
        b = s["blind_spot"]
        lines.append(f"- Blind spot from deep scan: {WALLET_NAMES.get(b['wallet'], b['wallet'])} tokens aged {b['token_age']} - "
                     f"recall {pct(b['recall'])} on {b['fraud_txns']:,} fraud txns. Add token-age / device-binding features.")
    if h.get("merchants"):
        x = h["merchants"][0]
        lines.append(f"- Top fraud merchant: {x['merchant_name']} ({x['merchant_id']}) with {x['fraud_txns']:,} fraud txns, "
                     f"{pct(x['share_caught'])} caught by the model.")
    lines.append("Caveat: fraud labels are synthetic and fully observed; in production labels lag 30-90 days.")
    return "\n".join(lines)


FRAUD = SpecialistAgent(
    "fraud", "Fraud Agent",
    "Mission: fraud levels and fraud-model performance (precision, recall, missed fraud), where fraud is missed, "
    "and hotspot merchants. Start deep_scan_missed_fraud early: it is slow and runs in the background while you "
    "use the other tools.", _fr_plan, _fr_narrate)


# ----------------------------------------------------------------------------- Chargeback
def _cb_plan(t: Task):
    d = max(t.days, 30)  # disputes lag transactions; a 7-day dispute window is too noisy
    return [("chargeback_rate", {"days": d}), ("chargeback_reasons", {"days": d}),
            ("chargeback_merchants", {"days": d, "limit": 10})]


def _cb_narrate(t: Task, f: dict) -> str:
    r, rs, m = (f.get(k, {}) for k in ("chargeback_rate", "chargeback_reasons", "chargeback_merchants"))
    lines = []
    if r:
        lines.append(f"- Chargebacks (last {r['window_days']}d): {r['disputes']:,} disputes, {usd(r['disputed_usd'])}, "
                     f"rate {r['chargeback_rate_bps']} bps of {r['eligible_card_txns']:,} approved card txns. "
                     f"Win rate on decided cases {pct(r['win_rate_decided'])}.")
    if rs.get("reasons"):
        top = "; ".join(f"{x['reason_code']} {x['reason_description']} ({pct(x['share'], 1)})" for x in rs["reasons"][:3])
        lines.append(f"- Top reasons: {top}.")
    if m.get("merchants"):
        x = m["merchants"][0]
        lines.append(f"- Top dispute merchant: {x['merchant_name']} ({x['merchant_id']}) - {x['disputes']:,} disputes, "
                     f"{pct(x['top_reason_share'], 1)} reason {x['top_reason_code']}.")
    if t.days < 30:
        lines.append(f"- Window widened from {t.days}d to {r.get('window_days', 30)}d because disputes lag transactions.")
    lines.append("Caveat: Visa/Mastercard monitoring programs measure rates by network and month; this is a blended view.")
    return "\n".join(lines)


CHARGEBACK = SpecialistAgent(
    "chargeback", "Chargeback Agent",
    "Mission: dispute rate, reason codes (Visa 10.x/11.x/12.x/13.x, Mastercard 48xx), outcomes and the merchants "
    "driving disputes. Use at least a 30-day window: disputes lag transactions.", _cb_plan, _cb_narrate)


# ----------------------------------------------------------------------------- Data Analysis
def _da_plan(t: Task):
    return [("cross_signal_overlap", {}), ("loss_exposure", {})]


def _da_narrate(t: Task, f: dict) -> str:
    o, e = f.get("cross_signal_overlap", {}), f.get("loss_exposure", {})
    lines = []
    if o.get("overlap_merchants"):
        x = o["overlap_merchants"][0]
        lines.append(f"- {x['merchant_name']} ({x['merchant_id']}) is both a fraud hotspot ({x['fraud_txns']:,} fraud txns) and a "
                     f"top dispute source ({x['disputes']:,} disputes, mostly {x['dispute_top_reason']}).")
    if o.get("fraud_coded_dispute_share") is not None and o["inputs_available"]["chargeback"]:
        lines.append(f"- Fraud-coded disputes (10.4 / 4837) are {pct(o['fraud_coded_dispute_share'], 1)} of all disputes: "
                     "missed fraud converts into chargebacks.")
    for x in o.get("non_fraud_dispute_concentration", [])[:1]:
        lines.append(f"- Operational issue, not fraud: {x['merchant_name']} ({x['merchant_id']}) has {x['disputes']:,} disputes, "
                     f"{pct(x['top_reason_share'], 1)} reason {x['top_reason_code']} - review fulfilment / descriptor.")
    if e.get("total_exposure_usd") is not None:
        lines.append(f"- Exposure: missed fraud {usd(e['missed_fraud_usd'])} + expected dispute losses "
                     f"{usd(e['expected_dispute_loss_usd'])} = {usd(e['total_exposure_usd'])}.")
    elif e.get("missed_fraud_usd") is not None:
        lines.append(f"- Exposure from missed fraud: {usd(e['missed_fraud_usd'])} (dispute losses not in scope).")
    elif e.get("expected_dispute_loss_usd") is not None:
        lines.append(f"- Expected dispute losses: {usd(e['expected_dispute_loss_usd'])} (fraud model not in scope).")
        if e.get("saving_if_blind_spot_fixed_usd") is not None:
            lines.append(f"- Closing the blind spot to overall recall would save about {usd(e['saving_if_blind_spot_fixed_usd'])} "
                         "over the same window.")
    lines.append("Caveat: works only on upstream agents' findings (no direct table access); estimates are first-order.")
    return "\n".join(lines)


DATA_ANALYSIS = SpecialistAgent(
    "data_analysis", "Data Analysis Agent",
    "Mission: you start after the Fraud and Chargeback agents finish. Your tools read their findings (you have no "
    "table access). Connect signals across them: overlapping merchants, fraud turning into disputes, operational "
    "dispute drivers, and USD exposure.", _da_plan, _da_narrate)



# ----------------------------------------------------------------------------- Settlement
def _st_plan(t: Task):
    d = max(t.days, 14)
    return [("settlement_summary", {"days": d}), ("settlement_exceptions", {"days": d, "limit": 5})]


def _st_narrate(t: Task, f: dict) -> str:
    s, e = f.get("settlement_summary", {}), f.get("settlement_exceptions", {})
    lines = []
    if s:
        lines.append(f"- Settlement (last {s['window_days']}d): {s['batches']:,} batches, expected {usd(s['expected_usd'])}, "
                     f"funded {usd(s['funded_usd'])}, on-time rate {pct(s['on_time_rate'])}.")
        lines.append(f"- Exceptions: {s['delayed_batches']:,} delayed batches, {s['short_paid_batches']:,} short-paid batches, "
                     f"unreconciled break {usd(s['break_usd'])}.")
    if e.get("late_funding"):
        x = e["late_funding"][0]
        lines.append(f"- Late funding cluster: {x['late_batches']:,} {x['rail']} batches for {x['settlement_date']} "
                     f"funded {x['avg_delay_hours']}h after value date on average.")
    if e.get("reconciliation_breaks"):
        x = e["reconciliation_breaks"][0]
        lines.append(f"- Largest reconciliation break: {x['merchant_name']} ({x['merchant_id']}) short {usd(x['break_usd'])} "
                     f"across {x['short_batches']:,} batches, {x['first_date']} to {x['last_date']}.")
    lines.append("Caveat: funding times are synthetic; production would reconcile against bank statements (BAI2/camt.053).")
    return "\n".join(lines)


SETTLEMENT = SpecialistAgent(
    "settlement", "Settlement Agent",
    "Mission: settlement and funding health: expected vs funded amounts, late funding by rail and value date, and "
    "merchants with reconciliation breaks. Use at least a 14-day window.", _st_plan, _st_narrate)


# ----------------------------------------------------------------------------- Compliance
def _co_plan(t: Task):
    d = max(t.days, 30)
    return [("screening_summary", {"days": d}), ("structuring_candidates", {"days": d})]


def _co_narrate(t: Task, f: dict) -> str:
    s, c = f.get("screening_summary", {}), f.get("structuring_candidates", {})
    lines = []
    if s:
        lines.append(f"- Screening (last {s['window_days']}d): {s['screenings']:,} screenings, review rate {pct(s['review_rate'])}.")
        if s["sanctions_hit_senders"]:
            h = s["sanctions_hit_senders"][0]
            lines.append(f"- Sanctions hits: sender {h['sender_id']} with {h['hits']:,} hits; confirm the transactions were held.")
    for x in c.get("candidates", [])[:2]:
        lines.append(f"- Possible structuring: sender {x['sender_id']} made {x['near_threshold_transfers']:,} transfers just under "
                     f"the $3,000 review threshold ({usd(x['total_usd'])}, {x['first_day']} to {x['last_day']}); rules escalated "
                     f"{x['escalated_by_rules']:,} of them. Recommend SAR review.")
    lines.append("Caveat: decisions on SAR filing and sanctions stay with the compliance officer; this is triage only.")
    return "\n".join(lines)


COMPLIANCE = SpecialistAgent(
    "compliance", "Compliance Agent",
    "Mission: AML / sanctions triage: screening outcomes, sanctions hits, and structuring that single-transaction rules miss. "
    "You recommend; humans decide. Never state that a customer committed a crime.", _co_plan, _co_narrate)


# ----------------------------------------------------------------------------- Pattern 1: single agent
from finagent.data.generate import DECLINE as DECLINE_NAMES  # noqa: E402
def _wf(t: Task) -> list:
    return [] if t.wallet == "any" else [{"dimension": "wallet", "value": t.wallet}]


def _ti_plan(t: Task):
    return [("txn_volume_summary", {"days": t.days, "wallet": t.wallet}),
            ("top_merchants", {"days": t.days, "wallet": t.wallet, "limit": 5}),
            ("decline_breakdown", {"days": t.days, "wallet": t.wallet}),
            ("metric_daily", {"metric": "approval_rate", "days": max(t.days, 7), "filters": _wf(t)})]


def _ti_followup(t: Task, f: dict):
    """Evidence-driven next step: if one day stands out, explain it (where, which code) and look for corroboration."""
    m = f.get("metric_daily", {})
    if "segment_breakdown" in f or not m.get("series") or not m.get("worst_day"):
        return []
    vals = [x["value"] for x in m["series"] if x["value"] is not None]
    w = m["worst_day"]
    if len(vals) < 3 or (sum(vals) / len(vals)) - w["value"] < 0.01:  # < 1pp below window mean: nothing to explain
        return []
    seg = lambda dim: ("segment_breakdown", {"metric": "approval_rate", "day": w["day"], "baseline_days": 7,  # noqa: E731
                                             "dimension": dim, "filters": _wf(t)})
    # competing hypotheses, tested in parallel: processor-side, issuer-side; then the decline-code signature
    return [seg("processor_id"), seg("issuer_id"), seg("decline_code"), ("incident_log", {"days": max(t.days, 7)})]


def _ti_narrate(t: Task, f: dict) -> str:
    text = _tx_narrate(t, {k: f[k] for k in ("txn_volume_summary", "top_merchants", "decline_breakdown") if k in f})
    body, _, caveat = text.rpartition("Caveat:")
    lines = [body.rstrip()]
    m = f.get("metric_daily", {})
    segs = {v["dimension"]: v for k, v in f.items() if k.startswith("segment_breakdown") and v.get("values")}
    if m.get("worst_day"):
        w = m["worst_day"]
        lines.append(f"- Worst approval day: {w['day']} at {pct(w['value'])} on {w['n']:,} txns.")
    hyps = [segs[d] for d in ("processor_id", "issuer_id") if d in segs]
    if hyps:
        best = max(hyps, key=lambda x: x["values"][0]["share_of_change"] or 0)
        top = best["values"][0]
        label = "processor" if best["dimension"] == "processor_id" else "issuer"
        lines.append(f"- On {best['day']} approval was {pct(best['segment_metric_day'])} vs {pct(best['segment_metric_baseline'])} over "
                     f"the prior 7 days. Most concentrated explanation: {label} {top['value']} ({pct(top['share_of_change'], 0)} of the "
                     f"drop; approval {pct(top['metric_day'])} vs {pct(top['metric_baseline'])}).")
        other = [h for h in hyps if h is not best]
        for o in other:
            ot = o["values"][0]
            olabel = "processor" if o["dimension"] == "processor_id" else "issuer"
            lines.append(f"- Alternative tested: {olabel} split, where the largest contributor ({ot['value']}) explains only "
                         f"{pct(ot['share_of_change'], 0)} of the drop.")
        sc = segs.get("decline_code")
        codes = [v for v in (sc or {}).get("mix_shift", []) if v["value"] != "none"]
        if codes:
            c = codes[0]
            lines.append(f"- Decline code that grew most: {c['value']} ({DECLINE_NAMES.get(c['value'], 'other')}), "
                         f"{pct(c['share_day'])} of attempts that day vs {pct(c['share_baseline'])} in the baseline.")
        inc = f.get("incident_log") or {}
        hit = [i for i in inc.get("incidents", []) if i["processor_id"] == top["value"] and i["start_ts"][:10] == best["day"]]
        if hit:
            i0 = hit[0]
            lines.append(f"- Corroborating evidence: incident {i0['incident_id']} ({i0['severity']}, {i0['incident_type']}) on "
                         f"{i0['processor_id']} from {i0['start_ts'][11:16]} to {(i0['end_ts'] or '')[11:16]} UTC. "
                         f"Supported hypothesis: a processor-side outage, not issuer or fraud behaviour.")
        else:
            lines.append(f"- No incident record matches this {label} and day, so this explanation is a hypothesis, not a confirmed cause.")
        caveat = (" contribution analysis shows association, not causation; it is treated as causal only where an "
                  "independent incident record corroborates it. Synthetic dataset.")
    return "\n".join(lines) + "\nCaveat:" + caveat


TRANSACTION_INTEL = SpecialistAgent(
    "transaction_intel", "Transaction Intelligence Agent",
    "Mission: answer operator questions about payment volume, approvals, declines and merchants on your own, end to end. "
    "Use metric_daily to find the worst day, segment_breakdown by processor_id AND issuer_id (competing hypotheses) and by "
    "decline_code to explain it, and "
    "incident_log to look for corroborating evidence. Distinguish correlation from causation. For every figure, name the "
    "time window it covers.", _ti_plan, _ti_narrate, _ti_followup)

# The orchestrator's Transactions specialist reuses the Transaction Intelligence plan, follow-up and narration
# (decided from the Phase 2 single-vs-multi benchmark; see docs/EVALUATION.md).
TRANSACTIONS = SpecialistAgent("transactions", "Transactions Agent", TRANSACTION_INTEL.mission, _ti_plan, _ti_narrate, _ti_followup)


# ----------------------------------------------------------------------------- Network & Processor Performance
def _np_plan(t: Task):
    d = t.days
    return [("network_performance", {"days": d}), ("processor_performance", {"days": d}), ("incident_log", {"days": d})]


def _np_narrate(t: Task, f: dict) -> str:
    n, p, inc = f.get("network_performance", {}), f.get("processor_performance", {}), f.get("incident_log", {})
    lines = []
    for x in [x for x in n.get("networks", []) if x["network"] in ("visa", "mastercard")]:
        lines.append(f"- {x['network'].title()}: {x['txns']:,} txns, approval {pct(x['approval_rate'])} vs "
                     f"{pct(x['baseline_approval_rate'])} in the prior {n['window_days']}d ({x['approval_change_pp']:+.2f} pp), "
                     f"p95 auth latency {x['p95_latency_ms']:,.0f} ms."
                     if x["p95_latency_ms"] is not None and x["approval_change_pp"] is not None else
                     f"- {x['network'].title()}: {x['txns']:,} txns, approval {pct(x['approval_rate'])}.")
    deg = [x for x in n.get("networks", []) if x.get("degraded_minutes")]
    for x in deg[:2]:
        lines.append(f"- {x['network'].title()} reported {x['degraded_minutes']:,.0f} degraded/outage minutes "
                     f"(availability {pct(x['availability'])}).")
    procs = p.get("processors", [])
    worst = next((x for x in procs if x["processor_id"] == p.get("largest_approval_drop")), None)
    if worst:
        lines.append(f"- Processor {worst['processor_id']} has the largest approval drop: {pct(worst['approval_rate'])} vs "
                     f"{pct(worst['baseline_approval_rate'])} ({worst['approval_change_pp']:+.2f} pp); system-error (96) "
                     f"declines {pct(worst['decline_96_rate'])} vs {pct(worst['baseline_decline_96_rate'])}.")
        hit = [i for i in inc.get("incidents", []) if i["processor_id"] == worst["processor_id"]]
        if hit:
            lines.append(f"- Corroborated by incident {hit[0]['incident_id']} ({hit[0]['severity']}, {hit[0]['incident_type']}) "
                         f"on {worst['processor_id']}.")
        else:
            lines.append(f"- No incident record for {worst['processor_id']} in the window: treat the drop as unexplained.")
    elif procs:
        lines.append("- No processor's approval rate fell versus the prior window.")
    lines.append("Caveat: a network is the card scheme (Visa, Mastercard); a processor is the platform that routes the "
                 "authorisation. Latency p95 is a response-weighted mean of hourly p95s.")
    return "\n".join(lines)


NETWORK = SpecialistAgent(
    "network", "Network & Processor Performance Agent",
    "Mission: card-network (Visa, Mastercard, Amex, Discover, bank rail) and processor health: approval rates vs the "
    "prior window, issuer-unavailable (91) and system-error (96) declines, auth latency, network status events, "
    "availability, and incidents that corroborate a processor problem. Keep networks and processors distinct.",
    _np_plan, _np_narrate)


# ----------------------------------------------------------------------------- Revenue & Profitability
def _rv_plan(t: Task):
    d = max(t.days, 7)  # a single day is too noisy for unit economics
    return [("revenue_summary", {"days": d}), ("merchant_profitability", {"days": d, "limit": 5})]


def _rv_narrate(t: Task, f: dict) -> str:
    r, m = f.get("revenue_summary", {}), f.get("merchant_profitability", {})
    lines = []
    if r.get("current"):
        c, b = r["current"], r["baseline_window"]
        lines.append(f"- Revenue {usd(c['revenue_usd'])} and net revenue {usd(c['net_revenue_usd'])} in the last "
                     f"{r['window_days']}d (prior window {usd(b['revenue_usd'])} / {usd(b['net_revenue_usd'])}); net margin "
                     f"{pct(c['net_margin_rate'])} vs {pct(b['net_margin_rate'])}, take rate {c['take_rate_bps']:.2f} bps.")
        if r.get("by_product"):
            p = r["by_product"][0]
            lines.append(f"- Largest revenue product: {p['txn_type']} with {usd(p['revenue_usd'])} revenue at "
                         f"{pct(p['net_margin_rate'])} net margin.")
    if m.get("top_by_net_revenue"):
        top = "; ".join(f"{x['merchant_name']} ({x['merchant_id']}) {usd(x['net_revenue_usd'])}" for x in m["top_by_net_revenue"][:3])
        lines.append(f"- Top merchants by net revenue: {top}.")
    if m.get("lowest_margin"):
        x = m["lowest_margin"][0]
        lines.append(f"- Lowest margin: {x['merchant_name']} ({x['merchant_id']}) at {pct(x['net_margin_rate'])} on "
                     f"{x['txns']:,} txns ({x['pricing_plan']} plan): review pricing (human decision).")
    if m.get("negative_margin_merchants"):
        lines.append(f"- {m['negative_margin_merchants']} merchant(s) are net-negative after pass-through costs.")
    lines.append("Caveat: revenue = merchant fees on approved transactions; costs = interchange + network + processor "
                 "fees. Refunds, losses and fixed costs are excluded.")
    return "\n".join(lines)


REVENUE = SpecialistAgent(
    "revenue", "Revenue & Profitability Agent",
    "Mission: unit economics: revenue (merchant fees), pass-through costs, net revenue, net margin and take rate vs the "
    "prior window, by product and by merchant, and which merchants are low or negative margin. Never recommend a price "
    "change as an action taken; it is a human decision.", _rv_plan, _rv_narrate)

# ----------------------------------------------------------------------------- Knowledge Graph (Phase 5)
ENTITY_RX = [("incident", r"\bINC-\d{3,6}\b"), ("sender", r"\bS\d{5}\b"), ("merchant", r"\bM\d{4}\b"),
             ("card", r"\btok_[0-9a-f]{16}\b"), ("processor", r"\bPRC\d{2}\b"), ("issuer", r"\bISS\d{2}\b"),
             ("sponsorbank", r"\bSB\d{2}\b")]
RING_RX = r"\bring\b|\brings\b|mule|collu|shar\w* (the same |a |any )?cards?|same cards?|linked senders"
INCIDENT_RX = r"incident|outage|blast radius"


def entities_in(text: str) -> list[tuple[str, str]]:
    found = []
    for typ, rx in ENTITY_RX:
        found += [(m.start(), typ, m.group(0)) for m in re.finditer(rx, text, re.I)]
    return [(typ, eid.upper() if typ != "card" else eid.lower()) for _, typ, eid in sorted(found)]


def _gr_plan(t: Task):
    q = t.question
    ents = entities_in(q)
    inc = [e for e in ents if e[0] == "incident"]
    rest = [e for e in ents if e[0] != "incident"]
    steps = []
    if inc or (re.search(INCIDENT_RX, q, re.I) and not rest):
        steps.append(("incident_blast_radius", {"incident_id": inc[0][1] if inc else "latest", "limit": 5}))
    if len(rest) >= 2 or (inc and rest):
        (a_t, a_i), (b_t, b_i) = (rest + inc)[:2]
        steps.append(("graph_path", {"from_type": a_t, "from_id": a_i, "to_type": b_t, "to_id": b_i, "max_hops": 4}))
    elif len(rest) == 1:
        steps.append(("graph_neighbourhood", {"entity_type": rest[0][0], "entity_id": rest[0][1], "hops": 2, "limit": 5}))
    if re.search(RING_RX, q, re.I) or not steps:
        steps.append(("shared_card_rings", {"days": max(t.days, 30), "min_senders": 3, "min_shared_cards": 2}))
    return steps


def _gr_narrate(t: Task, f: dict) -> str:
    lines = []
    r = f.get("shared_card_rings")
    if r:
        if r.get("rings"):
            for g in r["rings"][:3]:
                mer = ", ".join(m["merchant_id"] for m in g["merchants"][:3])
                lines.append(f"- Linked sender group: {g['sender_count']} senders ({', '.join(g['senders'][:6])}) share "
                             f"{len(g['shared_cards'])} card tokens; {g['txns']:,} payments worth {usd(g['amount_usd'])} to {mer}. "
                             f"The fraud model flagged {g['model_flagged_txns']} of them (average score {g['avg_fraud_score']:.2f}).")
            lines.append(f"- {r['ring_count']} group(s) met the rule (at least {r['rule']['min_senders']} senders, each "
                         f"linked by at least {r['rule']['min_shared_cards']} shared cards) in the last {r['window_days']} days.")
        else:
            lines.append(f"- No sender group shares cards above the rule in the last {r['window_days']} days.")
    b = f.get("incident_blast_radius")
    if b and b.get("found"):
        i, d, p = b["incident"], b["during"], b["same_hours_day_before"]
        lines.append(f"- Incident {i['incident_id']} on {i['processor_id']} ({i['severity']}): {d['txns']:,} payments from "
                     f"{d['merchants']:,} merchants were routed there during the incident; {d['declines_96']:,} failed with "
                     f"system error (96), worth {usd(d['declined_96_usd'])}, vs {p['declines_96']:,} in the same hours a day earlier.")
        if b["most_affected_merchants"]:
            m = b["most_affected_merchants"][0]
            lines.append(f"- {b['top10_clients_with_96_declines']} top-10 clients had 96 declines; most affected merchant "
                         f"{m['merchant_name']} ({m['merchant_id']}) with {m['declines_96']} failed payments.")
    elif b:
        lines.append(f"- Incident {b['incident_id']} is not in the incident log.")
    pth = f.get("graph_path")
    if pth:
        if pth.get("found"):
            hops = " -> ".join(f"{v['vertex_type']} {v['entity_id']}" for v in pth["path"])
            rels = ", ".join(e["relationship"] for e in pth["edges"])
            lines.append(f"- Connection ({pth['hops']} hops): {hops} via {rels}.")
            if pth["hops"] == 2 and pth["path"][1]["vertex_type"] == "Card":
                lines.append("- Both ends used the same card token: a direct shared-instrument link.")
        else:
            lines.append(f"- No connection found: {pth.get('reason')}.")
    n = f.get("graph_neighbourhood")
    if n:
        if n.get("found"):
            e = n["entity"]
            parts = "; ".join(f"{r['neighbours']} {r['neighbour_type'].lower()}(s) via {r['relationship']}" for r in n["by_relationship"][:4])
            lines.append(f"- {e['vertex_type']} {e['entity_id']} has {n['degree']} direct links: {parts}.")
            linked = n.get("linked_same_type") or []
            if linked:
                lines.append(f"- {len(linked)} other {e['vertex_type'].lower()}(s) share at least 2 neighbours with it, most "
                             f"strongly {linked[0]['vertex_id'].split(':', 1)[1]} ({linked[0]['shared_neighbours']} shared).")
        else:
            lines.append(f"- {n['entity']} is not in the knowledge graph.")
    lines.append("Caveat: graph links show shared instruments and counterparties, not intent; a linked group is a pattern "
                 "for human review, never an automatic block. The graph is rebuilt with each batch of data.")
    return "\n".join(lines)


GRAPH = SpecialistAgent(
    "graph", "Knowledge Graph Agent",
    "Mission: answer relationship questions over the payments knowledge graph built from the ontology: who or what is "
    "connected to an entity, how two entities are connected, groups of senders sharing card tokens (possible rings), and "
    "what an incident touched. Cite the path or group as evidence. A link is not proof of fraud; never recommend blocking.",
    _gr_plan, _gr_narrate)

SPECIALISTS = {a.name: a for a in (TRANSACTIONS, FRAUD, CHARGEBACK, SETTLEMENT, COMPLIANCE, NETWORK, REVENUE, GRAPH, DATA_ANALYSIS)}
