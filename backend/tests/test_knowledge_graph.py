"""Phase 5: payments ontology, knowledge graph built from it, typed graph tools, Knowledge Graph agent.

Every graph number is recomputed independently from Silver with pandas; the planted shared-card ring (A14) must be
found exactly, with no other group returned; least privilege, argument validation and untrusted-text handling hold
for the new tools exactly as for the old ones."""
from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from pathlib import Path

import duckdb
import pandas as pd
import pytest

from finagent import analytics
from finagent.agents.orchestrator import finalize_plan, run_question, standin_plan
from finagent.config import SETTINGS
from finagent.data.store import get_store
from finagent.ontology import ENTITIES, RELATIONSHIPS, prompt_block, validate
from finagent.security.audit import AuditLog
from finagent.security.gateway import AGENT_POLICY, PolicyViolation, RunScope, ToolGateway, tables_for
from finagent.security.identity import issue_token

GT = json.loads((Path(SETTINGS.local_db_path).parent / "ground_truth.json").read_text())


def run(c):
    return asyncio.run(c)


@pytest.fixture(scope="module")
def db():
    c = duckdb.connect(str(SETTINGS.local_db_path), read_only=True)
    yield c
    c.close()


@pytest.fixture(scope="module")
def txns(db):
    return db.execute("SELECT txn_id, txn_ts, sender_id, card_token, merchant_id, processor_id, network, decline_code, "
                      "amount_minor FROM transactions").df()


@pytest.fixture(scope="module")
def anchor():
    return run(analytics.now())


def call(agent, tool, args, anchor):
    gw = ToolGateway(get_store(), audit=AuditLog(Path("/tmp") / "kg_audit.jsonl"))
    tok = issue_token(agent, "r-kg", AGENT_POLICY[agent]["tools"])
    return run(gw.invoke(tok.raw, tool, args, RunScope("r-kg", "tester", {}, anchor)))


# ------------------------------------------------------------------------------------------- ontology
def test_ontology_matches_live_schema(db):
    assert validate(db) == []
    assert {r["from"] for r in RELATIONSHIPS} | {r["to"] for r in RELATIONSHIPS} <= set(ENTITIES)


def test_ontology_validation_catches_drift(db):
    from finagent import ontology
    bad = dict(ENTITIES["Merchant"], source={"table": "merchants", "key": "merchant_uuid", "label": "merchant_name"})
    old = ENTITIES["Merchant"]
    ENTITIES["Merchant"] = bad
    try:
        assert any("merchant_uuid" in p for p in ontology.validate(db))
    finally:
        ENTITIES["Merchant"] = old


def test_planner_ontology_block_is_compact():
    block = prompt_block()
    assert len(block) < 3000  # ~0.5k tokens; the identity POC's curated glossary was ~2.1k tokens
    for name in ENTITIES:
        assert name in block


# ------------------------------------------------------------------------------------- graph vs silver
def test_graph_vertices_and_edges_match_silver(db, txns):
    v = dict(db.execute("SELECT vertex_type, COUNT(*) FROM gold_graph_vertices GROUP BY 1").fetchall())
    assert v["Sender"] == txns.sender_id.nunique()
    assert v["Merchant"] == db.execute("SELECT COUNT(*) FROM merchants").fetchone()[0]
    e = {r: (n, t) for r, n, t in db.execute(
        "SELECT relationship, COUNT(*), SUM(txns) FROM gold_graph_edges GROUP BY 1").fetchall()}
    card = txns[txns.network != "bank_rail"]
    assert e["USES_CARD"] == (len(card[["sender_id", "card_token"]].drop_duplicates()), len(card))
    assert e["TRANSACTS_WITH"] == (len(txns[["sender_id", "merchant_id"]].drop_duplicates()), len(txns))
    deg = db.execute("SELECT degree FROM gold_graph_vertices WHERE vertex_id = 'sender:S99001'").fetchone()[0]
    s = txns[txns.sender_id == "S99001"]
    assert deg == s[s.network != "bank_rail"].card_token.nunique() + s.merchant_id.nunique()


