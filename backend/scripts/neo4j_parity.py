"""Check that Neo4j Community and DuckDB give the same graph answers (Phase 5e).

    docker compose --profile neo4j up -d neo4j        # loads nothing yet
    python -m finagent.ontology.neo4j_export --out data/neo4j
    docker exec -i finagent-neo4j cypher-shell -u neo4j -p "$NEO4J_PASSWORD" < data/neo4j/load.cypher
    NEO4J_PASSWORD=... python scripts/neo4j_parity.py

Compares: vertex/edge counts per type, sender pairs sharing >= 2 cards (all time), shortest-path lengths with category
hubs excluded, and the second-hop linked senders. Writes data/neo4j_parity.json. Exit code 1 on any mismatch.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import datetime
from pathlib import Path

import duckdb
from neo4j import GraphDatabase

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from finagent.config import SETTINGS  # noqa: E402
from finagent.data.store import get_store  # noqa: E402
from finagent.tools.registry import TOOLS, ToolContext  # noqa: E402

HUBS = "NOT n:Network AND NOT n:Issuer AND NOT n:SponsorBank"
PATHS = [("sender", "S99001", "sender", "S99004"), ("sender", "S07777", "incident", "INC-2041"),
         ("sender", "S99002", "merchant", "M0388"), ("card", "tok_19e642994e41b1f6", "processor", "PRC02")]


async def tool(name: str, args: dict) -> dict:
    gt = json.loads((Path(SETTINGS.local_db_path).parent / "ground_truth.json").read_text())
    t = TOOLS[name]
    return await t.fn(ToolContext(SETTINGS, get_store(), t.tables, {}, datetime.fromisoformat(gt["anchor"])), args)


def main() -> int:
    drv = GraphDatabase.driver(os.environ.get("NEO4J_URI", "bolt://localhost:7687"),
                               auth=("neo4j", os.environ["NEO4J_PASSWORD"]))
    con = duckdb.connect(SETTINGS.local_db_path, read_only=True)
    checks = []

    def check(name, duck, neo):
        checks.append({"check": name, "duckdb": duck, "neo4j": neo, "match": duck == neo})

    with drv.session() as s:
        check("vertices by type", dict(con.execute("SELECT vertex_type, COUNT(*) FROM gold_graph_vertices GROUP BY 1 ORDER BY 1").fetchall()),
              {r["t"]: r["n"] for r in s.run("MATCH (n:Entity) RETURN n.vertex_type AS t, count(*) AS n ORDER BY t")})
        check("edges by relationship", dict(con.execute("SELECT relationship, COUNT(*) FROM gold_graph_edges GROUP BY 1 ORDER BY 1").fetchall()),
              {r["t"]: r["n"] for r in s.run("MATCH ()-[r]->() RETURN type(r) AS t, count(*) AS n ORDER BY t")})
        duck_pairs = sorted(tuple(x) for x in con.execute("""SELECT a.src, b.src FROM gold_graph_edges a JOIN gold_graph_edges b
              ON a.dst = b.dst AND a.src < b.src WHERE a.relationship = 'USES_CARD' AND b.relationship = 'USES_CARD'
              GROUP BY 1, 2 HAVING COUNT(*) >= 2""").fetchall())
        neo_pairs = sorted((r["a"], r["b"]) for r in s.run(
            """MATCH (a:Sender)-[:USES_CARD]->(c:Card)<-[:USES_CARD]-(b:Sender) WHERE a.vertex_id < b.vertex_id
               WITH a, b, count(DISTINCT c) AS shared WHERE shared >= 2 RETURN a.vertex_id AS a, b.vertex_id AS b"""))
        check("sender pairs sharing >= 2 cards (all time)", len(duck_pairs), len(neo_pairs))
        check("same pairs", True, duck_pairs == neo_pairs)
        for ft, fi, tt, ti in PATHS:
            mine = asyncio.run(tool("graph_path", {"from_type": ft, "from_id": fi, "to_type": tt, "to_id": ti, "max_hops": 4}))
            rec = s.run(f"""MATCH (a:Entity {{vertex_id: $a}}), (b:Entity {{vertex_id: $b}})
                MATCH p = shortestPath((a)-[*..4]-(b)) WHERE all(n IN nodes(p)[1..-1] WHERE {HUBS})
                RETURN length(p) AS hops""", a=f"{ft}:{fi}", b=f"{tt}:{ti}").single()
            check(f"shortest path hops {fi} -> {ti}", mine.get("hops"), rec["hops"] if rec else None)
        mine = asyncio.run(tool("graph_neighbourhood", {"entity_type": "sender", "entity_id": "S99003", "hops": 2, "limit": 20}))
        neo = sorted(r["v"] for r in s.run(f"""MATCH (x:Entity {{vertex_id: 'sender:S99003'}})--(n)--(y:Sender)
            WHERE {HUBS} AND y <> x WITH y, count(DISTINCT n) AS shared WHERE shared >= 2 RETURN y.vertex_id AS v"""))
        check("second-hop senders linked to S99003", sorted(x["vertex_id"] for x in mine["linked_same_type"]), neo)
    drv.close()
    out = {"checked_at": datetime.now().isoformat(timespec="seconds"), "all_match": all(c["match"] for c in checks), "checks": checks}
    Path(SETTINGS.local_db_path).parent.joinpath("neo4j_parity.json").write_text(json.dumps(out, indent=2, default=str))
    for c in checks:
        print(("OK  " if c["match"] else "DIFF"), c["check"], "" if c["match"] else f"duckdb={c['duckdb']} neo4j={c['neo4j']}")
    return 0 if out["all_match"] else 1


if __name__ == "__main__":
    sys.exit(main())
