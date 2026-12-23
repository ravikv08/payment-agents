"""Knowledge-graph tools (Phase 5). Typed, read-only, parameterised, like every other tool: no Cypher or SQL from the
model. The graph is gold_graph_vertices / gold_graph_edges, built from finagent/ontology/payments.yaml.

Path rules (documented because they change answers):
- Networks, issuers and sponsor banks are category hubs: two cards both being Visa is an attribute, not a link, so
  paths never pass THROUGH them (they can still be an endpoint).
- Among shortest paths, the one through the lowest-degree intermediates is returned (a shared card is a stronger link
  than a shared large merchant).
"""
from __future__ import annotations

from datetime import timedelta

from finagent.tools.performance import _ts
from finagent.tools.registry import DAYS, LIMIT, ToolContext, _r, tool

TYPES = ["sender", "card", "merchant", "issuer", "processor", "network", "sponsorbank", "incident", "networkstatusevent"]
ETYPE = {"type": "string", "enum": TYPES, "description": "Entity type from the payments ontology"}
EID = {"type": "string", "pattern": r"^[A-Za-z0-9_\-]{2,32}$", "description": "Entity id without the type prefix: sender S07777, "
       "merchant M0042, card tok_..., processor PRC02, issuer ISS06, incident INC-2041, network visa"}
CATEGORY_HUBS = ("Network", "Issuer", "SponsorBank")
V, E = ("gold_graph_vertices", "gold_graph_edges")
FRONTIER_CAP = 50_000


NOT_FOUND = ("Check that entity_type matches the id. Results show entities as type:id (sender:S07777); pass the two parts "
             "separately. If they are right, the entity has no activity in the data.")


def _vid(t: str, i: str) -> str:
    return f"{t}:{i}"


async def _vertex(ctx: ToolContext, vid: str) -> dict | None:
    rows = await ctx.sql("SELECT vertex_id, vertex_type, entity_id, label, degree FROM {gold_graph_vertices} WHERE vertex_id = :v",
                         {"v": vid})
    return rows[0] if rows else None


@tool("graph_neighbourhood", "Everything directly connected to one entity in the payments knowledge graph (cards a sender "
      "used, merchants it transacted with, a merchant's processors and sponsor bank...), summarised by relationship, plus "
      "with hops=2 the entities most strongly linked through shared neighbours (e.g. other senders sharing its cards). Use it to "
      "explore one known entity. For how two known entities are linked, use graph_path; to search for unknown groups, use "
      "shared_card_rings.",
      {"entity_type": ETYPE, "entity_id": EID, "hops": {"type": "integer", "enum": [1, 2],
       "description": "1 = direct connections only; 2 = also similar entities reached through shared neighbours"}, "limit": LIMIT},
      tables=(V, E), example={"entity_type": "sender", "entity_id": "S07777", "hops": 1, "limit": 5})
