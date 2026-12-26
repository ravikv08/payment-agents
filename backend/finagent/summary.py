"""Structured executive summary for agent answers.

Agents produce a plain-text answer (bullets prefixed with the specialist, a 'Recommended actions' block and a caveat).
This module turns it into the shape every UI card uses: headline, KPI chips, findings with a confidence label,
actions and caveats. It is deterministic parsing of the answer the agent already produced: it adds no facts and
exposes no model reasoning.
"""
from __future__ import annotations

import re

_KPI = [
    ("txns", "Transactions", r"([\d,]+) transactions"),
    ("approval_rate", "Approval rate", r"approval rate ([\d.]+%)"),
    ("approved_value", "Approved value", r"approved volume (\$[\d,.]+)"),
    ("fraud_bps", "Fraud", r"([\d.]+ bps) of volume"),
    ("chargeback_bps", "Chargeback rate", r"rate ([\d.]+ bps) of"),
    ("exposure", "Exposure", r"Exposure: .*?= (\$[\d,.]+)"),
]


def _confidence(text: str) -> str:
    t = text.lower()
    if "not corroborated" in t or "no incident record" in t or "not a confirmed" in t:
        return "hypothesis"
    if "corroborat" in t or "incident inc-" in t:
        return "corroborated"
    if "hypothesis" in t or "association" in t:
        return "hypothesis"
    return "measured"


def structure(answer: str) -> dict:
    # Claude writes light markdown: bold labels, # headings, * bullets, and the agent's name after the finding
    text = re.sub(r"^\s*#+\s+", "", (answer or "").replace("**", ""), flags=re.M)
    lines = [re.sub(r"^\s*[*-]\s+", "- ", ln).strip() for ln in text.splitlines() if ln.strip()]
    headline, findings, actions, caveats, notes, section = "", [], [], [], [], "findings"
    for ln in lines:
        low = ln.lower()
        if low.startswith("bottom line:"):
            headline = ln.split(":", 1)[1].strip()
        elif low.startswith("recommended actions"):
            section = "actions"
        elif low.startswith("caveat:"):
            caveats.append(ln.split(":", 1)[1].strip())
        elif ln.lstrip().startswith("- "):
            body = ln.lstrip()[2:].strip()
            if section == "actions":
                actions.append(body)
                continue
            m = re.match(r"\[(?P<agent>[a-z_]+)\]\s*(?P<text>.*)", body) or re.fullmatch(r"(?P<text>.*?)\s*\[(?P<agent>[a-z_]+)\]\.?", body)
            agent, text = (m["agent"], m["text"]) if m else ("agent", body)
            findings.append({"agent": agent, "text": text, "confidence": _confidence(text)})
        elif not headline and not findings and section == "findings":
            headline = ln.strip()
        else:
            notes.append(ln.strip())
    kpis, seen = [], set()
    for key, label, pat in _KPI:
        for f in findings:
            m = re.search(pat, f["text"])
            if m and key not in seen:
                kpis.append({"key": key, "label": label, "value": m.group(1).rstrip(".")})
                seen.add(key)
                break
    if not headline:
        lead = next((f for f in findings if f["confidence"] == "corroborated"),
                    next((f for f in findings if f["confidence"] == "hypothesis"), findings[0] if findings else None))
        headline = lead["text"] if lead else "No findings."
    # the most decision-relevant findings first: corroborated causes, then hypotheses, then measurements
    order = {"corroborated": 0, "hypothesis": 1, "measured": 2}
    signal = ("exposure", "missed", "blind spot", "worst", "explains", "drop", "operational issue", "top dispute", "grew most")
    def rank(f: dict) -> tuple:
        return (order[f["confidence"]], 0 if any(w in f["text"].lower() for w in signal) else 1)
    key_findings = sorted(findings, key=rank)[:4]
    return {"headline": headline, "kpis": kpis, "key_findings": key_findings, "findings": findings,
            "actions": actions, "caveats": caveats, "notes": notes}
