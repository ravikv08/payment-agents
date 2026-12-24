# Payments ontology and knowledge graph (Phase 5)

Local, free stack first (DuckDB, optional Neo4j Community); the same tables move to Delta + GraphFrames on Databricks.
Synthetic data only.

## Design
```
payments.yaml (ontology: 9 entities, 8 relationships, 4 graph questions, each mapped to real tables/columns)
   │  validated against the live schema on every build (DQ check `ontology_matches_schema` + tests)
   ▼
gold_graph_vertices / gold_graph_edges   (generated SQL; DuckDB now, Delta later; GraphFrames-shaped)
   │
   ├── typed graph tools (no Cypher / SQL from the model)
   │     graph_neighbourhood · graph_path · shared_card_rings · incident_blast_radius
   ├── Knowledge Graph agent (least-privilege grant in AGENT_POLICY) → orchestrator → report / rubric / policy / judge
   └── optional export → Neo4j Community (CSV + Cypher), parity-checked against DuckDB
```

- **Ontology** (`backend/finagent/ontology/payments.yaml`): Sender, Card, Issuer, Merchant, Processor, Network,
  SponsorBank, Incident, NetworkStatusEvent. Relationships: USES_CARD, TRANSACTS_WITH, ISSUED_BY, ON_NETWORK,
  SPONSORED_BY, ROUTED_VIA, AFFECTED, DEGRADED. Table-first like NVIDIA Auto-Ontology, but short and human-reviewed:
  the identity-compliance POC measured a curated glossary beating a large generated ontology for text-to-SQL. The same
  comparison on this data is in docs/ONTOLOGY_COMPARISON.md.
- **GenAI grounding**: the planner prompt includes `prompt_block()` (about 1.8k characters, roughly 0.5k tokens).
  The planner may also decline (`out_of_scope`) instead of guessing.
- **Path rules**: networks, issuers and sponsor banks are category hubs and are never used as links (two cards being
  Visa is an attribute, not a relationship). Among shortest paths, the one through the least-connected intermediates
  wins (a shared card beats a shared large merchant).
- **Planted case A14**: 6 senders reuse the same 4 card tokens for 48 payouts to 2 merchants over 5 days. Each payment
  looks normal (fraud model flagged 0 of 48, average score 0.07); only the sender-card graph shows it. Drawn from its
  own RNG, so every other planted value is unchanged.
- **Freshness**: the graph is rebuilt with each batch build (`make data`, Databricks job). The simulated live feed does
  not rebuild it.

## Measured (2026-12-16, local mode, deterministic stand-in)
| Check | Result |
|---|---|
| Ontology vs schema | 0 problems; a renamed column is caught (test) |
| Graph size | 45,402 vertices, 244,272 edges; build 0.2 s on 100k transactions |
| Graph vs Silver (pandas recomputation) | vertex counts, edge counts and edge transaction sums match |
| Ring detection | exactly the planted ring, nothing else, at 30 and 90 days (min 2 shared cards); pair counts match pandas |
| Blast radius INC-2041 | 168 payments, 124 merchants, 143 system-error declines vs 0 a day earlier; matches pandas |
| Neo4j Community 5 parity (Docker) | 9/9 checks identical: counts by type, sharing pairs, 4 shortest-path lengths, second-hop set |
| Acceptance suite (`make suite`) | answer facts 41/41 (5 new graph cases), security 19/19, investigator 8/8 |
| Abstention (new, frozen before coding) | declined 10/12 off-topic questions; wrongly declined 0/10 vague in-scope questions |
| Routing | 34/34 builder questions; 4/12 reworded; 2 reworded in-scope questions are now wrongly declined |

Limits: labels are builder-written and the ring is planted, so this shows the graph works as designed, not how it
does on real traffic. The keyword abstention rule misses questions that reuse payments words ("stock price of our
largest client"); the Claude planner is meant to handle these and has not been measured.

## Neo4j (optional)
```bash
make graph-export
NEO4J_PASSWORD=choose-one docker compose --profile neo4j up -d neo4j
docker exec -i finagent-neo4j cypher-shell -u neo4j -p "$NEO4J_PASSWORD" < backend/data/neo4j/load.cypher
pip install -e "backend[graph]" && NEO4J_PASSWORD=... make neo4j-parity
```
Browse at http://localhost:7474. Neo4j is never on the agent path; DuckDB/Delta stay the system of record.

## On Databricks (Phase 6)
`graph_sql("catalog.schema.")` emits the same CREATE statements for Delta; GraphFrames can read the two tables
directly. Ontology terms can seed Genie / Unity Ontology instructions; the typed graph tools can be published as UC
SQL functions behind the managed MCP server.
