"""Production controls on the API: access to runs, privacy, safe errors, limits, headers, readiness and the audit copy.
Each test covers a gap that was reproduced before it was fixed (docs/QUALITY_GATES.md)."""
from __future__ import annotations

import asyncio
import json
import time

import pytest
from fastapi.testclient import TestClient

from app import main
from app.platform import CAPACITY, Throttle
from finagent.config import SETTINGS
from finagent.data.store import UCAuditSink
from finagent.runtime.checkpoints import get_checkpoints
from finagent.security import audit as audit_mod

Q = "Show transaction volume for the last 7 days"
CARD = "4111 1111 1111 1111"


@pytest.fixture
def log(tmp_path, monkeypatch):
    a = audit_mod.AuditLog(tmp_path / "audit.jsonl")
    monkeypatch.setattr(audit_mod, "_audit", a)
    return a


@pytest.fixture
def people(settings, log):
    settings(auth="proxy", operators="Ops@example.com")
    return {n: TestClient(main.app, headers={"x-forwarded-email": f"{n}@example.com"}) for n in ("alice", "mallory", "ops")}


def ask(client, question=Q, **body):
    r = client.post("/api/ask", json={"question": question, **body})
    assert r.status_code == 200, r.text
    return [json.loads(x[6:]) for x in r.text.splitlines() if x.startswith("data: ")]


# ------------------------------------------------------------------ access
def test_a_run_is_visible_to_its_owner_and_operators_only(people):
    rid = ask(people["alice"], pattern="orchestrator")[-1]["run_id"]
    for path in ("events", "tasks"):
        assert people["alice"].get(f"/api/runs/{rid}/{path}").status_code == 200
        assert people["ops"].get(f"/api/runs/{rid}/{path}").status_code == 200
        assert people["mallory"].get(f"/api/runs/{rid}/{path}").status_code == 404
    for action in ("cancel", "resume"):
        assert people["mallory"].post(f"/api/runs/{rid}/{action}").status_code == 404
    seen = {n: [r["run_id"] for r in c.get("/api/runs").json()] for n, c in people.items()}
    assert seen == {"alice": [rid], "mallory": [], "ops": [rid]}


def test_an_alert_investigation_can_be_read_by_the_team_but_not_changed(people):
    cp = get_checkpoints()
    cp.start_run("a" * 12, "orchestrator", Q)
    cp.set_owner("a" * 12, "alice@example.com", shared=True)
    assert people["mallory"].get(f"/api/runs/{'a' * 12}/events").status_code == 200
    assert people["mallory"].post(f"/api/runs/{'a' * 12}/resume").status_code == 404


def test_a_run_without_an_owner_is_for_operators(people):
    get_checkpoints().start_run("b" * 12, "orchestrator", Q)
    assert people["mallory"].get(f"/api/runs/{'b' * 12}/events").status_code == 404
    assert people["ops"].get(f"/api/runs/{'b' * 12}/events").status_code == 200


def test_audit_shows_other_peoples_records_to_operators_only(people):
    ask(people["alice"])
    for path, key in (("/api/audit", "records"), ("/api/v1/governance", "recent_audit")):
        assert people["mallory"].get(path).json()[key] == []
        assert {r["user"] for r in people["alice"].get(path).json()[key]} == {"alice@example.com"}
        assert people["ops"].get(path).json()[key]


@pytest.mark.parametrize("path", ["/api/v1/monitor/pause", "/api/v1/monitor/resume", "/api/v1/live/start", "/api/v1/live/pause",
                                  "/api/v1/live/tick", "/api/v1/live/scenario", "/api/monitor/ops/pause", "/api/monitor/ops/advance"])
def test_shared_controls_are_for_operators(people, path):
    assert people["mallory"].post(path, json={}).status_code == 403


def test_every_api_route_but_the_probes_needs_a_signed_in_user(settings):
    settings(auth="proxy")
    c, open_routes = TestClient(main.app), set()
    for path, methods in main.app.openapi()["paths"].items():
        for method in methods:
            url = path.replace("{run_id}", "a" * 12).replace("{monitor_id}", "ops")
            if path.startswith("/api") and c.request(method, url, json={"question": "x", "status": "resolved"}).status_code != 401:
                open_routes.add(path)
    assert open_routes == {"/api/health", "/api/ready", "/api/examples"}


def test_identity_headers_are_ignored_without_a_proxy(log):
    ask(TestClient(main.app, headers={"x-forwarded-email": "ceo@example.com"}))
    assert {r["user"] for r in log.tail(100) if "user" in r} == {"local-user"}