async def graph_neighbourhood(ctx: ToolContext, a: dict) -> dict:
    vid = _vid(a["entity_type"], a["entity_id"])
    v = await _vertex(ctx, vid)
    if not v:
        return {"entity": vid, "found": False, "note": NOT_FOUND}
    one = """SELECT CASE WHEN e.src = :v THEN e.dst ELSE e.src END AS nb, e.relationship,
               CASE WHEN e.src = :v THEN 'out' ELSE 'in' END AS direction, e.txns, e.amount_minor FROM {gold_graph_edges} e
             WHERE e.src = :v OR e.dst = :v"""
    by_rel = await ctx.sql(f"""SELECT n.relationship, n.direction, x.vertex_type AS neighbour_type, COUNT(*) AS neighbours,
               SUM(n.txns) AS txns, SUM(n.amount_minor) AS amount_minor FROM ({one}) n
             JOIN {{gold_graph_vertices}} x ON x.vertex_id = n.nb GROUP BY 1, 2, 3 ORDER BY neighbours DESC, 1""", {"v": vid})
    top = await ctx.sql(f"""SELECT n.nb AS vertex_id, x.vertex_type, x.label, n.relationship, n.txns, n.amount_minor, x.degree
             FROM ({one}) n JOIN {{gold_graph_vertices}} x ON x.vertex_id = n.nb
             ORDER BY n.txns DESC NULLS LAST, x.degree DESC, n.nb LIMIT {int(a['limit'])}""", {"v": vid})
    out = {"entity": {**v}, "found": True, "degree": v["degree"],
           "by_relationship": [{**r, "amount_usd": _r((r["amount_minor"] or 0) / 100, 2)} for r in by_rel],
           "top_neighbours": [{**r, "amount_usd": _r((r["amount_minor"] or 0) / 100, 2)} for r in top]}
    if a["hops"] == 2:
        # second hop through non-hub neighbours: who shares this entity's cards / merchants / processors
        two = await ctx.sql(f"""WITH n1 AS (SELECT n.nb FROM ({one}) n JOIN {{gold_graph_vertices}} x ON x.vertex_id = n.nb
                   WHERE x.vertex_type NOT IN ('Network', 'Issuer', 'SponsorBank'))
                 SELECT CASE WHEN e.src = n1.nb THEN e.dst ELSE e.src END AS vertex_id, x.vertex_type, x.label,
                   COUNT(DISTINCT n1.nb) AS shared_neighbours, MIN(n1.nb) AS example_via, SUM(e.txns) AS txns
                 FROM n1 JOIN {{gold_graph_edges}} e ON e.src = n1.nb OR e.dst = n1.nb
                 JOIN {{gold_graph_vertices}} x ON x.vertex_id = CASE WHEN e.src = n1.nb THEN e.dst ELSE e.src END
                 WHERE CASE WHEN e.src = n1.nb THEN e.dst ELSE e.src END <> :v AND x.vertex_type = :t
                 GROUP BY 1, 2, 3 HAVING COUNT(DISTINCT n1.nb) >= 2
                 ORDER BY shared_neighbours DESC, txns DESC, 1 LIMIT {int(a['limit'])}""",
                            {"v": vid, "t": v["vertex_type"]})
        out["linked_same_type"] = two
        out["second_hop_rule"] = ("same-type entities sharing at least 2 neighbours; networks, issuers and sponsor banks "
                                  "are not used as links")
    return out


@tool("graph_path", "Shortest explainable connection between two entities in the knowledge graph (up to max_hops), "
      "e.g. how a sender is linked to another sender or to an incident. Category hubs (networks, issuers, sponsor banks) "
      "are never used as intermediate links; ties go to the path through the least-connected intermediates. Needs both ids. "
      "A connection is not evidence of wrongdoing.",
      {"from_type": ETYPE, "from_id": EID, "to_type": ETYPE, "to_id": EID, "max_hops": {"type": "integer", "enum": [2, 3, 4], "description": "Longest path to accept. Start with 4; more hops mean a weaker link"}},
      tables=(V, E), example={"from_type": "sender", "from_id": "S99001", "to_type": "sender", "to_id": "S99004", "max_hops": 4})
