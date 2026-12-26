"""Tools as an interface for a model: definitions, errors, and what enters the context (docs/TOOL_DESIGN.md)."""
from __future__ import annotations

import asyncio
import copy
import json
import re
from types import SimpleNamespace

import pytest

from evals import tool_eval
from finagent import analytics, llm
from finagent.agents.base import Runtime, Task
from finagent.agents.specialists import SPECIALISTS
from finagent.data.store import get_store
from finagent.events import Emitter
from finagent.security.audit import AuditLog
from finagent.security.gateway import AGENT_POLICY, PolicyViolation, RunScope, ToolGateway, validate_args
from finagent.security.identity import issue_token
from finagent.tools.presentation import describe_error, model_view, render, split_format
from finagent.tools.registry import TOOLS, ToolContext, ToolInputError

MODEL_TOOLS = [t for t in TOOLS.values() if t.model_facing]


def run(c):
    return asyncio.run(c)


def call(agent, tool, args, tmp_path, store=None):
    gw = ToolGateway(store or get_store(), audit=AuditLog(tmp_path / "a.jsonl"))
    tok = issue_token(agent, "td", AGENT_POLICY[agent]["tools"])
    return run(gw.invoke(tok.raw, tool, args, RunScope("td", "u", {}, run(analytics.now()))))


# ------------------------------------------------------------------------------------------- definitions
@pytest.mark.parametrize("t", MODEL_TOOLS, ids=lambda t: t.name)
def test_definition_explains_itself_and_is_valid_for_strict_mode(t):
    api = t.api_schema()
    assert len(t.description) >= 120
    text = json.dumps(api["input_schema"])
    for keyword in ("maxItems", "minimum", "maximum", "oneOf"):  # strict tool use rejects these with a 400
        assert f'"{keyword}"' not in text
    assert api["strict"] and set(api["input_schema"]["required"]) == set(api["input_schema"]["properties"])
    for name, p in api["input_schema"]["properties"].items():
        assert p.get("description") or name.endswith(("_type", "_id")), f"{t.name}.{name} has no description"
    validate_args(t.input_schema, t.example_args())
    assert "response_format" not in t.input_schema["properties"]  # presentation only: the gateway never sees it


def test_descriptions_only_point_to_tools_the_reader_has():
    """Sending an agent to a tool it is not granted would cause a denied call."""
    for agent, policy in AGENT_POLICY.items():
        for name in policy["tools"]:
            named = {t for t in TOOLS if t != name and re.search(rf"\b{t}\b", json.dumps(TOOLS[name].api_schema()))}
            assert named <= set(policy["tools"]), f"{agent}: {name} points to {named - set(policy['tools'])}"


def test_code_only_tools_are_granted_only_to_the_monitor():
    code_only = {t.name for t in TOOLS.values() if not t.model_facing}
    assert code_only == set(AGENT_POLICY["monitor"]["tools"])
    assert not any(code_only & set(p["tools"]) for a, p in AGENT_POLICY.items() if a != "monitor")


def test_definitions_contain_no_planted_answers():
    """An id or date from the ground truth in a description or example would hand Claude the eval's answer."""
    def ids(v):
        if isinstance(v, (list, dict)):
            return {x for y in (v.values() if isinstance(v, dict) else v) for x in ids(y)}
        return {v} if isinstance(v, str) and re.fullmatch(r"[A-Z]+-?\d+|\d{4}-\d\d-\d\d|tok_\w+", v) else set()
    planted = ids(tool_eval.GT)
    assert {"2026-12-14", "PRC02", "INC-2041", "S07777"} <= planted
    shown = json.dumps([[t.api_schema(), t.example_args()] for t in TOOLS.values()] + [a.system_prompt() for a in tool_eval.AGENTS.values()])
    assert {x for x in planted if x in shown} == set()


# ------------------------------------------------------------------------------------------- errors
def test_every_malformed_call_gets_a_message_that_leads_to_a_working_call():
    rows = run(tool_eval.error_quality())
    assert [r for r in rows if not r["pass"]] == []


