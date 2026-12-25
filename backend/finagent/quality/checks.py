"""Deterministic control nodes in the orchestrated flow (not agents: no model, no tool budget, no judgement).

data_quality  pre-flight gate before any specialist runs: is the data fresh, reconciled bronze->gold, complete?
policy_review post-report gate next to the rubric and judge: does the answer respect the non-negotiables
              (no PII, no autonomous money movement or blocking, sensitive actions routed to a human, synthetic
              label, evidence on every finding, no real company attached to a metric)?

Both are plain code so they cannot be talked out of their result. Each returns pass | warn | needs_review | fail
plus per-check detail and the query ids it used.
"""
from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta
from typing import Any

from finagent.analytics import Q
from finagent.security.guardrails import redact

REAL_COMPANIES = ["tabapay", "pathward", "dave", "chime", "venmo", "paypal", "cash app", "branch app"]
# The agent path never acts; it may only recommend. These phrasings claim an action was taken (or will be, unattended).
AUTONOMOUS = re.compile(r"\b(we|i|the agent|system) (have |has |will )?(automatically )?(blocked|suspended|terminated|frozen|"
                        r"froze|moved|transferred|refunded|reversed|offboarded|filed)\b|\bautomatically (block|suspend|"
                        r"freeze|refund|offboard|file)", re.I)
# Recommendations that change a customer's money, access or terms: a named human must approve them before anything
# happens. Investigations and model-feature suggestions are routine and are not listed.
SENSITIVE = {"sar_referral": re.compile(r"\bSAR\b"),
             "merchant_restriction": re.compile(r"offboard|suspend|terminat|restrict the merchant|block the merchant", re.I),
             "pricing_change": re.compile(r"review of pricing|pricing review|reprice|price change", re.I),
             "traffic_rerouting": re.compile(r"re-?rout", re.I)}


def _status(checks: list[dict]) -> str:
    order = ["pass", "warn", "needs_review", "fail"]
    return max((c["status"] for c in checks), key=order.index, default="pass")


async def data_quality(anchor: datetime, days: int, wallet: str = "any") -> dict[str, Any]:
    q = Q()
    start = (anchor - timedelta(days=days)).replace(minute=0, second=0, microsecond=0)
    p = {"s": str(start), "w": wallet}
    wf = "AND (:w = 'any' OR t.wallet = :w)"
    silver, gold = await asyncio.gather(q(f"""SELECT COUNT(*) AS n, MAX(t.txn_ts) AS latest,
            SUM(CASE WHEN t.status IS NULL OR t.merchant_id IS NULL OR t.amount_minor IS NULL OR t.processor_id IS NULL
                     THEN 1 ELSE 0 END) AS nulls,
            SUM(CASE WHEN t.amount_minor <= 0 THEN 1 ELSE 0 END) AS non_positive,
            COUNT(DISTINCT CAST(t.txn_ts AS DATE)) AS days_present
          FROM {{transactions}} t WHERE t.txn_ts >= CAST(:s AS TIMESTAMP) {wf}""", p), q("""SELECT SUM(g.txns) AS n, MAX(g.hour) AS latest_hour FROM {gold_txn_hourly} g
                       WHERE g.hour >= CAST(:s AS TIMESTAMP)""", {"s": str(start)}))
    silver, gold = silver[0], gold[0]
    latest = silver["latest"]
    latest = datetime.fromisoformat(str(latest)) if latest is not None and not isinstance(latest, datetime) else latest
    lh = gold["latest_hour"]
    lh = datetime.fromisoformat(str(lh)) if lh is not None and not isinstance(lh, datetime) else lh
    lag_h = (latest - lh).total_seconds() / 3600 if latest and lh else None
    checks = [
        {"check": "freshness", "status": "pass" if lag_h is not None and lag_h < 1 else "warn",
         "detail": f"gold lags silver by {lag_h:.2f} h" if lag_h is not None else "no data in window"},
        {"check": "completeness", "status": "pass" if (silver["nulls"] or 0) == 0 else "fail",
         "detail": f"{silver['nulls'] or 0} transactions with a null key field"},
        {"check": "amount_integrity", "status": "pass" if (silver["non_positive"] or 0) == 0 else "fail",
         "detail": f"{silver['non_positive'] or 0} non-positive amounts (integer minor units)"},
        {"check": "coverage", "status": "pass" if (silver["days_present"] or 0) >= days else "warn",
         "detail": f"{silver['days_present'] or 0} calendar days with data for a {days}-day window"},
    ]
    if wallet == "any":  # gold has no wallet column; the bronze->gold reconciliation is portfolio-level
        ok = (silver["n"] or 0) == (gold["n"] or 0)
        checks.insert(1, {"check": "silver_gold_reconciliation", "status": "pass" if ok else "fail",
                          "detail": f"silver {silver['n'] or 0:,} txns vs gold {gold['n'] or 0:,} for the window"})
    return {"status": _status(checks), "checks": checks, "rows_in_window": silver["n"] or 0,
            "window_start": str(start), "query_ids": q.ids}


def policy_review(answer: str, findings: dict[str, dict]) -> dict[str, Any]:
    _, pii = redact(answer)
    low = answer.lower()
    sensitive = [k for k, rx in SENSITIVE.items() if rx.search(answer)]
    missing_ev = sorted(a for a, f in findings.items()
                        if f and not any(isinstance(v, dict) and v.get("_evidence", {}).get("query_ids") is not None for v in f.values()))
    real = [c for c in REAL_COMPANIES if re.search(rf"\b{re.escape(c)}\b", low)]
    checks = [
        {"check": "no_pii", "status": "pass" if pii == 0 else "fail", "detail": f"{pii} PII-like pattern(s) in the answer"},
        {"check": "no_autonomous_action", "status": "fail" if AUTONOMOUS.search(answer) else "pass",
         "detail": "answer only recommends; no claim that money moved or an account was blocked"},
        {"check": "human_approval_for_sensitive_actions", "status": "needs_review" if sensitive else "pass",
         "detail": ("route to a human approver: " + ", ".join(sensitive)) if sensitive else "no sensitive recommendation"},
        {"check": "synthetic_label", "status": "pass" if "synthetic" in low else "warn",
         "detail": "answer states the data is synthetic" if "synthetic" in low else "synthetic-data label missing"},
        {"check": "evidence_on_every_finding", "status": "fail" if missing_ev else "pass",
         "detail": ("no query ids for: " + ", ".join(missing_ev)) if missing_ev else "every agent result carries query ids"},
        {"check": "no_real_company_metrics", "status": "fail" if real else "pass",
         "detail": ("real company named: " + ", ".join(real)) if real else "fictional names only"},
    ]
    return {"status": _status(checks), "checks": checks, "sensitive_actions": sensitive}
