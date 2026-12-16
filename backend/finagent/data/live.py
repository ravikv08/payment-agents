"""Simulated live ingestion (SIMULATED, not a live integration).

A simulation clock starts at the end of the batch dataset and advances in steps. Each step:

    sample realistic transactions for the window (bootstrapped from the same hour of day in the last 14 days)
      -> apply active scenarios (processor outage, network outage, fraud spike, merchant incident, settlement discrepancy)
      -> append to bronze (JSON payload) and silver (typed) with fees and auth events
      -> on day rollover, create the previous day's settlement batches and reconciliation records
      -> rebuild Gold marts
      -> publish a `batch_landed` event (dashboards refresh; the persistent monitor evaluates the new windows)

Runs against a private copy of the base database (data/live/finagent_live.duckdb) so the batch dataset, the tests
and the evals stay reproducible. Writes go through the store's privileged write path, never through agent tools.
"""
from __future__ import annotations

import asyncio
import json
import shutil
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from finagent.data import commercial
from finagent.data.derive import fee_schedule
from finagent.data.medallion import SCHEMA, gold_sql

SCENARIOS: dict[str, dict[str, Any]] = {
    "processor_outage": {"kind": "processor", "label": "Processor outage", "default": "PRC03",
                         "effect": "85% of approved card auths on the processor fail with 96 (system malfunction)"},
    "network_outage": {"kind": "network", "label": "Card network outage", "default": "mastercard",
                       "effect": "60% of approved auths on the network fail with 91 (issuer or switch inoperative); latency 10x"},
    "fraud_spike": {"kind": "merchant", "label": "Card-testing fraud spike", "default": None,
                    "effect": "Bursts of $0.50-$2.50 pulls with stolen cards at one merchant"},
    "merchant_incident": {"kind": "merchant", "label": "Merchant integration incident", "default": None,
                          "effect": "45% of the merchant's approved transactions fail with 14 (invalid card) after a bad release"},
    "settlement_discrepancy": {"kind": "merchant", "label": "Settlement discrepancy", "default": None,
                               "effect": "The merchant's next settlement batches are short-paid by 3%"},
}
TXN_COLS = [c for c, _, _ in SCHEMA["transactions"]]
FEE_COLS = [c for c, _, _ in SCHEMA["processing_fees"]]
AUTH_COLS = [c for c, _, _ in SCHEMA["authorization_events"]]
SET_COLS = [c for c, _, _ in SCHEMA["settlements"]]
REC_COLS = [c for c, _, _ in SCHEMA["reconciliation_records"]]


@dataclass
class Scenario:
    id: str
    type: str
    target: str
    start: datetime
    end: datetime

    def active(self, t: datetime) -> bool:
        return self.start <= t < self.end


@dataclass
class LiveState:
    sim_now: datetime
    running: bool = False
    step_minutes: int = 10
    interval_s: float = 3.0
    ticks: int = 0
    txns_ingested: int = 0
    scenarios: list[Scenario] = field(default_factory=list)
    last_tick: dict = field(default_factory=dict)


def prepare_live_db(base: str | Path, live_dir: str | Path) -> Path:
    """Fresh private copy of the base dataset for this live session."""
    live_dir = Path(live_dir)
    live_dir.mkdir(parents=True, exist_ok=True)
    dst = live_dir / "finagent_live.duckdb"
    for p in (dst, dst.with_suffix(".duckdb.wal")):
        p.unlink(missing_ok=True)
    shutil.copyfile(base, dst)
    return dst