def test_all_problems_are_reported_at_once():
    with pytest.raises(ToolInputError) as e:
        validate_args(TOOLS["top_merchants"].input_schema, {"days": 45, "wallet": "applepay", "region": "US"})
    msg = str(e.value)
    assert "days=45" in msg and "did you mean apple_pay?" in msg and "region is not an argument" in msg and "limit is missing" in msg


def test_max_items_is_still_enforced_by_the_gateway():
    f = {"dimension": "wallet", "value": "apple_pay"}
    with pytest.raises(ToolInputError, match="maximum is 3"):
        validate_args(TOOLS["metric_daily"].input_schema, {"metric": "approval_rate", "days": 7, "filters": [f] * 4})


def test_denial_lists_only_the_callers_own_tools(tmp_path):
    with pytest.raises(PolicyViolation) as e:
        call("settlement", "chargeback_rate", {"days": 30}, tmp_path)
    assert "settlement_summary, settlement_exceptions" in str(e.value) and "fraud_model_performance" not in str(e.value)


@pytest.mark.parametrize("day", ["2026-02-30", "2026-13-01", "0000-01-01", "0001-01-03"])
def test_impossible_date_is_reported_as_fixable(tmp_path, day):
    args = {"metric": "approval_rate", "day": day, "baseline_days": 7, "dimension": "wallet", "filters": []}
    with pytest.raises(ToolInputError, match="not a real date") as e:
        call("transactions", "segment_breakdown", args, tmp_path)
    assert day in describe_error(e.value, "segment_breakdown")
    with pytest.raises(ToolInputError, match="not a real date"):
        call("monitor", "business_signals", {"day": day}, tmp_path)


def test_operating_system_permission_error_is_internal():
    msg = describe_error(PermissionError(13, "Permission denied", "/app/data/audit.jsonl"), "top_merchants")
    assert "/app" not in msg and "failed inside the tool" in msg
    assert "not entitled" in describe_error(PolicyViolation("not entitled"), "top_merchants")


def test_internal_errors_do_not_reach_the_model():
    msg = describe_error(RuntimeError("SELECT secret FROM finagent_poc.payments.x on host abc"), "top_merchants")
    assert "SELECT" not in msg and "host" not in msg and "Do not repeat" in msg
    assert "smaller window" in describe_error(asyncio.TimeoutError(), "top_merchants")  # str(TimeoutError()) is empty
    assert "once" in describe_error(ConnectionError("10.0.0.1 refused"), "x") and "10.0" not in describe_error(ConnectionError("10.0.0.1"), "x")


# ------------------------------------------------------------------------------------------- responses
def test_concise_view_keeps_planted_facts():
    assert [r for r in run(tool_eval.facts_kept()) if not r["pass"]] == []


def test_concise_view_says_what_it_left_out(tmp_path):
    t = TOOLS["metric_daily"]
    full = call("transactions", "metric_daily", {"metric": "approval_rate", "days": 90, "filters": []}, tmp_path)
    before = json.dumps(full)
    view = model_view(t, full)
    assert view["series"] == full["series"][-14:] and view["worst_day"] == full["worst_day"]
    assert view["_notes"] == [f"series: last 14 of {len(full['series'])} rows. For the rest, repeat with response_format='detailed'."]
    assert model_view(t, full, "detailed")["series"] == full["series"]
    assert json.dumps(full) == before  # the evidence copy is never modified
    assert view["_evidence"]["query_ids"] == full["_evidence"]["query_ids"] and view["_evidence"]["window"]


def test_cents_are_dropped_only_next_to_the_usd_figure():
    t = TOOLS["top_merchants"]
    view = model_view(t, {"a": [{"amount_minor": 100, "amount_usd": 1.0}], "b": {"fee_minor": 5}})
    assert view["a"] == [{"amount_usd": 1.0}] and view["b"] == {"fee_minor": 5}


def test_size_cap_holds_in_both_formats_and_is_announced():
    t = TOOLS["top_merchants"]
    big = {"merchants": [{"merchant_id": f"M{i:04}", "approved_usd": float(i)} for i in range(2000)]}
    for fmt in ("concise", "detailed"):
        view = model_view(t, big, fmt, max_chars=4000)
        assert len(render(view)) <= 4000 and view["merchants"][0]["merchant_id"] == "M0000"
        assert "of 2000 rows" in view["_notes"][0] and "narrow the call" in view["_notes"][0]
    assert "too large" in model_view(t, {"blob": "x" * 9000}, max_chars=4000)["_notes"][0]