def test_a_databricks_app_refuses_to_start_without_proxy_identity(settings, monkeypatch):
    monkeypatch.setenv("DATABRICKS_APP_NAME", "finagent")
    with pytest.raises(RuntimeError, match="FINAGENT_AUTH"):
        SETTINGS.check_production_safety()
    settings(auth="proxy")
    SETTINGS.check_production_safety()


# ------------------------------------------------------------------ public demo
@pytest.fixture
def visitors(settings, log, monkeypatch):
    settings(auth="demo", llm_provider="standin")
    monkeypatch.setattr("app.platform.THROTTLE", Throttle())
    return TestClient(main.app), TestClient(main.app)


def test_demo_visitors_see_only_their_own_runs_and_cannot_claim_an_identity(visitors, settings):
    settings(operators="ops@example.com")
    a, b = visitors
    rid = ask(a)[-1]["run_id"]
    cookie = a.cookies["finagent_visitor"]
    assert [r["run_id"] for r in a.get("/api/runs").json()] == [rid] and b.get("/api/runs").json() == []
    assert b.get(f"/api/runs/{rid}/events", headers={"x-forwarded-email": "ops@example.com"}).status_code == 404
    records = a.get("/api/audit").json()["records"]
    assert {r["user"] for r in records} == {a.get("/api/audit").json()["records"][0]["user"]} and cookie not in json.dumps(records)
    assert b.get("/api/audit").json()["records"] == []


def test_demo_cookie_is_private_to_the_server(visitors):
    r = visitors[0].get("/api/health", headers={"x-forwarded-proto": "https"})
    assert all(x in r.headers["set-cookie"] for x in ("HttpOnly", "SameSite=Lax", "Secure"))
    assert "set-cookie" not in visitors[0].get("/api/health", headers={"cookie": f"finagent_visitor={'a' * 32}"}).headers


@pytest.mark.parametrize("path", ["/api/v1/monitor/pause", "/api/v1/live/start", "/api/monitor/ops/advance", "/api/v1/alerts/x/status"])
def test_demo_visitors_cannot_change_what_others_see(visitors, path):
    assert visitors[0].post(path, json={"status": "resolved", "note": "hello"}).status_code == 403


def test_a_demo_question_asked_from_an_alert_stays_private(visitors):
    a, b = visitors
    rid = ask(a, alert_id="any-alert")[-1]["run_id"]
    assert b.get(f"/api/runs/{rid}/events").status_code == 404


def test_demo_limits_questions_per_address_even_without_the_cookie(visitors, settings):
    settings(demo_runs_per_minute=2)
    codes = [TestClient(main.app, headers={"x-forwarded-for": "203.0.113.7"}).post("/api/ask", json={"question": Q}).status_code for _ in range(3)]
    assert codes.count(200) == 2 and codes[-1] == 429
    assert TestClient(main.app, headers={"x-forwarded-for": "203.0.113.8"}).post("/api/ask", json={"question": Q}).status_code == 200


@pytest.mark.parametrize("bad", [{"data_backend": "databricks", "token_secret": "x"}, {"llm_provider": "anthropic"}])
def test_a_public_demo_refuses_to_start_with_anything_that_costs_money(settings, bad):
    settings(auth="demo", llm_provider="standin")
    SETTINGS.check_production_safety()
    settings(**bad)
    with pytest.raises(RuntimeError, match="public demo"):
        SETTINGS.check_production_safety()


def test_a_public_host_refuses_to_start_outside_demo_mode(settings, monkeypatch):
    monkeypatch.setenv("VERCEL", "1")
    with pytest.raises(RuntimeError, match="must be demo"):
        SETTINGS.check_production_safety()


# ------------------------------------------------------------------ privacy
@pytest.mark.parametrize("pattern", ["single", "orchestrator", "investigator"])
def test_card_numbers_and_emails_in_a_question_are_never_stored(log, tmp_path, pattern):
    ask(TestClient(main.app), f"Why did approvals drop for card {CARD}, reported by jane@example.com?", pattern=pattern)
    store = b"".join(p.read_bytes() for p in tmp_path.rglob("*") if p.is_file())
    assert b"[PAN ****1111]" in store
    assert CARD.encode() not in store and b"jane@example.com" not in store


# ------------------------------------------------------------------ errors
def test_internal_errors_reach_the_log_not_the_user(monkeypatch, caplog):
    async def boom(*a, **k):
        raise RuntimeError("SELECT * FROM secret_table on host dbc-123")
    monkeypatch.setattr(main, "run_single", boom)
    ev = ask(TestClient(main.app))[-1]
    assert ev["kind"] == "error" and "RuntimeError" in ev["message"] and ev["run_id"] in ev["message"]
    assert "secret_table" not in json.dumps(ev) and "secret_table" in caplog.text