class LiveEngine:
    def __init__(self, store, seed: int = 11):
        self.store = store
        self.rng = np.random.default_rng(seed)
        self.subscribers: set[asyncio.Queue] = set()
        self._task: asyncio.Task | None = None
        self.on_batch = None  # async callback(summary) -> list[alerts]; wired to the persistent monitor by the app
        self._load()

    # ------------------------------------------------------------------ setup
    def _load(self) -> None:
        def go(con):
            anchor = con.execute("SELECT MAX(txn_ts) FROM transactions").fetchall()[0][0]
            hist = con.execute(f"SELECT {', '.join(TXN_COLS)} FROM transactions WHERE txn_ts >= ? - INTERVAL 14 DAY",
                               [anchor]).df()
            merch = con.execute("SELECT * FROM merchants").df()
            seq = con.execute("SELECT COUNT(*) FROM transactions WHERE txn_id LIKE 'L%'").fetchall()[0][0]
            return anchor, hist, merch, seq
        anchor, hist, merch, seq = self.store.write(go)
        # history without the planted one-off incidents: their declines become approvals, burst fraud is dropped
        hist = hist[hist.fraud_type.fillna("") != "card_testing"].copy()
        inc = hist.decline_code.isin(["91", "96"])
        hist.loc[inc, "status"], hist.loc[inc, "decline_code"], hist.loc[inc, "decline_reason"] = "approved", None, None
        hist["hod"] = pd.to_datetime(hist.txn_ts).dt.hour
        self.hist = hist
        self.hourly_rate = hist.groupby("hod").size() / 14.0
        self.merchants = merch.set_index("merchant_id")
        self.seq = int(seq)
        start = pd.Timestamp(anchor).ceil("h").to_pydatetime()  # first full hour after the batch data
        self.state = LiveState(sim_now=start)

    def default_target(self, kind: str, typ: str) -> str:
        if kind != "merchant":
            return SCENARIOS[typ]["default"]
        top = self.merchants[self.merchants.client_tier == "top10"]
        pref = {"fraud_spike": "gaming_payouts", "merchant_incident": "marketplace", "settlement_discrepancy": "remittance"}[typ]
        cand = top[top.segment == pref]
        return (cand.index[0] if len(cand) else top.index[0])

    # ------------------------------------------------------------------ control
    def add_scenario(self, typ: str, target: str | None = None, hours: float = 3.0) -> Scenario:
        if typ not in SCENARIOS:
            raise ValueError(f"unknown scenario {typ}")
        target = target or self.default_target(SCENARIOS[typ]["kind"], typ)
        sc = Scenario("SC-" + uuid.uuid4().hex[:6], typ, target, self.state.sim_now, self.state.sim_now + timedelta(hours=hours))
        self.state.scenarios.append(sc)
        return sc

    def snapshot(self) -> dict:
        s = self.state
        return {"simulated": True, "sim_now": s.sim_now.isoformat(), "running": s.running, "step_minutes": s.step_minutes,
                "interval_s": s.interval_s, "ticks": s.ticks, "txns_ingested": s.txns_ingested, "last_tick": s.last_tick,
                "scenarios": [{"id": x.id, "type": x.type, "label": SCENARIOS[x.type]["label"], "target": x.target,
                               "start": x.start.isoformat(), "end": x.end.isoformat(), "active": x.active(s.sim_now),
                               "effect": SCENARIOS[x.type]["effect"]} for x in s.scenarios]}

    def start(self, step_minutes: int | None = None, interval_s: float | None = None) -> None:
        if step_minutes:
            self.state.step_minutes = step_minutes
        if interval_s:
            self.state.interval_s = interval_s
        self.state.running = True
        if self._task is None or self._task.done():
            self._task = asyncio.get_event_loop().create_task(self._loop())

    def pause(self) -> None:
        self.state.running = False

    async def _loop(self) -> None:
        while self.state.running:
            t0 = time.perf_counter()
            await self.tick()
            await asyncio.sleep(max(0.2, self.state.interval_s - (time.perf_counter() - t0)))

    async def publish(self, event: dict) -> None:
        for q in list(self.subscribers):
            if q.qsize() < 100:
                q.put_nowait(event)

    # ------------------------------------------------------------------ one step
    async def tick(self) -> dict:
        s = self.state
        lo = s.sim_now
        hi = lo + timedelta(minutes=s.step_minutes)
        t0 = time.perf_counter()
        txns = self._sample(lo, hi)
        txns, lat = self._apply(txns, lo)
        rolled = hi.date() > lo.date()
        summary = await asyncio.to_thread(self._write, txns, lat, lo, hi, rolled)
        s.sim_now, s.ticks, s.txns_ingested = hi, s.ticks + 1, s.txns_ingested + len(txns)
        from finagent.agents import orchestrator
        orchestrator._ANCHOR = hi - timedelta(seconds=1)
        summary.update({"window": [lo.isoformat(), hi.isoformat()], "txns": len(txns),
                        "approval_rate": round(float((txns.status == "approved").mean()), 4) if len(txns) else None,
                        "active_scenarios": [x.type + ":" + x.target for x in s.scenarios if x.active(lo)],
                        "write_ms": round(1000 * (time.perf_counter() - t0), 1)})
        if self.on_batch:
            summary["new_alerts"] = await self.on_batch(summary)
        s.last_tick = summary
        await self.publish({"kind": "batch_landed", **summary, "sim_now": hi.isoformat()})
        return summary

    def _sample(self, lo: datetime, hi: datetime) -> pd.DataFrame:
        parts = []
        t = lo
        while t < hi:  # hour by hour, so a multi-hour warm-up step keeps the intraday shape
            e = min(hi, (pd.Timestamp(t).floor("h") + pd.Timedelta(hours=1)).to_pydatetime())
            n = int(self.rng.poisson(self.hourly_rate.get(t.hour, 1.0) * (e - t).total_seconds() / 3600))
            pool = self.hist[self.hist.hod == t.hour]
            if n and not pool.empty:
                x = pool.sample(n, replace=True, random_state=int(self.rng.integers(0, 2**31)))[TXN_COLS].reset_index(drop=True)
                x["txn_ts"] = [t + timedelta(seconds=float(v)) for v in np.sort(self.rng.uniform(0, (e - t).total_seconds(), n))]
                parts.append(x)
            t = e
        return pd.concat(parts, ignore_index=True) if parts else self.hist.iloc[:0][TXN_COLS].copy()

    async def warm_up(self, until_hour: int = 9) -> dict:
        """Fill the simulated night (00:00 to until_hour) in one step so the demo opens in business hours."""
        step = self.state.step_minutes
        self.state.step_minutes = until_hour * 60 - (self.state.sim_now.hour * 60 + self.state.sim_now.minute)
        if self.state.step_minutes <= 0:
            self.state.step_minutes = step
            return {}
        try:
            return await self.tick()
        finally:
            self.state.step_minutes = step

    def _apply(self, t: pd.DataFrame, lo: datetime) -> tuple[pd.DataFrame, np.ndarray]:
        r = self.rng
        extra = []
        for sc in self.state.scenarios:
            if not sc.active(lo) or sc.type != "fraud_spike":
                continue
            k = int(r.poisson(30 * self.state.step_minutes / 60 * 6))  # ~180 attempts per simulated hour
            base = self.hist[self.hist.txn_type == "pull_from_card"].sample(k, replace=True, random_state=int(r.integers(0, 2**31)))
            b = base[TXN_COLS].reset_index(drop=True)
            b["merchant_id"], b["amount_minor"] = sc.target, r.integers(50, 250, k)
            b["is_fraud"], b["fraud_type"] = True, "card_testing"
            b["fraud_score"] = np.round(r.beta(14, 1.6, k), 4)
            b["model_flagged"] = b.fraud_score >= 0.7
            blk = b.model_flagged & (r.random(k) < 0.92)
            b["status"] = np.where(blk, "declined", "approved")
            b["decline_code"] = np.where(blk, "59", None)
            b["txn_ts"] = [lo + timedelta(seconds=float(x)) for x in np.sort(r.uniform(0, self.state.step_minutes * 60, k))]
            extra.append(b)
        if extra:
            t = pd.concat([t, *extra], ignore_index=True).sort_values("txn_ts", kind="stable").reset_index(drop=True)
        n = len(t)
        lat = np.round(r.gamma(2.0, 120.0, n)).astype(np.int64)
        card = (t.network != "bank_rail").to_numpy()
        ok = (t.status == "approved").to_numpy()
        for sc in self.state.scenarios:
            if not sc.active(lo):
                continue
            if sc.type == "processor_outage":
                m = card & ok & (t.processor_id == sc.target).to_numpy() & (r.random(n) < 0.85)
                code = "96"
                lat[m] = r.integers(8_000, 30_000, int(m.sum()))
            elif sc.type == "network_outage":
                on = (t.network == sc.target).to_numpy()
                lat[on] = lat[on] * 10
                m = ok & on & (r.random(n) < 0.60)
                code = "91"
            elif sc.type == "merchant_incident":
                m = ok & (t.merchant_id == sc.target).to_numpy() & (r.random(n) < 0.45)
                code = "14"
            else:
                continue
            t.loc[m, "status"], t.loc[m, "decline_code"] = "declined", code
            ok = ok & ~m
        from finagent.data.generate import DECLINE
        t["decline_reason"] = t.decline_code.map(DECLINE)
        self.seq += n
        t["txn_id"] = [f"L{i:09d}" for i in range(self.seq - n + 1, self.seq + 1)]
        return t, lat

    def _write(self, t: pd.DataFrame, lat: np.ndarray, lo: datetime, hi: datetime, rolled: bool) -> dict:
        now = pd.Timestamp(hi)
        a = t[t.status == "approved"]
        fees = fee_schedule(a, ["L" + x[1:] for x in a.txn_id]) if len(a) else None
        if fees is not None:
            fees = commercial.merchant_fees(fees, t, self.merchants.reset_index())
        card = t[t.network != "bank_rail"]
        clat = lat[(t.network != "bank_rail").to_numpy()]
        auth = pd.concat([
            pd.DataFrame({"txn_id": card.txn_id, "processor_id": card.processor_id, "event_type": "auth_request",
                          "event_ts": card.txn_ts, "response_code": None, "latency_ms": 0}),
            pd.DataFrame({"txn_id": card.txn_id, "processor_id": card.processor_id, "event_type": "auth_response",
                          "event_ts": pd.to_datetime(card.txn_ts) + pd.to_timedelta(clat, unit="ms"),
                          "response_code": np.where(card.status == "declined", card.decline_code, "00"), "latency_ms": clat}),
        ], ignore_index=True)
        auth.insert(0, "event_id", [f"LE{self.state.ticks:06d}{i:06d}" for i in range(len(auth))])

        def go(con):
            out = {}
            for name, df, cols in (("transactions", t, TXN_COLS), ("processing_fees", fees, FEE_COLS),
                                   ("authorization_events", auth, AUTH_COLS)):
                if df is None or df.empty:
                    continue
                self._append(con, name, df[cols], now)
                out[name] = len(df)
            if rolled:
                out.update(self._settle(con, lo.date(), now))
            for stmt in gold_sql():
                con.execute(stmt)
            return out
        return {"rows": self.store.write(go)}

    @staticmethod
    def _append(con, name: str, df: pd.DataFrame, ingest_ts) -> None:
        payload = df.to_json(orient="records", lines=True, date_format="iso", date_unit="s").splitlines()
        start = con.execute(f"SELECT COALESCE(MAX(ingest_id), 0) FROM bronze_{name}").fetchall()[0][0]
        bronze = pd.DataFrame({"ingest_id": range(start + 1, start + 1 + len(df)), "source_system": f"simulated_live.{name}",
                               "ingest_ts": ingest_ts, "payload": payload})
        con.register("_lb", bronze)
        con.execute(f"INSERT INTO bronze_{name} SELECT * FROM _lb")
        con.unregister("_lb")
        silver = df.copy()
        silver["ingested_at"] = ingest_ts
        con.register("_ls", silver)
        con.execute(f"INSERT INTO {name} SELECT * FROM _ls")
        con.unregister("_ls")

    def _settle(self, con, day, now) -> dict:
        """Previous simulated day's settlement batches (value date = day + 1), with any active discrepancy."""
        a = con.execute("""SELECT merchant_id, rail, SUM(amount_minor) AS expected_minor, COUNT(*) AS txn_count
                           FROM transactions WHERE status = 'approved' AND txn_type <> 'a2a_transfer' AND txn_id LIKE 'L%'
                             AND CAST(txn_ts AS DATE) = ? GROUP BY 1, 2""", [day]).df()
        if a.empty:
            return {}
        r = self.rng
        sd = pd.Timestamp(day) + pd.Timedelta(days=1)
        short = {x.target for x in self.state.scenarios if x.type == "settlement_discrepancy" and x.start.date() <= day}
        settled = np.where(a.merchant_id.isin(short), np.round(a.expected_minor * 0.97), a.expected_minor).astype(np.int64)
        delay = np.round(r.gamma(2.0, 2.0, len(a)), 1)
        k = con.execute("SELECT COUNT(*) FROM settlements WHERE settlement_id LIKE 'LST%'").fetchall()[0][0]
        st = pd.DataFrame({"settlement_id": [f"LST{k + i + 1:07d}" for i in range(len(a))], "merchant_id": a.merchant_id,
                           "settlement_date": sd, "rail": a.rail, "expected_minor": a.expected_minor.astype(np.int64),
                           "txn_count": a.txn_count, "settled_minor": settled, "delay_hours": delay,
                           "status": np.where(settled != a.expected_minor, "short_paid", "settled"),
                           "funded_ts": sd + pd.to_timedelta(delay, unit="h"), "currency": "USD"})
        rec = pd.DataFrame({"recon_id": ["LRC" + x[3:] for x in st.settlement_id], "settlement_id": st.settlement_id,
                            "merchant_id": st.merchant_id, "settlement_date": sd, "rail": st.rail,
                            "expected_minor": st.expected_minor, "settled_minor": st.settled_minor,
                            "break_minor": st.expected_minor - st.settled_minor, "delay_hours": st.delay_hours})
        rec["recon_status"] = np.where(rec.break_minor != 0, "break", np.where(rec.delay_hours > 24, "late", "matched"))
        rec["reconciled_ts"] = now
        self._append(con, "settlements", st[SET_COLS], now)
        self._append(con, "reconciliation_records", rec[REC_COLS], now)
        return {"settlements": len(st)}


def json_event(e: dict) -> str:
    return f"data: {json.dumps(e, default=str)}\n\n"