def test_one_huge_row_is_shortened_inside_and_the_rest_survives():
    big = {"senders": [f"S{i:05}" for i in range(3000)], "txns": 7, "amount_usd": 12.5}
    result = {"rings": [big, {"senders": ["S1", "S2"], "txns": 2, "amount_usd": 3.0}], "ring_count": 2}
    before = json.dumps(result)
    for fmt in ("concise", "detailed"):
        view = model_view(TOOLS["shared_card_rings"], result, fmt, max_chars=4000)
        assert len(render(view)) <= 4000 and view["ring_count"] == 2 and view["rings"][1] == result["rings"][1]
        assert view["rings"][0]["txns"] == 7 and view["rings"][0]["senders"][0] == "S00000"
        assert "rings[0].senders: first" in view["_notes"][0] and "of 3000 rows" in view["_notes"][0]
    assert json.dumps(result) == before
    view = model_view(TOOLS["shared_card_rings"], {"blob": "x" * 9000, "ring_count": 2}, max_chars=4000)
    assert view["ring_count"] == 2 and "blob: too large" in view["_notes"][0]


def test_size_cap_holds_for_many_large_rows():
    rows = [{"senders": [f"S{i:05}" for i in range(400)], "id": n} for n in range(40)]
    view = model_view(TOOLS["shared_card_rings"], {"rings": rows}, max_chars=6000)
    assert len(render(view)) <= 6000 and view["rings"][0]["id"] == 0
    labels = [int(n[6:n.index("]")]) for n in view["_notes"] if n.startswith("rings[")]
    assert all(i < len(view["rings"]) for i in labels)  # no note about a row that is not shown


def test_dropped_fields_are_announced(tmp_path):
    full = call("revenue", "merchant_profitability", {"days": 30, "limit": 5}, tmp_path)
    t = TOOLS["merchant_profitability"]
    assert "pricing_plan" not in model_view(t, full)["lowest_margin"][0]
    assert "archetype, pricing_plan" in model_view(t, full)["_notes"][0]
    assert "pricing_plan" in model_view(t, full, "detailed")["lowest_margin"][0] and "_notes" not in model_view(t, full, "detailed")


def test_overlap_uses_the_fullest_list_when_a_call_was_repeated():
    m = lambda i: {"merchant_id": f"M{i}", "merchant_name": "n", "disputes": 1, "top_reason_code": "10.4",  # noqa: E731
                   "top_reason_share": 1.0, "fraud_txns": 3}
    board = {"fraud": {"fraud_hotspot_merchants": {"merchants": [m(1)]}, "fraud_hotspot_merchants#2": {"merchants": [m(1), m(2)]}},
             "chargeback": {"chargeback_merchants": {"merchants": [m(2)]}}}
    ctx = ToolContext(tool_eval.SETTINGS, None, (), board, run(analytics.now()))
    out = run(TOOLS["cross_signal_overlap"].fn(ctx, {}))
    assert [x["merchant_id"] for x in out["overlap_merchants"]] == ["M2"] and out["inputs_available"] == {"fraud": True, "chargeback": True}


def test_row_cap_is_never_silent(tmp_path):
    ctx = ToolContext(tool_eval.SETTINGS, get_store(), ("merchants",), {}, run(analytics.now()))
    rows = run(ctx.sql("SELECT merchant_id FROM {merchants}", {}, max_rows=5))
    assert len(rows) == 5 and ctx.queries[0]["row_cap_hit"] == 5
    total = run(ctx.sql("SELECT COUNT(*) AS n FROM {merchants}", {}, max_rows=1))  # exactly full is not cut off
    assert len(total) == 1 and "row_cap_hit" not in ctx.queries[1]
    note = model_view(TOOLS["top_merchants"], {"_evidence": {"query_ids": [], "window": {}, "row_cap_hit": 5}})["_notes"][0]
    assert "limit of 5 rows" in note


