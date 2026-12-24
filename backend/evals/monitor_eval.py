"""Replay the persistent monitor over the last N days of synthetic data and score its alerts against the planted labels.

In scope: hourly rules (A1 issuer/Apple Pay outage, A3 card-testing bursts, A10 processor outage) and daily business
rules (A4 dispute spike, A5 late settlement, A6 short-paid settlements, A13 network latency). Out of scope by design:
slow-burn ATO (A2), compliance (A7, A8), security (A9) and data-platform (A11, A12) anomalies, which belong to the
specialists and the DQ checks. "Confirmed" = an hourly alert seen in 2+ windows, or any daily alert.

An alert is a true positive when one of the hourly windows it counted overlaps a label window and its entity is
consistent with the label (overall rules match any in-scope label). Recall = in-scope labels overlapping the replay
that got at least one matching alert. Labels: synthetic ground truth written by the generator; the monitor never reads them.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from datetime import datetime, timedelta

os.environ.setdefault("FINAGENT_LLM", "standin")  # billing is opt-in: a key alone must not turn this eval into paid calls
from finagent.agents.monitor import Monitor  # noqa: E402
from finagent.config import SETTINGS  # noqa: E402
from finagent.data.store import get_store  # noqa: E402

IN_SCOPE = {"A1": {"ISS06", "apple_pay"}, "A3": {"M0042"}, "A10": {"PRC02"}, "A4": {"M0107"}, "A5": {"visa_direct"},
            "A6": {"M0150"}, "A13": {"mastercard"}}
HOURLY_LABELS = {"A1", "A3", "A10"}  # an overall (entity 'all') alert can only be credited to these short, sharp events
DAILY = {"settlement_break", "late_settlement", "chargeback_spike", "network_latency_spike", "merchant_fraud_loss_spike"}


async def run(days: int) -> dict:
    labels = await get_store().query(f"SELECT anomaly_id, entity_id, CAST(start_ts AS STRING) s, CAST(end_ts AS STRING) e "
                                     f"FROM {SETTINGS.table('anomaly_labels')}", {}, 50)
    lab = {r["anomaly_id"]: (datetime.fromisoformat(r["s"]), datetime.fromisoformat(r["e"]), IN_SCOPE[r["anomaly_id"]])
           for r in labels if r["anomaly_id"] in IN_SCOPE}
    m = Monitor(f"eval-{days}d")
    m.reset()
    st = await m.init(lookback_days=days)
    t0 = time.perf_counter()
    r = await m.run_until()
    secs = time.perf_counter() - t0
    start = datetime.fromisoformat(st["cursor"])
    alerts = m.alerts()
    rows, hit = [], set()
    for a in alerts:
        wins = [datetime.fromisoformat(w) for w in a["details"]["windows"]]
        daily = a["rule"] in DAILY
        if daily:  # a daily alert's window is the whole day it evaluated (settlement value dates: the day before too)
            wins = [w + timedelta(hours=h) for w in wins for h in range(-24, 24)]
        match = [aid for aid, (s, e, ents) in lab.items()
                 if any(s <= w < e or s <= w + timedelta(hours=1) <= e for w in wins) and ((a["entity"] == "all" and aid in HOURLY_LABELS) or a["entity"] in ents)]
        hit.update(match)
        rows.append({"alert": a["dedup_key"], "occurrences": a["occurrences"], "matches": match, "daily": daily})
    eligible = [aid for aid, (s, e, _) in lab.items() if e > start]
    tp = sum(1 for x in rows if x["matches"])
    return {"replay_days": days, "ticks": r["ticks_this_call"], "seconds": round(secs, 2), "alerts": len(alerts), "true_positive_alerts": tp,
            "precision": round(tp / len(alerts), 3) if alerts else None,
            "confirmed_alerts": sum(1 for x in rows if x["occurrences"] >= 2 or x["daily"]),
            "precision_confirmed": round(sum(1 for x in rows if x["matches"] and (x["occurrences"] >= 2 or x["daily"])) /
                                         max(1, sum(1 for x in rows if x["occurrences"] >= 2 or x["daily"])), 3),
            "labels_in_scope": eligible, "labels_detected": sorted(set(eligible) & hit),
            "recall": round(len(set(eligible) & hit) / len(eligible), 3) if eligible else None, "detail": rows}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, nargs="+", default=[7, 14])
    args = ap.parse_args()
    results = []
    for d in args.days:
        out = asyncio.run(run(d))
        print(json.dumps(out, indent=1))
        results.append({k: v for k, v in out.items() if k != "detail"})
    from pathlib import Path
    Path(__file__).resolve().parents[1].joinpath("data", "monitor_eval.json").write_text(json.dumps(
        {"note": "in-sample: thresholds were tuned on this dataset", "runs": results}, indent=1))