async def graph_path(ctx: ToolContext, a: dict) -> dict:
    s, t = _vid(a["from_type"], a["from_id"]), _vid(a["to_type"], a["to_id"])
    vs, vt = await _vertex(ctx, s), await _vertex(ctx, t)
    if not vs or not vt:
        return {"from": s, "to": t, "found": False, "reason": "entity not in graph: " + ", ".join(x for x, y in ((s, vs), (t, vt)) if not y),
                "note": NOT_FOUND}
    if s == t:
        return {"from": s, "to": t, "found": True, "hops": 0, "path": [vs]}
    parent: dict[str, tuple[str, str]] = {}  # vertex -> (parent, relationship)
    cost = {s: 0}  # sum of intermediate degrees along the best path found so far
    frontier, seen, hit = [s], {s}, None
    for depth in range(1, a["max_hops"] + 1):
        rows = await ctx.sql("""WITH f AS (SELECT vertex_id AS id FROM {gold_graph_vertices} WHERE vertex_id IN (:ids))
              SELECT f.id AS frm, CASE WHEN e.src = f.id THEN e.dst ELSE e.src END AS nxt, e.relationship, x.degree, x.vertex_type
              FROM f JOIN {gold_graph_edges} e ON e.src = f.id OR e.dst = f.id
              JOIN {gold_graph_vertices} x ON x.vertex_id = CASE WHEN e.src = f.id THEN e.dst ELSE e.src END""",
                             {"ids": frontier}, max_rows=10 * FRONTIER_CAP)
        best: dict[str, tuple[int, str, str, int]] = {}
        for r in rows:
            n = r["nxt"]
            if n in seen or (n != t and r["vertex_type"] in CATEGORY_HUBS):
                continue
            cand = (cost[r["frm"]], r["frm"], r["relationship"], r["degree"])
            if n not in best or cand[:2] < best[n][:2]:
                best[n] = cand
        for n, (c, frm, rel, d) in best.items():
            parent[n] = (frm, rel)
            cost[n] = c + d
            seen.add(n)
        if t in best:
            hit = depth
            break
        frontier = sorted(best, key=lambda n: (cost[n], n))[:FRONTIER_CAP]
        if not frontier:
            break
    if hit is None:
        return {"from": s, "to": t, "found": False, "max_hops": a["max_hops"],
                "reason": f"no connection within {a['max_hops']} hops (category hubs excluded as links)"}
    chain, n = [], t
    while n != s:
        p, rel = parent[n]
        chain.append((p, rel, n))
        n = p
    chain.reverse()
    ids = [s] + [c[2] for c in chain]
    meta = {r["vertex_id"]: r for r in await ctx.sql(
        "SELECT vertex_id, vertex_type, entity_id, label, degree FROM {gold_graph_vertices} WHERE vertex_id IN (:ids)",
        {"ids": ids})}
    edges = []
    for p, rel, n in chain:
        er = await ctx.sql("""SELECT src, dst, relationship, txns, amount_minor, first_ts, last_ts FROM {gold_graph_edges}
              WHERE relationship = :r AND ((src = :a AND dst = :b) OR (src = :b AND dst = :a))""", {"r": rel, "a": p, "b": n})
        e = er[0] if er else {"src": p, "dst": n, "relationship": rel}
        edges.append({**e, "amount_usd": _r((e.get("amount_minor") or 0) / 100, 2) if e.get("amount_minor") is not None else None})
    return {"from": s, "to": t, "found": True, "hops": hit, "path": [meta[i] for i in ids], "edges": edges,
            "rule": "shortest path; category hubs excluded as links; ties to least-connected intermediates"}


@tool("shared_card_rings", "Groups of senders linked by reusing the same card tokens in the window (possible mule or "
      "collusion ring): senders are linked when they share at least min_shared_cards cards, and linked groups with at "
      "least min_senders senders are returned with their cards, merchants, volume and how the fraud model scored them. "
      "Use it when nobody has named an entity yet. A pattern to review, not a fraud determination.",
      {"days": DAYS, "min_senders": {"type": "integer", "enum": [3, 4, 5], "description": "Smallest group to return. Start with 3"},
       "min_shared_cards": {"type": "integer", "enum": [2, 3],
                            "description": "Cards two senders must share to count as linked. Start with 2; 3 is stricter"}}, tables=("transactions",))