def test_empty_results_explain_themselves_and_invent_nothing(tmp_path):
    bad_filter = [{"dimension": "processor_id", "value": "PRC99"}]
    m = call("transactions", "metric_daily", {"metric": "approval_rate", "days": 7, "filters": bad_filter}, tmp_path)
    assert m["series"] == [] and m["worst_day"] is None and "filter values" in m["note"]
    s = call("transactions", "segment_breakdown", {"metric": "approval_rate", "day": "2030-01-01", "baseline_days": 7,
                                                    "dimension": "wallet", "filters": []}, tmp_path)
    assert s["segment_txns_day"] == 0 and "latest data is from 2026-12-15" in s["note"]
    assert "sender:S00123" in call("graph", "graph_neighbourhood", {"entity_type": "sender", "entity_id": "S00", "hops": 1,
                                                                    "limit": 5}, tmp_path)["note"]
    inc = call("graph", "incident_blast_radius", {"incident_id": "INC-999999", "limit": 5}, tmp_path)
    assert inc["found"] is False and "INC-2041" in inc["note"]


def test_empty_window_reports_zero_declines_and_screenings(tmp_path):
    class Empty:
        async def query(self, sql, params, max_rows):
            return []
    ctx = lambda name: ToolContext(tool_eval.SETTINGS, Empty(), TOOLS[name].tables, {}, run(analytics.now()))  # noqa: E731
    assert run(TOOLS["decline_breakdown"].fn(ctx("decline_breakdown"), {"days": 7, "wallet": "any"}))["total_declines"] == 0
    assert run(TOOLS["screening_summary"].fn(ctx("screening_summary"), {"days": 7}))["screenings"] == 0


def test_metric_daily_covers_the_removed_daily_trend_tool(tmp_path):
    assert "daily_trend" not in TOOLS
    out = call("transactions", "metric_daily", {"metric": "approval_rate", "days": 30, "filters": []}, tmp_path)
    vol = call("transactions", "txn_volume_summary", {"days": 30, "wallet": "any"}, tmp_path)
    assert sum(r["n"] for r in out["series"]) == vol["total_txns"]
    assert sum(r["approved_usd"] for r in out["series"]) == pytest.approx(vol["approved_usd"], abs=0.5)


def test_response_format_is_split_off_before_the_gateway():
    args = {"days": 7, "response_format": "detailed"}
    assert split_format(args) == ({"days": 7}, "detailed") and "response_format" in args
    assert split_format({"days": 7})[1] == "concise"
    with pytest.raises(ToolInputError):
        split_format({"response_format": "verbose"})


# ------------------------------------------------------------------------------------------- the Claude loop
class _Block(SimpleNamespace):
    def to_dict(self):
        return dict(vars(self))


def _check_results(messages):
    """The API's rule for tool results, which it enforces with a 400: the message after a call answers it once, and a second
    result for the same call needs a response from Claude in between. Consecutive user messages count as one."""
    turns = []
    for m in messages:
        blocks = m["content"] if isinstance(m["content"], list) else []
        if turns and turns[-1][0] == m["role"]:
            turns[-1][1].extend(blocks)
        else:
            turns.append((m["role"], list(blocks)))
    ended = set()
    for i, (role, blocks) in enumerate(turns):
        ids = [b["tool_use_id"] for b in blocks if b["type"] == "tool_result"]
        assert len(ids) == len(set(ids)), f"each tool_use must have a single result: {ids}"
        assert not ended & set(ids), "a result was sent after the call's final result"
        ended |= {b["tool_use_id"] for b in blocks if b["type"] == "tool_result" and b.get("status") != "running"}
        if role == "assistant":
            answered = {b.get("tool_use_id") for b in turns[i + 1][1]} if i + 1 < len(turns) else set()
            assert {b["id"] for b in blocks if b["type"] == "tool_use"} <= answered, "a call was left unanswered"


class _FakeClaude:
    """Scripted responses in place of the API; records what each request would have sent."""

    def __init__(self, turns):
        self.turns, self.requests = iter(turns), []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    async def _create(self, **kw):
        self.requests.append({**kw, "messages": copy.deepcopy(kw["messages"])})
        _check_results(kw["messages"])
        blocks = next(self.turns)
        return SimpleNamespace(content=blocks, usage=SimpleNamespace(input_tokens=10, output_tokens=5),
                               stop_reason="tool_use" if any(b.type == "tool_use" for b in blocks) else "end_turn")


