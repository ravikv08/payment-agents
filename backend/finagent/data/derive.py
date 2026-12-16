"""PRD data-model tables derived from the core synthetic frames (transactions, chargebacks, settlements).

Kept separate from generate.py so the core generator stays readable. Everything here is synthetic and seeded.
Returns (tables, bronze_replays, ingest_delay_seconds, ground_truth_additions).
"""
from __future__ import annotations

from datetime import datetime, timedelta

import numpy as np
import pandas as pd


def derive_tables(rng: np.random.Generator, t: pd.DataFrame, cb: pd.DataFrame, st: pd.DataFrame,
                  anchor: datetime, special: dict):
    from finagent.data.generate import NETWORKS, PROCESSORS

    processors = pd.DataFrame([p[:3] for p in PROCESSORS], columns=["processor_id", "processor_name", "processor_type"])
    networks = pd.DataFrame(NETWORKS, columns=["network_id", "network_name", "network_type"])

    # ---- authorization_events: request + response per card txn, reversal events; business ts = event_ts
    card = t[t.network != "bank_rail"]
    n = len(card)
    lat = np.where(card.decline_code.to_numpy() == "96", rng.integers(8_000, 30_000, n),
                   np.round(rng.gamma(2.0, 120.0, n))).astype(np.int64)
    req = pd.DataFrame({"txn_id": card.txn_id.to_numpy(), "processor_id": card.processor_id.to_numpy(),
                        "event_type": "auth_request", "event_ts": card.txn_ts.to_numpy(), "response_code": None,
                        "latency_ms": np.zeros(n, dtype=np.int64)})
    rsp = pd.DataFrame({"txn_id": card.txn_id.to_numpy(), "processor_id": card.processor_id.to_numpy(),
                        "event_type": "auth_response", "event_ts": (card.txn_ts + pd.to_timedelta(lat, unit="ms")).to_numpy(),
                        "response_code": np.where(card.status.to_numpy() == "declined", card.decline_code.to_numpy(), "00"),
                        "latency_ms": lat})
    rv = card[card.status == "reversed"]
    rev = pd.DataFrame({"txn_id": rv.txn_id.to_numpy(), "processor_id": rv.processor_id.to_numpy(), "event_type": "reversal",
                        "event_ts": (rv.txn_ts + pd.to_timedelta(rng.integers(60, 86_400, len(rv)), unit="s")).to_numpy(),
                        "response_code": None, "latency_ms": np.zeros(len(rv), dtype=np.int64)})
    auth = pd.concat([req, rsp, rev], ignore_index=True)
    auth = auth[auth.event_ts <= pd.Timestamp(anchor)].sort_values("event_ts", kind="stable").reset_index(drop=True)
    auth.insert(0, "event_id", [f"AE{i:010d}" for i in range(1, len(auth) + 1)])
    from finagent.data.commercial import network_degradation
    from finagent.data.generate import SEED
    auth, a13 = network_degradation(auth, t, anchor, SEED)  # A13, own RNG stream

    # A11 late events / A12 duplicate replays (bronze-only phenomena; silver must absorb them)
    day_lo = pd.Timestamp(anchor.date() - timedelta(days=2))
    late = ((auth.processor_id == special["late_processor"]) & (auth.event_ts >= day_lo)
            & (auth.event_ts < day_lo + pd.Timedelta(days=1))).to_numpy()
    delay = rng.integers(1, 120, len(auth)).astype(np.int64)  # normal landing lag: seconds
    delay[late] = rng.integers(26 * 3600, 40 * 3600, int(late.sum()))
    replays = auth.sample(frac=0.005, random_state=int(rng.integers(0, 2**31)))

    # ---- refunds (2% of approved card purchases / pulls, 30% partial)
    pool = t[(t.status == "approved") & t.txn_type.isin(["card_purchase", "pull_from_card"])]
    r = pool[rng.random(len(pool)) < 0.02]
    part = rng.random(len(r)) < 0.3
    amt = np.where(part, np.round(r.amount_minor.to_numpy() * rng.uniform(0.2, 0.8, len(r))), r.amount_minor.to_numpy())
    refunds = pd.DataFrame({"txn_id": r.txn_id.to_numpy(), "merchant_id": r.merchant_id.to_numpy(),
                            "amount_minor": amt.astype(np.int64), "currency": "USD",
                            "refund_ts": (r.txn_ts + pd.to_timedelta(rng.integers(1, 20, len(r)), unit="D")).to_numpy(),
                            "reason": rng.choice(["customer_request", "duplicate", "service_issue"], len(r), p=[0.7, 0.1, 0.2])})
    refunds = refunds[refunds.refund_ts <= pd.Timestamp(anchor)].sort_values("refund_ts").reset_index(drop=True)
    refunds.insert(0, "refund_id", [f"RF{i:07d}" for i in range(1, len(refunds) + 1)])

    # ---- processing_fees (deterministic schedule, integer minor units; one row per approved txn)
    fees = fee_schedule(t[t.status == "approved"], [f"FEE{i:09d}" for i in range(1, int((t.status == "approved").sum()) + 1)])

    # ---- fraud_events (confirmed fraud with label lag) and fraud_alerts (model alerts with disposition)
    f = t[t.is_fraud]
    fe = pd.DataFrame({"txn_id": f.txn_id.to_numpy(), "fraud_type": f.fraud_type.to_numpy(),
                       "source": rng.choice(["chargeback", "customer_report", "investigation"], len(f), p=[0.5, 0.35, 0.15]),
                       "confirmed_ts": (f.txn_ts + pd.to_timedelta(rng.integers(1, 15, len(f)), unit="D")).to_numpy()})
    fe = fe[fe.confirmed_ts <= pd.Timestamp(anchor)].sort_values("confirmed_ts").reset_index(drop=True)
    fe.insert(0, "fraud_event_id", [f"FE{i:07d}" for i in range(1, len(fe) + 1)])
    al = t[t.model_flagged]
    confirmed = set(fe.txn_id)
    disp = np.where(al.txn_id.isin(confirmed), "confirmed_fraud",
                    np.where(al.is_fraud, "open", np.where(rng.random(len(al)) < 0.85, "false_positive", "open")))
    alerts = pd.DataFrame({"alert_id": [f"FA{i:07d}" for i in range(1, len(al) + 1)], "txn_id": al.txn_id.to_numpy(),
                           "alert_ts": (al.txn_ts + pd.Timedelta(seconds=1)).to_numpy(), "model_version": "fraud_model_v3",
                           "score": al.fraud_score.to_numpy(), "disposition": disp})

    # ---- dispute_events: lifecycle of each chargeback
    ev = [cb[["chargeback_id"]].assign(event_type="opened", event_ts=cb.dispute_ts)]
    worked = cb[cb.status != "open"]
    ev.append(worked[["chargeback_id"]].assign(event_type="evidence_submitted", event_ts=worked.dispute_ts + pd.Timedelta(days=7)))
    fin = cb[cb.status.isin(["won", "lost"])]
    ev.append(fin[["chargeback_id"]].assign(event_type=np.where(fin.status == "won", "resolved_won", "resolved_lost"),
                                             event_ts=fin.dispute_ts + pd.Timedelta(days=30)))
    de = pd.concat(ev, ignore_index=True)
    de = de[de.event_ts <= pd.Timestamp(anchor)].sort_values("event_ts", kind="stable").reset_index(drop=True)
    de.insert(0, "dispute_event_id", [f"DE{i:08d}" for i in range(1, len(de) + 1)])

    # ---- reconciliation_records: one per settlement batch, deterministic from settlements
    rec = pd.DataFrame({"recon_id": [f"RC{i:08d}" for i in range(1, len(st) + 1)], "settlement_id": st.settlement_id,
                        "merchant_id": st.merchant_id, "settlement_date": st.settlement_date, "rail": st.rail,
                        "expected_minor": st.expected_minor, "settled_minor": st.settled_minor,
                        "break_minor": st.expected_minor - st.settled_minor, "delay_hours": st.delay_hours})
    rec["recon_status"] = np.where(rec.break_minor != 0, "break", np.where(rec.delay_hours > 24, "late", "matched"))
    rec["reconciled_ts"] = pd.to_datetime(rec.settlement_date) + pd.Timedelta(hours=36)

    # ---- system_incidents: the evidence trail for A10 plus distractors
    D = lambda k: pd.Timestamp(anchor.date() - timedelta(days=k))  # noqa: E731
    incidents = pd.DataFrame([
        ("INC-2041", special["outage_processor"], "degraded_service", "sev2",
         "Elevated auth error rate (response 96) on card authorisations", D(1) + pd.Timedelta(hours=10, minutes=12),
         D(1) + pd.Timedelta(hours=16, minutes=4), "resolved"),
        ("INC-1987", "PRC03", "scheduled_maintenance", "sev4", "Planned maintenance window, no customer impact expected",
         D(40) + pd.Timedelta(hours=2), D(40) + pd.Timedelta(hours=3), "resolved"),
        ("INC-2011", special["late_processor"], "data_delay", "sev3", "Delayed event export to the data platform",
         D(2) + pd.Timedelta(hours=6), D(0) + pd.Timedelta(hours=2), "resolved"),
    ], columns=["incident_id", "processor_id", "incident_type", "severity", "summary", "start_ts", "end_ts", "status"])

    out_day = anchor.date() - timedelta(days=1)
    cday = card.txn_ts.dt.date
    base_days = [out_day - timedelta(days=k) for k in range(1, 8)]
    gt = {
        "processor_outage_date": str(out_day), "outage_processor": special["outage_processor"],
        "outage_incident_id": "INC-2041", "outage_decline_code": "96",
        "card_approval_rate_outage_day": round(float((card[cday == out_day].status == "approved").mean()), 4),
        "card_approval_rate_prior_7d": round(float((card[cday.isin(base_days)].status == "approved").mean()), 4),
        "outage_96_declines": int(((card.decline_code == "96") & (cday == out_day)).sum()),
        "late_auth_events": int(late.sum()), "duplicate_auth_events_replayed": int(len(replays)),
        "authorization_events_silver_rows": int(len(auth)),
        "network_degradation_network": "mastercard", "network_degradation_auths": a13["affected_auths"],
        "network_degradation_start": str(a13["start"]), "_a13": a13,
    }
    tables = {"processors": processors, "networks": networks, "authorization_events": auth, "refunds": refunds,
              "processing_fees": fees, "fraud_events": fe, "fraud_alerts": alerts, "dispute_events": de,
              "reconciliation_records": rec, "system_incidents": incidents}
    return tables, {"authorization_events": replays}, {"authorization_events": delay}, gt


def fee_schedule(a: pd.DataFrame, fee_ids: list[str]) -> pd.DataFrame:
    """Deterministic cost schedule per approved transaction (integer cents). Shared by the batch build and the live simulator."""
    am = a.amount_minor.to_numpy()
    is_card_pay = a.txn_type.isin(["card_purchase", "pull_from_card"]).to_numpy()
    return pd.DataFrame({
        "fee_id": fee_ids, "txn_id": a.txn_id.to_numpy(),
        "processor_id": a.processor_id.to_numpy(), "fee_ts": a.txn_ts.to_numpy(),
        "interchange_minor": np.where(is_card_pay, am * 150 // 10_000 + 10, 0).astype(np.int64),
        "network_fee_minor": np.where(a.network.to_numpy() != "bank_rail", am * 13 // 10_000 + 2, 3).astype(np.int64),
        "processor_fee_minor": (am * 10 // 10_000 + 5).astype(np.int64), "currency": "USD"})