async def shared_card_rings(ctx: ToolContext, a: dict) -> dict:
    p = {"start": ctx.start(a["days"]), "k": a["min_shared_cards"]}
    pairs = await ctx.sql("""WITH sc AS (SELECT DISTINCT t.sender_id, t.card_token FROM {transactions} t
              WHERE t.txn_ts >= CAST(:start AS TIMESTAMP) AND t.network <> 'bank_rail')
            SELECT a.sender_id AS s1, b.sender_id AS s2, COUNT(*) AS shared_cards FROM sc a JOIN sc b
              ON a.card_token = b.card_token AND a.sender_id < b.sender_id GROUP BY 1, 2 HAVING COUNT(*) >= :k
            ORDER BY 1, 2""", p, max_rows=100_000)
    root: dict[str, str] = {}

    def find(x: str) -> str:
        root.setdefault(x, x)
        while root[x] != x:
            root[x] = root[root[x]]
            x = root[x]
        return x
    for r in pairs:
        ra, rb = find(r["s1"]), find(r["s2"])
        if ra != rb:
            root[max(ra, rb)] = min(ra, rb)
    groups: dict[str, list[str]] = {}
    for x in list(root):
        groups.setdefault(find(x), []).append(x)
    rings = sorted((sorted(g) for g in groups.values() if len(g) >= a["min_senders"]), key=lambda g: (-len(g), g[0]))
    out = []
    for g in rings[:10]:
        rows = await ctx.sql("""SELECT COUNT(*) AS txns, SUM(t.amount_minor) AS amount_minor, COUNT(DISTINCT t.card_token) AS cards,
                  COUNT(DISTINCT t.merchant_id) AS merchants, AVG(t.fraud_score) AS avg_fraud_score,
                  SUM(CASE WHEN t.model_flagged THEN 1 ELSE 0 END) AS model_flagged, MIN(t.txn_ts) AS first_ts, MAX(t.txn_ts) AS last_ts
                FROM {transactions} t WHERE t.txn_ts >= CAST(:start AS TIMESTAMP) AND t.sender_id IN (:g)""",
                             {"start": p["start"], "g": g})
        top = await ctx.sql("""SELECT t.card_token, COUNT(DISTINCT t.sender_id) AS senders, COUNT(*) AS txns FROM {transactions} t
                WHERE t.txn_ts >= CAST(:start AS TIMESTAMP) AND t.sender_id IN (:g) AND t.network <> 'bank_rail'
                GROUP BY 1 HAVING COUNT(DISTINCT t.sender_id) >= 2 ORDER BY senders DESC, 1""", {"start": p["start"], "g": g})
        mer = await ctx.sql("""SELECT t.merchant_id, COUNT(*) AS txns, SUM(t.amount_minor) AS amount_minor FROM {transactions} t
                WHERE t.txn_ts >= CAST(:start AS TIMESTAMP) AND t.sender_id IN (:g) GROUP BY 1 ORDER BY txns DESC, 1 LIMIT 5""",
                            {"start": p["start"], "g": g})
        r = rows[0]
        out.append({"senders": g, "sender_count": len(g), "shared_cards": [x["card_token"] for x in top],
                    "txns": r["txns"], "amount_usd": _r((r["amount_minor"] or 0) / 100, 2), "cards_used": r["cards"],
                    "merchants": [{**m, "amount_usd": _r(m["amount_minor"] / 100, 2)} for m in mer],
                    "avg_fraud_score": _r(r["avg_fraud_score"]), "model_flagged_txns": r["model_flagged"],
                    "first_ts": r["first_ts"], "last_ts": r["last_ts"]})
    return {"window_days": a["days"], "rule": {"min_shared_cards": a["min_shared_cards"], "min_senders": a["min_senders"]},
            "linked_sender_pairs": len(pairs), "rings": out, "ring_count": len(rings)}


@tool("incident_blast_radius", "What an operational incident touched: the processor it was recorded on, the merchants, "
      "senders and transactions routed through that processor during the incident, how many failed with system error "
      "(96) versus the same hours one day earlier, and which top-10 clients were affected. Use it for 'what did incident X "
      "affect' or 'who was hit by the last outage'.",
      {"incident_id": {"type": "string", "pattern": r"^(INC-\d{3,6}|latest)$",
                       "description": "Incident id such as INC-2041, or 'latest' for the most recent incident"}, "limit": LIMIT},
      tables=("system_incidents", "transactions", "merchants"), example={"incident_id": "latest", "limit": 5})