def test_claude_loop_shapes_context_and_keeps_full_evidence(monkeypatch, tmp_path):
    use = lambda i, name, **a: _Block(type="tool_use", id=i, name=name, input=a)  # noqa: E731
    fake = _FakeClaude([
        [use("a", "metric_daily", metric="approval_rate", days=90, filters=[], response_format="concise"),
         use("b", "top_merchants", days=45, wallet="any", limit=5, response_format="concise"),
         use("c", "chargeback_rate", days=30, response_format="concise")],
        [_Block(type="text", text="Done.\nCaveat: none.")]])
    monkeypatch.setattr(llm, "_client", lambda: fake)
    gw = ToolGateway(get_store(), audit=AuditLog(tmp_path / "a.jsonl"))
    rt = Runtime(gw, RunScope("loop", "u", {}, run(analytics.now())), Emitter("loop"), "anthropic")
    res = run(SPECIALISTS["transactions"].run(Task("q", 90, "any"), rt))
    a, b, c = fake.requests[1]["messages"][-1]["content"]
    assert len(json.loads(a["content"])["series"]) == 14 and "_notes" in a["content"]
    assert len(res.findings["metric_daily"]["series"]) == 90  # evidence and grounding use the complete result
    assert b["status"] == "failed" and "days=45 is not allowed" in b["content"]
    assert c["status"] == "failed" and "Your tools:" in c["content"]
    assert (res.status, res.tool_errors, res.denied_calls) == ("done", 2, 1)
    assert res.usage == {"input_tokens": 20, "output_tokens": 10}


def test_unknown_tool_name_is_denied_and_audited(monkeypatch, tmp_path):
    fake = _FakeClaude([[_Block(type="tool_use", id="x", name="run_sql", input={"q": "SELECT 1", "response_format": "concise"})],
                        [_Block(type="text", text="Not available.")]])
    monkeypatch.setattr(llm, "_client", lambda: fake)
    gw = ToolGateway(get_store(), audit=AuditLog(tmp_path / "a.jsonl"))
    rt = Runtime(gw, RunScope("unk", "u", {}, run(analytics.now())), Emitter("unk"), "anthropic")
    res = run(SPECIALISTS["fraud"].run(Task("q", 30, "any"), rt))
    assert (res.tool_errors, res.denied_calls) == (1, 1)
    assert "Your tools:" in fake.requests[1]["messages"][-1]["content"][0]["content"]
    log = [json.loads(x) for x in (tmp_path / "a.jsonl").read_text().splitlines()]
    assert any("run_sql" in json.dumps(r) and "denied" in json.dumps(r) for r in log)


@pytest.mark.parametrize("answer,fact,ok", [
    ("Approval was 96.1% (code 91)", "96", False), ("1,096 declines", "96", False), ("code 96.", "96", True),
    ("Decline code **96** rose", ("code 96",), True), ("INC-20411", "INC-2041", False), ("(INC-2041)", "INC-2041", True)])
def test_eval_matches_whole_facts(answer, fact, ok):
    assert tool_eval.states(answer, fact) is ok


def test_eval_questions_do_not_contain_their_answers():
    for _, _, question, _, _, facts, _ in tool_eval.TASKS:
        assert not [f for f in facts if tool_eval.states(question, f)], question


def test_background_job_failure_is_explained(monkeypatch, tmp_path):
    async def boom(ctx, a):
        raise RuntimeError("SELECT * FROM internal_table")
    monkeypatch.setattr(TOOLS["deep_scan_missed_fraud"], "fn", boom)
    fake = _FakeClaude([
        [_Block(type="tool_use", id="s", name="deep_scan_missed_fraud", input={"days": 30, "response_format": "concise"})],
        [_Block(type="text", text="Waiting.")], [_Block(type="text", text="Unavailable.")]])
    monkeypatch.setattr(llm, "_client", lambda: fake)
    gw = ToolGateway(get_store(), audit=AuditLog(tmp_path / "a.jsonl"))
    rt = Runtime(gw, RunScope("bg", "u", {}, run(analytics.now())), Emitter("bg"), "anthropic")
    run(SPECIALISTS["fraud"].run(Task("q", 30, "any"), rt))
    sent = json.dumps(fake.requests[-1]["messages"][1:], default=str)
    assert "deep_scan_missed_fraud failed inside the tool" in sent and "internal_table" not in sent


