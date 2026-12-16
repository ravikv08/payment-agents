"""Pattern 4: persistent monitoring agent (PRD section 04, Figure 4).

    trigger (schedule tick | batch_landed event) ─► load state ─► paused? ─► window_kpis (typed, read-only)
        ─► evaluate rules ─► upsert alerts (dedup key) ─► optional escalation to the investigator ─► checkpoint cursor

Durability rules
- State (cursor, paused flag, counters) lives in the checkpoint store (`monitor_state`), never in process memory. A new
  process picks up exactly where the last one stopped.
- Alerts live in `monitor_alerts` with a unique dedup key `rule|entity|day`. Re-processing a window (crash after the alert
  write but before the cursor write) cannot double-count: each alert remembers the last window it counted.
- The cursor is written only after the window's alerts are durable, so at worst a window is evaluated twice, never skipped.

Rules are deterministic thresholds over governed KPIs. The monitor raises alerts; it never blocks a merchant, moves money
or pages anyone outside the app. Escalation to the investigator is opt-in and read-only.
"""
from __future__ import annotations

import asyncio
import json
import math
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from finagent.agents.orchestrator import _anchor
from finagent.data.store import get_store
from finagent.runtime.checkpoints import get_checkpoints
from finagent.security.audit import get_audit
from finagent.security.gateway import AGENT_POLICY, RunScope, ToolGateway
from finagent.security.identity import issue_token

ALERT_DDL = """CREATE TABLE IF NOT EXISTS monitor_alerts (dedup_key TEXT PRIMARY KEY, monitor_id TEXT, rule TEXT, entity TEXT,
    day TEXT, severity TEXT, first_window TEXT, last_window TEXT, occurrences INTEGER, details_json TEXT,
    investigation_run_id TEXT, status TEXT, created_at DOUBLE PRECISION, updated_at DOUBLE PRECISION)"""


@dataclass(frozen=True)
class Rule:
    id: str
    group: str          # all | by_processor | by_issuer | by_wallet
    metric: str
    direction: str      # drop | spike
    min_n: int
    abs_threshold: float  # drop: pp below baseline; spike: minimum current rate
    ratio: float = 0.0    # spike: current >= ratio * baseline (+ floor)
    severity: str = "high"
    description: str = ""
    min_z: float = 3.0    # binomial z-score vs the baseline rate: suppresses low-volume-hour noise


RULES: list[Rule] = [
    Rule("approval_drop", "all", "approval_rate", "drop", 30, 0.05, description="Overall approval rate >= 5pp below the same hour on the prior 7 days"),
    Rule("processor_decline_96_spike", "by_processor", "decline_96_rate", "spike", 20, 0.05, 5.0,
         description="Decline 96 (system malfunction) >= 5% and >= 5x baseline at one processor"),
    Rule("issuer_decline_91_spike", "by_issuer", "decline_91_rate", "spike", 15, 0.10, 5.0,
         description="Decline 91 (issuer unavailable) >= 10% and >= 5x baseline at one issuer"),
    Rule("wallet_decline_91_spike", "by_wallet", "decline_91_rate", "spike", 15, 0.10, 5.0, severity="medium",
         description="Decline 91 >= 10% and >= 5x baseline on one wallet"),
    Rule("flagged_rate_spike", "all", "flagged_rate", "spike", 30, 0.03, 3.0, severity="medium",
         description="Fraud-model flagged rate >= 3% and >= 3x baseline"),
]
RULE_INDEX = {r.id: r for r in RULES}


def evaluate(rule: Rule, k: dict) -> list[dict]:
    """Pure function: window KPIs -> breaches. Unit-tested without a database."""
    if rule.group == "all":
        pairs = {"all": (k["current"], k["baseline"])}
    else:
        cur, base = k[rule.group]["current"], k[rule.group]["baseline"]
        pairs = {e: (c, base.get(e)) for e, c in cur.items() if e != "none"}
    out = []
    for entity, (c, b) in pairs.items():
        if not c or c["n"] < rule.min_n or c.get(rule.metric) is None or not b or b.get(rule.metric) is None:
            continue
        cv, bv = c[rule.metric], b[rule.metric]
        p = min(max(bv, 0.005), 0.995)  # floor so a zero baseline does not make any single event "infinitely" significant
        z = abs(cv - bv) / math.sqrt(p * (1 - p) / c["n"])
        hit = (bv - cv >= rule.abs_threshold) if rule.direction == "drop" else (cv >= rule.abs_threshold and cv >= rule.ratio * bv + 0.002)
        if hit and z >= rule.min_z:
            out.append({"rule": rule.id, "entity": entity, "current": cv, "baseline": bv, "n": c["n"], "z": round(z, 1),
                        "severity": rule.severity})
    return out