def test_a_failing_specialist_does_not_show_its_internal_error(monkeypatch):
    from finagent.data.store import LocalDuckDBStore

    async def boom(*a, **k):
        raise RuntimeError("secret_table is locked")
    c = TestClient(main.app)
    monkeypatch.setattr(LocalDuckDBStore, "query", boom)
    evs = ask(c, "Give me a full health report for the last 7 days", pattern="orchestrator")
    rid = evs[0]["run_id"]
    assert "secret_table" not in json.dumps(evs) + c.get(f"/api/runs/{rid}/tasks").text + c.get(f"/api/runs/{rid}/events").text


# ------------------------------------------------------------------ limits
def test_runs_over_the_limit_are_refused_and_places_are_returned(people, settings):
    settings(max_runs_per_user=2, max_runs=3)
    for who in ("alice@example.com", "alice@example.com"):
        CAPACITY.take(who)
    r = people["alice"].post("/api/ask", json={"question": Q})
    assert r.status_code == 429 and r.headers["retry-after"] and "Try again" in r.json()["detail"]
    ask(people["mallory"])  # another user still has room
    CAPACITY.take("mallory@example.com")
    assert people["ops"].post("/api/ask", json={"question": Q}).status_code == 429  # the server is full
    for who in ("alice@example.com", "alice@example.com", "mallory@example.com"):
        CAPACITY.give(who)
    ask(people["alice"])
    assert not CAPACITY.by_user


def test_a_run_that_takes_too_long_is_stopped(monkeypatch, settings):
    async def slow(*a, **k):
        await asyncio.sleep(30)
    monkeypatch.setattr(main, "run_single", slow)
    settings(run_timeout_s=0.1)
    t0 = time.monotonic()
    assert "stopped after" in ask(TestClient(main.app))[-1]["message"] and time.monotonic() - t0 < 5
    assert not CAPACITY.by_user


def test_a_run_cancelled_before_it_starts_gives_its_place_back():
    from finagent.events import Emitter

    async def go():
        main._stream(Emitter("c" * 12), "u", "single", lambda: asyncio.sleep(1))
        main.LIVE["c" * 12].cancel()
        await asyncio.sleep(0.05)
    asyncio.run(go())
    assert not CAPACITY.by_user and "c" * 12 not in main.LIVE


def test_local_queries_run_side_by_side():
    from finagent.data.store import LocalDuckDBStore, get_store
    if not isinstance(get_store(), LocalDuckDBStore) or get_store().writable:
        pytest.skip("local read-only store only")

    async def go():
        sql = "SELECT COUNT(*) AS n FROM transactions WHERE amount_minor > :x"
        rows = await asyncio.gather(*(get_store().query(sql, {"x": 1000 * i}, 10) for i in range(40)))
        alone = [await get_store().query(sql, {"x": 1000 * i}, 10) for i in range(40)]
        return rows, alone
    rows, alone = asyncio.run(go())
    assert rows == alone and len({r[0]["n"] for r in rows}) > 1