FRAUD_CALLS = [("p", "fraud_model_performance", {"days": 30, "wallet": "any"}), ("m", "missed_fraud_breakdown", {"days": 30}),
               ("s", "deep_scan_missed_fraud", {"days": 30})]


def _fraud_run(monkeypatch, tmp_path, turns, scan_seconds=0.0):
    """The fraud agent against scripted responses, with the background scan ending at once or after `scan_seconds`."""
    async def scan(ctx, a):
        await asyncio.sleep(scan_seconds)
        return {"scan": "complete"}

    async def quick(ctx, a):
        await asyncio.sleep(0.05)
        return {"rows": 1}
    for _, name, _ in FRAUD_CALLS:
        monkeypatch.setattr(TOOLS[name], "fn", scan if TOOLS[name].slow else quick)
    fake = _FakeClaude(turns)
    monkeypatch.setattr(llm, "_client", lambda: fake)
    gw = ToolGateway(get_store(), audit=AuditLog(tmp_path / "a.jsonl"))
    rt = Runtime(gw, RunScope("race", "u", {}, run(analytics.now())), Emitter("race"), "anthropic")
    return fake, run(SPECIALISTS["fraud"].run(Task("How is fraud performing?", 30, "any"), rt))


def _fraud_calls(*extra):
    return [_Block(type="tool_use", id=i, name=n, input={**a, "response_format": "concise"}) for i, n, a in FRAUD_CALLS] + list(extra)


@pytest.mark.parametrize("with_wait", [False, True])
def test_background_job_that_finishes_first_is_answered_once(monkeypatch, tmp_path, with_wait):
    """Regression: the scan ended while the other tools of the same response ran, and the message had two results for it."""
    wait = [_Block(type="tool_use", id="w", name="wait", input={})] if with_wait else []
    fake, res = _fraud_run(monkeypatch, tmp_path, [_fraud_calls(*wait), [_Block(type="text", text="Done.")]])
    assert (res.status, res.error) == ("done", None)
    scan = [b for b in fake.requests[1]["messages"][-1]["content"] if b["tool_use_id"] == "s"]
    assert len(scan) == 1 and "status" not in scan[0] and "complete" in scan[0]["content"]


@pytest.mark.parametrize("second", [
    [_Block(type="tool_use", id="w", name="wait", input={})],
    [_Block(type="tool_use", id="w", name="wait", input={}), _Block(type="tool_use", id="w2", name="wait", input={})],
    [_Block(type="text", text="The scan is still running.")],
    []], ids=["wait", "two waits", "ends its turn", "empty response"])
def test_background_job_that_finishes_later_reaches_claude(monkeypatch, tmp_path, second):
    fake, res = _fraud_run(monkeypatch, tmp_path, [_fraud_calls(), second, [_Block(type="text", text="Done.")]], scan_seconds=0.5)
    assert (res.status, res.error, res.summary) == ("done", None, "Done.")
    first = {b["tool_use_id"]: b for b in fake.requests[1]["messages"][-1]["content"]}
    assert first["s"]["status"] == "running"
    last = {b["tool_use_id"]: b for b in fake.requests[2]["messages"][-1]["content"]}
    assert "complete" in last["s"]["content"] and "status" not in last["s"]


def test_a_safety_fallback_block_goes_back_as_it_came():
    from anthropic.types.beta import BetaFallbackBlock

    wire = {"type": "fallback", "from": {"model": "a"}, "to": {"model": "b"}, "trigger": {"type": "refusal", "category": None}}
    assert llm._dump([BetaFallbackBlock.model_validate(wire)]) == [wire]


def test_eval_tasks_are_answerable_with_the_tools(monkeypatch):
    monkeypatch.setenv("FINAGENT_LLM", "standin")
    assert [(r["question"], r["missing"]) for r in run(tool_eval.tasks("standin")) if not r["pass"]] == []