class CrashForTest(RuntimeError):
    """Raised by the fault-injection hook to simulate a process dying between the alert write and the cursor write."""


class Monitor:
    def __init__(self, monitor_id: str = "default", *, step_hours: int = 1, user: str = "monitor-service"):
        self.id, self.step, self.user = monitor_id, timedelta(hours=step_hours), user
        self.cp = get_checkpoints()
        self.cp._exec(ALERT_DDL if self.cp.ph == "%s" else ALERT_DDL.replace("DOUBLE PRECISION", "REAL"))
        self.store = get_store()
        self.gw = ToolGateway(self.store)
        self.audit = get_audit()
        self.crash_after_alerts = False  # fault injection for restart tests

    # ------------------------------------------------------------------ state
    def state(self) -> dict:
        return self.cp.load_monitor(self.id) or {}

    def _save(self, st: dict) -> None:
        self.cp.save_monitor(self.id, st)

    async def init(self, start: datetime | None = None, lookback_days: int = 7) -> dict:
        st = self.state()
        if not st:
            anchor = await _anchor(self.store)
            start = start or (anchor - timedelta(days=lookback_days)).replace(minute=0, second=0, microsecond=0)
            st = {"cursor": start.isoformat(), "paused": False, "ticks": 0, "alerts_raised": 0, "created_at": time.time()}
            self._save(st)
            self.audit.write("monitor_created", monitor_id=self.id, cursor=st["cursor"])
        return st

    def pause(self) -> dict:
        st = self.state()
        st["paused"] = True
        self._save(st)
        self.audit.write("monitor_paused", monitor_id=self.id)
        return st

    def resume(self) -> dict:
        st = self.state()
        st["paused"] = False
        self._save(st)
        self.audit.write("monitor_resumed", monitor_id=self.id)
        return st

    # ------------------------------------------------------------------ one tick
    async def tick(self, *, escalate: bool = False) -> dict:
        st = await self.init()
        if st.get("paused"):
            return {"status": "paused", "cursor": st["cursor"]}
        anchor = await _anchor(self.store)
        s = datetime.fromisoformat(st["cursor"])
        e = s + self.step
        if e > anchor + timedelta(seconds=1):
            return {"status": "caught_up", "cursor": st["cursor"]}
        run_id = f"mon-{self.id}-{s:%Y%m%d%H}"
        token = issue_token("monitor", run_id, AGENT_POLICY["monitor"]["tools"]).raw
        k = await self.gw.invoke(token, "window_kpis", {"start": s.isoformat(sep=" "), "end": e.isoformat(sep=" ")},
                                 RunScope(run_id, self.user, {}, anchor))
        breaches = [b for r in RULES for b in evaluate(r, k)]
        new = []
        for b in breaches:
            created = self._upsert(b, s, e, k["_evidence"]["query_ids"])
            if created:
                new.append(b)
                if escalate and b["severity"] == "high":
                    b["investigation_run_id"] = await self._escalate(b, s)
        if self.crash_after_alerts:
            raise CrashForTest("simulated crash before cursor checkpoint")
        st = self.state()  # re-read: a pause issued during the tick must not be overwritten
        st["cursor"] = e.isoformat()
        st["ticks"] = st.get("ticks", 0) + 1
        st["alerts_raised"] = st.get("alerts_raised", 0) + len(new)
        st["last_tick_at"] = time.time()
        self._save(st)
        return {"status": "ok", "window": [s.isoformat(), e.isoformat()], "breaches": breaches, "new_alerts": new,
                "cursor": st["cursor"]}

    def _upsert(self, b: dict, s: datetime, e: datetime, qids: list[str]) -> bool:
        key = f"{self.id}:{b['rule']}|{b['entity']}|{s:%Y-%m-%d}"
        q = self.cp._q
        rows = self.cp._exec(q("SELECT last_window, occurrences, details_json FROM monitor_alerts WHERE dedup_key = ?"), (key,), True)
        w = s.isoformat()
        detail = {"current": b["current"], "baseline": b["baseline"], "n": b["n"], "query_ids": qids}
        if not rows:
            self.cp._exec(q("INSERT INTO monitor_alerts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"),
                          (key, self.id, b["rule"], b["entity"], f"{s:%Y-%m-%d}", b["severity"], w, w, 1,
                           json.dumps({"peak": detail, "windows": [w]}), None, "open", time.time(), time.time()))
            self.audit.write("monitor_alert", monitor_id=self.id, dedup_key=key, query_ids=qids)
            return True
        last, occ, dj = rows[0]
        if w <= last:  # this window was already counted (replay after a crash): idempotent
            return False
        d = json.loads(dj)
        d["windows"] = (d.get("windows", []) + [w])[-48:]
        if abs(b["current"] - b["baseline"]) > abs(d["peak"]["current"] - d["peak"]["baseline"]):
            d["peak"] = detail
        self.cp._exec(q("UPDATE monitor_alerts SET last_window = ?, occurrences = ?, details_json = ?, updated_at = ? "
                        "WHERE dedup_key = ?"), (w, occ + 1, json.dumps(d), time.time(), key))
        return False

    async def _escalate(self, b: dict, s: datetime) -> str:
        from finagent.agents.investigator import investigate

        key = f"{self.id}:{b['rule']}|{b['entity']}|{s:%Y-%m-%d}"
        prior = self.cp._exec(self.cp._q("SELECT investigation_run_id FROM monitor_alerts WHERE monitor_id = ? AND day = ? "
                                         "AND investigation_run_id IS NOT NULL"), (self.id, f"{s:%Y-%m-%d}"), True)
        rid = prior[0][0] if prior else None  # one investigation per monitor-day: related alerts share it
        if rid is None:
            rid = (await investigate(f"monitor escalation: {b['rule']} on {b['entity']}", day=f"{s:%Y-%m-%d}", user=self.user))["run_id"]
        self.cp._exec(self.cp._q("UPDATE monitor_alerts SET investigation_run_id = ? WHERE dedup_key = ?"), (rid, key))
        return rid

    # ------------------------------------------------------------------ triggers
    async def run_until(self, up_to: datetime | None = None, *, max_ticks: int = 10_000, escalate: bool = False) -> dict:
        """Event trigger (`batch_landed`, or a catch-up after downtime): process every window up to `up_to`."""
        await self.init()
        up_to = up_to or await _anchor(self.store)
        n = 0
        while n < max_ticks:
            st = self.state()
            if st.get("paused") or datetime.fromisoformat(st["cursor"]) + self.step > up_to:
                break
            r = await self.tick(escalate=escalate)
            if r["status"] != "ok":
                break
            n += 1
        return {**self.state(), "ticks_this_call": n}

    async def run_forever(self, interval_s: float, stop: asyncio.Event, escalate: bool = False) -> None:
        """Scheduled trigger: one tick per interval until `stop` is set. Restart-safe because state is external."""
        while not stop.is_set():
            await self.tick(escalate=escalate)
            try:
                await asyncio.wait_for(stop.wait(), timeout=interval_s)
            except asyncio.TimeoutError:
                pass

    # ------------------------------------------------------------------ read side
    def alerts(self, status: str | None = None) -> list[dict]:
        sql = "SELECT dedup_key, rule, entity, day, severity, first_window, last_window, occurrences, details_json, " \
              "investigation_run_id, status FROM monitor_alerts WHERE monitor_id = ?"
        args: tuple = (self.id,)
        if status:
            sql += " AND status = ?"
            args += (status,)
        rows = self.cp._exec(self.cp._q(sql + " ORDER BY first_window"), args, True)
        return [{"dedup_key": r[0], "rule": r[1], "entity": r[2], "day": r[3], "severity": r[4], "first_window": r[5],
                 "last_window": r[6], "occurrences": r[7], "details": json.loads(r[8]), "investigation_run_id": r[9],
                 "status": r[10], "description": RULE_INDEX[r[1]].description} for r in rows]

    def acknowledge(self, dedup_key: str, user: str) -> None:
        """Human action: mark an alert acknowledged. Recorded in the audit log; no downstream side effects."""
        self.cp._exec(self.cp._q("UPDATE monitor_alerts SET status = 'acknowledged', updated_at = ? WHERE dedup_key = ?"),
                      (time.time(), dedup_key))
        self.audit.write("monitor_alert_ack", monitor_id=self.id, dedup_key=dedup_key, user=user)

    def reset(self) -> None:
        self.cp._exec(self.cp._q("DELETE FROM monitor_alerts WHERE monitor_id = ?"), (self.id,))
        self.cp._exec(self.cp._q("DELETE FROM monitor_state WHERE monitor_id = ?"), (self.id,))
