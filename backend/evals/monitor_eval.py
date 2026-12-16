"""Replay the persistent monitor over the last N days of synthetic data and score its alerts against the planted labels.

In scope: abrupt, transaction-level anomalies an hourly KPI rule can see (A1 issuer/Apple Pay outage, A3 card-testing
bursts, A10 processor outage). Out of scope by design: slow-burn or non-transaction anomalies (A2 ATO drift, disputes,
settlement, compliance, data-platform) which belong to the specialists and the DQ checks.

An alert is a true positive when one of the hourly windows it counted overlaps a label window and its entity is
consistent with the label (overall rules match any in-scope label). Recall = in-scope labels overlapping the replay
that got at least one matching alert. Labels: synthetic ground truth written by the generator; the monitor never reads them.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
from datetime import datetime, timedelta

from finagent.agents.monitor import Monitor
from finagent.config import SETTINGS
from finagent.data.store import get_store

IN_SCOPE = {"A1": {"ISS06", "apple_pay"}, "A3": {"M0042"}, "A10": {"PRC02"}}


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
        match = [aid for aid, (s, e, ents) in lab.items()
                 if any(s <= w < e or s <= w + timedelta(hours=1) <= e for w in wins) and (a["entity"] == "all" or a["entity"] in ents)]
        hit.update(match)
        rows.append({"alert": a["dedup_key"], "occurrences": a["occurrences"], "matches": match})
    eligible = [aid for aid, (s, e, _) in lab.items() if e > start]
    tp = sum(1 for x in rows if x["matches"])
    return {"replay_days": days, "ticks": r["ticks_this_call"], "seconds": round(secs, 2), "alerts": len(alerts), "true_positive_alerts": tp,
            "precision": round(tp / len(alerts), 3) if alerts else None,
            "confirmed_alerts_2plus_windows": sum(1 for x in rows if x["occurrences"] >= 2),
            "precision_confirmed": round(sum(1 for x in rows if x["matches"] and x["occurrences"] >= 2) /
                                         max(1, sum(1 for x in rows if x["occurrences"] >= 2)), 3),
            "labels_in_scope": eligible, "labels_detected": sorted(set(eligible) & hit),
            "recall": round(len(set(eligible) & hit) / len(eligible), 3) if eligible else None, "detail": rows}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, nargs="+", default=[7, 14])
    args = ap.parse_args()
    for d in args.days:
        out = asyncio.run(run(d))
        print(json.dumps(out, indent=1))