async def incident_blast_radius(ctx: ToolContext, a: dict) -> dict:
    if a["incident_id"] == "latest":
        inc = await ctx.sql("SELECT * FROM {system_incidents} WHERE start_ts <= CAST(:anchor AS TIMESTAMP) ORDER BY start_ts DESC LIMIT 1",
                            {"anchor": ctx.anchor.strftime("%Y-%m-%d %H:%M:%S")})
    else:
        inc = await ctx.sql("SELECT * FROM {system_incidents} WHERE incident_id = :i", {"i": a["incident_id"]})
    if not inc:
        known = await ctx.sql("SELECT incident_id FROM {system_incidents} ORDER BY start_ts DESC LIMIT 5", {})
        return {"incident_id": a["incident_id"], "found": False,
                "note": "No such incident. Most recent: " + ", ".join(r["incident_id"] for r in known)}
    i = inc[0]
    lo, hi = _ts(i["start_ts"]), _ts(i["end_ts"])
    f = lambda d: d.strftime("%Y-%m-%d %H:%M:%S")  # noqa: E731
    span = {"lo": f(lo), "hi": f(hi), "blo": f(lo - timedelta(days=1)), "bhi": f(hi - timedelta(days=1)), "p": i["processor_id"]}
    agg = """SELECT COUNT(*) AS txns, COUNT(DISTINCT t.merchant_id) AS merchants, COUNT(DISTINCT t.sender_id) AS senders,
               SUM(CASE WHEN t.decline_code = '96' THEN 1 ELSE 0 END) AS declines_96,
               SUM(CASE WHEN t.decline_code = '96' THEN t.amount_minor ELSE 0 END) AS declined_96_minor
             FROM {transactions} t WHERE t.processor_id = :p AND t.txn_ts >= CAST(:%s AS TIMESTAMP) AND t.txn_ts < CAST(:%s AS TIMESTAMP)"""
    cur = (await ctx.sql(agg % ("lo", "hi"), {k: span[k] for k in ("lo", "hi", "p")}))[0]
    base = (await ctx.sql(agg % ("blo", "bhi"), {k: span[k] for k in ("blo", "bhi", "p")}))[0]
    span = {k: span[k] for k in ("lo", "hi", "p")}
    mer = await ctx.sql(f"""SELECT t.merchant_id, m.merchant_name, m.client_tier, COUNT(*) AS txns,
               SUM(CASE WHEN t.decline_code = '96' THEN 1 ELSE 0 END) AS declines_96,
               SUM(CASE WHEN t.decline_code = '96' THEN t.amount_minor ELSE 0 END) AS declined_96_minor
             FROM {{transactions}} t JOIN {{merchants}} m ON m.merchant_id = t.merchant_id
             WHERE t.processor_id = :p AND t.txn_ts >= CAST(:lo AS TIMESTAMP) AND t.txn_ts < CAST(:hi AS TIMESTAMP)
             GROUP BY 1, 2, 3 ORDER BY declines_96 DESC, txns DESC, 1 LIMIT {int(a['limit'])}""", span)
    top10 = await ctx.sql("""SELECT COUNT(DISTINCT t.merchant_id) AS n FROM {transactions} t JOIN {merchants} m ON m.merchant_id = t.merchant_id
             WHERE m.client_tier = 'top10' AND t.processor_id = :p AND t.decline_code = '96'
               AND t.txn_ts >= CAST(:lo AS TIMESTAMP) AND t.txn_ts < CAST(:hi AS TIMESTAMP)""", span)
    f = lambda r: {**r, "declined_96_usd": _r((r["declined_96_minor"] or 0) / 100, 2)}  # noqa: E731
    return {"incident": {k: i[k] for k in ("incident_id", "processor_id", "incident_type", "severity", "summary", "start_ts", "end_ts", "status")},
            "found": True, "during": f(cur), "same_hours_day_before": f(base),
            "top10_clients_with_96_declines": top10[0]["n"], "most_affected_merchants": [f(r) for r in mer]}