# ------------------------------------------------------------------ headers, readiness, metrics
def test_responses_carry_security_headers_and_a_request_id():
    c = TestClient(main.app)
    h = c.get("/api/health", headers={"x-request-id": "trace-12345"}).headers
    assert h["x-request-id"] == "trace-12345" and h["x-content-type-options"] == "nosniff" and h["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in h["content-security-policy"]
    assert c.get("/api/health", headers={"x-request-id": "bad id\t<script>"}).headers["x-request-id"].isalnum()


def test_another_website_cannot_post_to_the_api():
    c = TestClient(main.app)
    assert c.post("/api/v1/monitor/pause", headers={"sec-fetch-site": "cross-site"}).status_code == 403
    assert c.get("/api/health", headers={"sec-fetch-site": "cross-site"}).status_code == 200


def test_readiness_fails_when_the_data_cannot_be_reached(monkeypatch, log):
    c = TestClient(main.app)
    assert c.get("/api/ready").json() == {"ready": True, "checks": {"data": "ok", "run_state": "ok"}, "degraded": []}
    log.sink = type("S", (), {"lost": 3, "__call__": lambda self, rec: None})()
    assert "audit" in c.get("/api/ready").json()["degraded"][0]

    class Down:
        async def query(self, *a):
            raise ConnectionError("host dbc-123 refused")
    monkeypatch.setattr(main, "get_store", Down)
    r = c.get("/api/ready")
    assert r.status_code == 503 and r.json()["checks"]["data"] == "ConnectionError"


def test_metrics_count_runs_and_never_label_by_id_or_user(people):
    rid = ask(people["alice"])[-1]["run_id"]
    people["alice"].get(f"/api/runs/{rid}/events")
    assert people["alice"].get("/api/metrics").status_code == 403
    text = people["ops"].get("/api/metrics").text
    assert 'finagent_agent_runs_total{outcome="ok",pattern="single"}' in text and 'route="/api/runs/{run_id}/events"' in text
    assert rid not in text and "alice" not in text


# ------------------------------------------------------------------ durable audit copy
class Conn:
    def __init__(self, fail=0):
        self.fail, self.rows, self.opened = fail, [], 0

    def __call__(self):
        self.opened += 1
        return self

    def cursor(self):
        return self

    __enter__ = cursor

    def __exit__(self, *a):
        pass

    def execute(self, sql, params):
        if self.fail:
            self.fail -= 1
            raise ConnectionError("no such table")
        self.rows += [params[f"hash{i}"] for i in range(len(params) // 7)]


def test_audit_copy_keeps_order_on_one_connection_and_survives_an_outage(settings):
    from finagent.config import SETTINGS
    conn = Conn(fail=1)
    sink = UCAuditSink(SETTINGS, connect=conn, pause_s=0)
    for i in range(250):
        sink({"ts": 1.0, "event": "e", "hash": str(i)})
    assert sink.flush() and conn.rows == [str(i) for i in range(250)]
    assert sink.lost == 0 and sink.sent == 250 and conn.opened == 2  # reconnected once, after the failure


def test_audit_records_that_cannot_be_copied_are_counted(settings):
    from finagent.config import SETTINGS
    sink = UCAuditSink(SETTINGS, connect=Conn(fail=99), pause_s=0)
    sink({"ts": 1.0, "event": "e", "hash": "h"})
    assert sink.flush() and sink.lost == 1 and sink.error == "ConnectionError"


def test_unknown_run_error_is_the_same_for_missing_and_foreign_runs(people):
    rid = ask(people["alice"])[-1]["run_id"]
    foreign, missing = (people["mallory"].get(f"/api/runs/{r}/events") for r in (rid, "0" * 12))
    assert (foreign.status_code, foreign.text) == (missing.status_code, missing.text)


def test_every_ended_run_is_listed_with_its_outcome(monkeypatch):
    c = TestClient(main.app)
    ask(c)

    async def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr("finagent.agents.single.TRANSACTION_INTEL.run", boom)
    ask(c)
    assert [r["status"] for r in c.get("/api/runs").json()] == ["failed", "completed"]


def test_no_all_clear_before_the_alerts_are_checked(monkeypatch):
    from app.api_v1 import Runtime
    c = TestClient(main.app)
    for ready, error, state, words in ((False, None, "checking", "Still checking"), (True, "KeyError", "failed", "Alerts are unavailable"),
                                       (True, None, "ready", "No active incidents")):
        monkeypatch.setattr(Runtime, "monitor_ready", ready)
        monkeypatch.setattr(Runtime, "monitor_error", error)
        b = c.get("/api/v1/briefing").json()
        assert b["alerts_state"] == state == c.get("/api/v1/alerts").json()["alerts_state"] and words in b["headline"]
        assert state == "ready" or "No active incidents" not in b["headline"]


# ------------------------------------------------------------------ retention
def test_purge_removes_old_history_and_keeps_active_conversations(log):
    import importlib.util
    import sqlite3
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("purge", Path(__file__).parents[1] / "scripts" / "purge_history.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    c, cp = TestClient(main.app), get_checkpoints()
    lg = {"pattern": "orchestrator", "engine": "langgraph"}
    single = ask(c, "How are Visa volumes?")[-1]["run_id"]
    gone = ask(c, "How is Apple Pay fraud over the last 7 days?", **lg)[-1]["run_id"]
    first = ask(c, "How is Google Pay fraud over the last 7 days?", **lg)[-1]["run_id"]
    second = ask(c, "and for Apple Pay?", thread_id=first, **lg)[-1]["run_id"]
    for r in (single, gone, first):
        cp._exec("UPDATE runs SET updated_at = 0 WHERE run_id = ?", (r,))
    assert mod.purge(90, apply=False) == {"runs": 2, "conversations": 1, "deleted": False} and len(cp.list_runs()) == 4
    assert mod.purge(90, apply=True)["deleted"]
    assert {r["run_id"] for r in cp.list_runs()} == {first, second}
    for db in (cp.path, cp.path.with_suffix(".langgraph.db")):
        con = sqlite3.connect(db)
        dump = list(con.iterdump())
        con.close()
        assert not [x[:80] for x in dump if single in x or gone in x] and any(first in x for x in dump)
    assert c.get("/api/audit").json()["chain_valid"]
