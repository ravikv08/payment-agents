"""Phase 3: recursive investigator, persistent monitor, memory."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from finagent.agents import investigator as inv_mod
from finagent.agents.investigator import Budget, investigate, walk, Hypothesis
from finagent.agents.monitor import RULE_INDEX, CrashForTest, Monitor, evaluate
from finagent.memory.store import PLAYBOOKS, Memory, lookup
from finagent.runtime.checkpoints import get_checkpoints
from finagent.security.gateway import AGENT_POLICY


def run(c):
    return asyncio.run(c)


# ------------------------------------------------------------------------------------------------ investigator
def test_investigator_finds_processor_outage_and_corroborates():
    out = run(investigate("why did approvals drop?"))
    assert out["confirmed"] and out["day"] == "2026-12-14"
    assert out["path"][0] == {**out["path"][0], "dimension": "processor_id", "value": "PRC02"}
    assert [i["incident_id"] for i in out["corroborating_incidents"]] == ["INC-2041"]
    assert "Corroborated" in out["answer"] and "code 96" in out["answer"]
    assert all(e.get("query_ids") for e in out["evidence"])


def test_investigator_drills_two_levels_and_does_not_overclaim():
    out = run(investigate(day="2026-12-12"))
    assert [(p["dimension"], p["value"]) for p in out["path"]] == [("wallet", "apple_pay"), ("issuer_id", "ISS06")]
    assert not out["corroborating_incidents"]
    assert "Not corroborated" in out["answer"] and "code 91" in out["answer"]


def test_investigator_stops_when_no_anomaly():
    out = run(investigate(day="2026-12-10"))
    assert not out["confirmed"] and out["tool_calls"] == 1 and out["path"] == []
    assert "no material anomaly" in out["stop_reason"]


def test_depth_cap_is_enforced(monkeypatch):
    # Force every split to look 'supported' so only the depth cap can stop the recursion.
    def always(self, h, out):
        h.value, h.share_of_change, h.lift, h.verdict = str(out["values"][0]["value"]), 0.9, 2.0, "supported"
        h.query_ids = out["_evidence"]["query_ids"]
        return h
    monkeypatch.setattr(inv_mod.Investigation, "judge", always)
    out = run(investigate(day="2026-12-14", budget=Budget(max_depth=3, max_tool_calls=40)))
    tree = Hypothesis(**{k: v for k, v in out["tree"].items() if k != "children"})
    depths = [p["depth"] for p in out["path"]]
    assert depths == [1, 2, 3] and "max depth 3" in out["stop_reason"]
    assert tree.depth == 0


def test_tool_call_budget_is_enforced():
    out = run(investigate(day="2026-12-12", budget=Budget(max_tool_calls=4)))
    assert out["tool_calls"] == 4 and "tool-call budget" in out["stop_reason"]
    assert any(h["verdict"] == "skipped_budget" for h in _flat(out["tree"]))


def test_time_budget_is_enforced():
    out = run(investigate(day="2026-12-12", budget=Budget(max_seconds=0.0)))
    assert "time budget" in out["stop_reason"]


def test_repeated_query_is_detected_not_respent():
    async def go():
        from finagent.events import Emitter
        i = inv_mod.Investigation("t-repeat", Emitter("t-repeat"), Budget())
        from finagent.data.store import get_store
        from finagent.security.gateway import RunScope, ToolGateway
        from finagent.security.identity import issue_token
        from finagent.agents.orchestrator import _anchor
        i.gw, i.scope = ToolGateway(get_store()), RunScope("t-repeat", "u", {}, await _anchor(get_store()))
        i.token = issue_token("investigator", "t-repeat", AGENT_POLICY["investigator"]["tools"]).raw
        args = {"metric": "approval_rate", "days": 7, "filters": []}
        a = await i.call("metric_daily", args)
        b = await i.call("metric_daily", dict(args))
        return a, b, i
    a, b, i = run(go())
    assert a is not None and b is None and i.calls == 1 and i.repeats == 1


def test_investigator_records_findings_in_episodic_memory():
    out = run(investigate(day="2026-12-14"))
    mem = Memory(get_checkpoints())
    f = mem.findings_for_run(out["run_id"])
    assert f and f[0]["entity"] == "processor_id=PRC02" and f[0]["verdict"] == "corroborated"
    assert f[0]["evidence"]["query_ids"]
    # A later run sees it only as a labelled, unverified hint.
    later = run(investigate(day="2026-12-14"))
    assert "Memory: 1 earlier finding" in later["answer"]
    assert all(x["status"] == "prior_unverified" for x in mem.recall("processor_id=PRC02"))


def test_investigator_is_least_privilege():
    assert set(AGENT_POLICY["investigator"]["tools"]) == {"metric_daily", "segment_breakdown", "incident_log"}
    assert AGENT_POLICY["monitor"]["tools"] == ["window_kpis", "business_signals"]


# ------------------------------------------------------------------------------------------------ memory
def test_memory_kinds_are_distinct():
    assert PLAYBOOKS["approval_rate"]["hypotheses"][0] == "processor_id"          # procedural
    hits = lookup("what does approval_rate mean")                                   # semantic
    assert hits[0].key == "metric:approval_rate" and all(d.not_a_data_source for d in hits)
    Memory(get_checkpoints())
    tables = {r[0] for r in get_checkpoints()._exec("SELECT name FROM sqlite_master WHERE type='table'", (), True)}
    assert {"episodes", "findings", "checkpoints", "monitor_state"} <= tables      # episodic vs checkpoints vs monitor


# ------------------------------------------------------------------------------------------------ monitor
def _kpis(cur, base, group="by_processor"):
    empty = {"current": {}, "baseline": {}}
    k = {"current": {"n": 100, "approval_rate": 0.95, "decline_91_rate": 0.0, "decline_96_rate": 0.0, "flagged_rate": 0.0},
         "baseline": {"n": 100, "approval_rate": 0.95, "decline_91_rate": 0.0, "decline_96_rate": 0.0, "flagged_rate": 0.0},
         "by_processor": empty, "by_issuer": empty, "by_wallet": empty}
    k[group] = {"current": cur, "baseline": base}
    return k


def test_rule_requires_threshold_ratio_and_significance():
    r = RULE_INDEX["processor_decline_96_spike"]
    hot = _kpis({"PRC02": {"n": 40, "decline_96_rate": 0.5}}, {"PRC02": {"n": 40, "decline_96_rate": 0.0}})
    assert [b["entity"] for b in evaluate(r, hot)] == ["PRC02"]
    tiny = _kpis({"PRC02": {"n": 5, "decline_96_rate": 0.5}}, {"PRC02": {"n": 40, "decline_96_rate": 0.0}})
    assert evaluate(r, tiny) == []                                   # below min volume
    mild = _kpis({"PRC02": {"n": 40, "decline_96_rate": 0.06}}, {"PRC02": {"n": 40, "decline_96_rate": 0.03}})
    assert evaluate(r, mild) == []                                   # not 5x baseline


def _fresh(mid):
    m = Monitor(mid)
    m.reset()
    return m


def test_monitor_detects_planted_outages_with_dedup():
    m = _fresh("t-detect")
    run(m.init(lookback_days=7))
    run(m.run_until())
    keys = {a["dedup_key"].split(":", 1)[1]: a for a in m.alerts()}
    a10 = keys["processor_decline_96_spike|PRC02|2026-12-14"]
    a1 = keys["issuer_decline_91_spike|ISS06|2026-12-12"]
    assert a10["occurrences"] == 6 and a10["first_window"].startswith("2026-12-14T10")   # one alert, six windows
    assert a1["occurrences"] == 4 and a1["first_window"].startswith("2026-12-12T13")
    assert a10["details"]["peak"]["query_ids"]


def test_monitor_pause_and_resume():
    m = _fresh("t-pause")
    run(m.init(lookback_days=2))
    m.pause()
    assert run(m.tick())["status"] == "paused"
    assert run(m.run_until())["ticks_this_call"] == 0
    m.resume()
    assert run(m.tick())["status"] == "ok"


def test_monitor_restart_recovery_is_exactly_once():
    m = _fresh("t-restart")
    start = datetime(2026, 12, 14, 9)
    run(m.init(start=start))
    run(m.tick())                       # 09:00 window: nothing
    m.crash_after_alerts = True
    with pytest.raises(CrashForTest):   # 10:00 window: alert written, process dies before the cursor moves
        run(m.tick())
    assert m.state()["cursor"] == "2026-12-14T10:00:00"
    m2 = Monitor("t-restart")           # 'new process': all state comes from the store
    run(m2.run_until(start + timedelta(hours=7)))
    a = {x["dedup_key"].split(":", 1)[1]: x for x in m2.alerts()}["processor_decline_96_spike|PRC02|2026-12-14"]
    assert a["occurrences"] == 6        # the replayed 10:00 window was not double-counted
    assert m2.state()["cursor"] == "2026-12-14T16:00:00"


def test_monitor_escalation_shares_one_investigation_per_day():
    m = _fresh("t-esc")
    run(m.init(start=datetime(2026, 12, 14, 9)))
    run(m.run_until(datetime(2026, 12, 14, 12), escalate=True))
    rids = {a["investigation_run_id"] for a in m.alerts() if a["severity"] == "high"}
    assert len(rids) == 1 and None not in rids
    f = Memory(get_checkpoints()).findings_for_run(rids.pop())
    assert f[0]["entity"] == "processor_id=PRC02"


def test_monitor_api_endpoints():
    from app.main import app
    c = TestClient(app)
    mid = "t-api"
    Monitor(mid).reset()
    assert c.get(f"/api/monitor/{mid}").status_code == 200
    r = c.post(f"/api/monitor/{mid}/advance", json={"max_ticks": 5}).json()
    assert r["result"]["ticks_this_call"] == 5
    assert c.post(f"/api/monitor/{mid}/pause").json()["paused"] is True
    assert c.post(f"/api/monitor/{mid}/advance", json={"max_ticks": 5}).json()["result"]["ticks_this_call"] == 0
    assert c.post(f"/api/monitor/{mid}/resume").json()["paused"] is False
    assert c.post(f"/api/monitor/{mid}/advance", json={"up_to": "not-a-time"}).status_code == 422


def test_investigator_over_http():
    from app.main import app
    c = TestClient(app)
    with c.stream("POST", "/api/ask", json={"question": "investigate approvals on 2026-12-12", "pattern": "investigator"}) as r:
        body = "".join(r.iter_text())
    assert '"kind": "final"' in body and "ISS06" in body


def _flat(tree: dict):
    yield tree
    for c in tree.get("children", []):
        yield from _flat(c)