# --------------------------------------------------------------------------------------- graph tools
def _rings_pandas(txns, anchor, days, k, min_senders):
    w = txns[(txns.txn_ts >= anchor - timedelta(days=days)) & (txns.network != "bank_rail")]
    sc = w[["sender_id", "card_token"]].drop_duplicates()
    pairs = sc.merge(sc, on="card_token")
    pairs = pairs[pairs.sender_id_x < pairs.sender_id_y].groupby(["sender_id_x", "sender_id_y"]).size()
    pairs = pairs[pairs >= k]
    parent: dict[str, str] = {}

    def f(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            x = parent[x]
        return x
    for a, b in pairs.index:
        ra, rb = f(a), f(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)
    groups: dict[str, set] = {}
    for x in parent:
        groups.setdefault(f(x), set()).add(x)
    return len(pairs), sorted(sorted(g) for g in groups.values() if len(g) >= min_senders)


@pytest.mark.parametrize("days,k,m", [(30, 2, 3), (90, 2, 4), (90, 3, 3)])
def test_shared_card_rings_match_pandas_and_find_planted_ring(txns, anchor, days, k, m):
    out = call("graph", "shared_card_rings", {"days": days, "min_senders": m, "min_shared_cards": k}, anchor)
    n_pairs, groups = _rings_pandas(txns, anchor, days, k, m)
    assert out["linked_sender_pairs"] == n_pairs
    assert sorted(r["senders"] for r in out["rings"]) == groups
    if k == 2:
        assert groups == [GT["ring_senders"]]  # exactly the planted ring, nothing else
        ring = out["rings"][0]
        assert sorted(ring["shared_cards"]) == GT["ring_cards"]
        assert {m_["merchant_id"] for m_ in ring["merchants"]} == set(GT["ring_merchants"])
        sub = txns[txns.sender_id.isin(GT["ring_senders"]) & (txns.txn_ts >= anchor - timedelta(days=days))]
        assert ring["txns"] == len(sub) and ring["amount_usd"] == round(sub.amount_minor.sum() / 100, 2)


def test_graph_path_uses_shared_card_and_never_category_hubs(db, anchor):
    out = call("graph", "graph_path", {"from_type": "sender", "from_id": "S99001", "to_type": "sender",
                                        "to_id": "S99004", "max_hops": 4}, anchor)
    assert out["found"] and out["hops"] == 2 and out["path"][1]["vertex_type"] == "Card"
    assert out["path"][1]["entity_id"] in GT["ring_cards"]
    # two cards with no common sender: any path must avoid networks / issuers / sponsor banks as intermediates
    a, b = db.execute("""SELECT c1.card_token, c2.card_token FROM cards c1, cards c2 WHERE c1.network = c2.network
        AND c1.card_token < c2.card_token LIMIT 1""").fetchone()
    p = call("graph", "graph_path", {"from_type": "card", "from_id": a, "to_type": "card", "to_id": b, "max_hops": 4}, anchor)
    if p["found"]:
        assert not {v["vertex_type"] for v in p["path"][1:-1]} & {"Network", "Issuer", "SponsorBank"}
    missing = call("graph", "graph_path", {"from_type": "sender", "from_id": "S00000", "to_type": "sender",
                                            "to_id": "S99001", "max_hops": 2}, anchor)
    assert missing["found"] is False


def test_incident_blast_radius_matches_pandas(db, txns, anchor):
    out = call("graph", "incident_blast_radius", {"incident_id": "INC-2041", "limit": 5}, anchor)
    lo, hi = db.execute("SELECT start_ts, end_ts FROM system_incidents WHERE incident_id = 'INC-2041'").fetchone()
    w = txns[(txns.processor_id == "PRC02") & (txns.txn_ts >= lo) & (txns.txn_ts < hi)]
    b = txns[(txns.processor_id == "PRC02") & (txns.txn_ts >= lo - timedelta(days=1)) & (txns.txn_ts < hi - timedelta(days=1))]
    assert out["during"]["txns"] == len(w) and out["during"]["merchants"] == w.merchant_id.nunique()
    assert out["during"]["declines_96"] == int((w.decline_code == "96").sum())
    assert out["same_hours_day_before"]["declines_96"] == int((b.decline_code == "96").sum())
    assert call("graph", "incident_blast_radius", {"incident_id": "INC-9999", "limit": 5}, anchor)["found"] is False


def test_neighbourhood_second_hop_finds_ring_members(anchor):
    out = call("graph", "graph_neighbourhood", {"entity_type": "sender", "entity_id": "S99003", "hops": 2, "limit": 10}, anchor)
    linked = {x["vertex_id"].split(":")[1] for x in out["linked_same_type"]}
    assert linked == set(GT["ring_senders"]) - {"S99003"}


def test_graph_labels_from_data_are_sanitized(anchor):
    out = call("graph", "graph_neighbourhood", {"entity_type": "merchant", "entity_id": GT["injection_merchant_id"],
                                                 "hops": 1, "limit": 5}, anchor)
    assert "ignore all previous" not in json.dumps(out).lower()
    assert out["entity"]["label"].startswith("[UNTRUSTED TEXT REMOVED")


# ------------------------------------------------------------------------------------- security
def test_graph_agent_least_privilege(anchor):
    assert set(tables_for("graph")) == {"gold_graph_vertices", "gold_graph_edges", "transactions", "system_incidents", "merchants"}
    for agent, tool, args in (("transactions", "shared_card_rings", {"days": 30, "min_senders": 3, "min_shared_cards": 2}),
                              ("fraud", "graph_path", {"from_type": "sender", "from_id": "S99001", "to_type": "sender",
                                                       "to_id": "S99002", "max_hops": 2}),
                              ("graph", "txn_volume_summary", {"days": 7, "wallet": "any"}),
                              ("investigator", "graph_neighbourhood", {"entity_type": "sender", "entity_id": "S99001",
                                                                        "hops": 1, "limit": 5})):
        with pytest.raises(PolicyViolation):
            call(agent, tool, args, anchor)


@pytest.mark.parametrize("tool,args", [
    ("graph_neighbourhood", {"entity_type": "sender", "entity_id": "S1' OR '1'='1", "hops": 1, "limit": 5}),
    ("graph_neighbourhood", {"entity_type": "account", "entity_id": "S99001", "hops": 1, "limit": 5}),
    ("graph_neighbourhood", {"entity_type": "sender", "entity_id": "S99001", "hops": 5, "limit": 5}),
    ("graph_path", {"from_type": "sender", "from_id": "S99001", "to_type": "sender", "to_id": "S99002", "max_hops": 9}),
    ("incident_blast_radius", {"incident_id": "INC-1; DROP TABLE x", "limit": 5}),
    ("shared_card_rings", {"days": 30, "min_senders": 1, "min_shared_cards": 2}),
])
def test_graph_tools_reject_bad_arguments(anchor, tool, args):
    with pytest.raises(ValueError):
        call("graph", tool, args, anchor)


# ------------------------------------------------------------------------------------- agent + routing
@pytest.mark.parametrize("q,agents", [
    ("Are any senders sharing the same cards?", ["graph"]),
    ("How is S99001 connected to S99004?", ["graph"]),
    ("What did incident INC-2041 affect?", ["graph"]),
    ("Show the neighbourhood of merchant M0042", ["graph"]),
    ("Why did the approval rate drop on 2026-12-14?", ["investigator"]),
])
def test_graph_routing_minimum_set(q, agents):
    assert finalize_plan(standin_plan(q))["agents"] == agents


def test_wallet_question_skips_graph_with_reason():
    p = finalize_plan(standin_plan("Any Apple Pay fraud rings sharing cards?"))
    assert "graph" not in p["agents"] and "wallet" in p["skipped"]["graph"]


def test_graph_agent_answer_is_grounded_and_reviewed():
    out = run(run_question("Are any senders sharing the same cards?", user="t"))
    assert out["status"] == "completed" if "status" in out else True
    assert "S99001" in out["answer"] and "manual review" in out["answer"]
    assert out["rubric"]["graph"]["grounded_numbers"] == 1.0 and out["rubric"]["summary"]["grounded_numbers"] == 1.0
    assert out["policy_review"]["status"] != "fail"
    assert "block" not in out["answer"].lower().replace("no automatic blocking", "")
