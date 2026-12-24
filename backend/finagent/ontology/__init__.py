"""Payments ontology (payments.yaml) and the knowledge graph built from it.

- `ONTOLOGY`: the parsed YAML (entities -> source table/key/label, relationships -> SQL, questions -> tools).
- `validate(con)`: every mapped table/column exists and every relationship joins two declared entities.
- `graph_sql(ns)`: CREATE statements for gold_graph_vertices / gold_graph_edges, generated from the ontology. Plain
  SQL that runs on DuckDB and Databricks SQL alike (same shape as a GraphFrames vertex/edge pair).
- `prompt_block()`: the compact text the planner sees (token cost is measured in the tests).
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

PATH = Path(__file__).with_name("payments.yaml")
ONTOLOGY: dict = yaml.safe_load(PATH.read_text())
ENTITIES: dict[str, dict] = ONTOLOGY["entities"]
RELATIONSHIPS: list[dict] = ONTOLOGY["relationships"]
GRAPH_TABLES = ("gold_graph_vertices", "gold_graph_edges")
_ALIAS = re.compile(r"(?i)\s+AS\s+\w+$")
_FROM = re.compile(r"\b(FROM|JOIN)\s+([a-z_]+)\b")


def vertex_prefix(entity: str) -> str:
    return entity.lower()


def _ns(sql: str, ns: str) -> str:
    return _FROM.sub(lambda m: f"{m.group(1)} {ns}{m.group(2)}", sql) if ns else sql


def source_tables() -> set[str]:
    out = {e["source"]["table"] for e in ENTITIES.values()}
    for r in RELATIONSHIPS:
        out |= {m.group(2) for m in _FROM.finditer(r["sql"])}
    return out


def graph_sql(ns: str = "") -> list[str]:
    verts = []
    for name, e in ENTITIES.items():
        s = e["source"]
        label = s.get("label", s["key"])
        verts.append(f"SELECT DISTINCT '{vertex_prefix(name)}:' || CAST({s['key']} AS VARCHAR) AS vertex_id, "
                     f"'{name}' AS vertex_type, CAST({s['key']} AS VARCHAR) AS entity_id, "
                     f"CAST({label} AS VARCHAR) AS label FROM {ns}{s['table']} WHERE {s['key']} IS NOT NULL")
    edges = [f"SELECT src, dst, '{r['name']}' AS relationship, CAST(txns AS BIGINT) AS txns, "
             f"CAST(amount_minor AS BIGINT) AS amount_minor, CAST(first_ts AS TIMESTAMP) AS first_ts, "
             f"CAST(last_ts AS TIMESTAMP) AS last_ts FROM ({_ns(_cols(r['sql']), ns)}) x" for r in RELATIONSHIPS]
    return [f"CREATE OR REPLACE TABLE {ns}gold_graph_edges AS {' UNION ALL '.join(edges)}",
            f"CREATE OR REPLACE TABLE {ns}gold_graph_vertices AS SELECT v.vertex_id, v.vertex_type, v.entity_id, v.label, "
            f"CAST(COALESCE(d.degree, 0) AS BIGINT) AS degree FROM (SELECT vertex_id, MIN(vertex_type) AS vertex_type, "
            f"MIN(entity_id) AS entity_id, MIN(label) AS label FROM ({' UNION ALL '.join(verts)}) u GROUP BY vertex_id) v "
            f"LEFT JOIN (SELECT id, COUNT(*) AS degree FROM (SELECT src AS id FROM {ns}gold_graph_edges UNION ALL "
            f"SELECT dst FROM {ns}gold_graph_edges) z GROUP BY id) d ON d.id = v.vertex_id"]


def _cols(sql: str) -> str:
    """Alias the six positional output columns so every relationship query has the same shape."""
    head, rest = re.split(r"\bFROM\b", sql, maxsplit=1)
    cols = _split_top(head.strip()[len("SELECT"):])
    if len(cols) != 6:
        raise ValueError(f"relationship SQL must select 6 columns, got {len(cols)}: {sql[:80]}")
    names = ["src", "dst", "txns", "amount_minor", "first_ts", "last_ts"]
    return "SELECT " + ", ".join(f"{_ALIAS.sub('', c.strip())} AS {n}" for c, n in zip(cols, names)) + " FROM" + rest


def _split_top(s: str) -> list[str]:
    out, depth, cur = [], 0, ""
    for ch in s:
        depth += ch == "("
        depth -= ch == ")"
        if ch == "," and depth == 0:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    return out + [cur]


def validate(con) -> list[str]:
    """Problems between the ontology and the live schema (empty list = consistent)."""
    problems = []
    cols = {}
    for t, c in con.execute("SELECT table_name, column_name FROM information_schema.columns").fetchall():
        cols.setdefault(t, set()).add(c)
    for name, e in ENTITIES.items():
        s = e["source"]
        if s["table"] not in cols:
            problems.append(f"{name}: table {s['table']} missing")
            continue
        expr = re.sub(r"'[^']*'", " ", s["key"] + " " + s.get("label", ""))
        for ref in re.findall(r"\b([a-z_][a-z0-9_]*)\b", expr):
            if ref not in cols[s["table"]]:
                problems.append(f"{name}: column {s['table']}.{ref} missing")
    for r in RELATIONSHIPS:
        for end in ("from", "to"):
            if r[end] not in ENTITIES:
                problems.append(f"{r['name']}: {end} entity {r[end]} not declared")
        for m in _FROM.finditer(r["sql"]):
            if m.group(2) not in cols:
                problems.append(f"{r['name']}: table {m.group(2)} missing")
        try:
            con.execute(f"SELECT * FROM ({_cols(r['sql'])}) LIMIT 0")
        except Exception as ex:  # noqa: BLE001 - report every broken mapping, not just the first
            problems.append(f"{r['name']}: {str(ex).splitlines()[0]}")
        pre = {vertex_prefix(r["from"]), vertex_prefix(r["to"])}
        lits = set(re.findall(r"'([a-z]+):'", r["sql"]))
        if lits != pre:
            problems.append(f"{r['name']}: vertex prefixes {sorted(lits)} != {sorted(pre)}")
    return problems


def prompt_block() -> str:
    """Compact ontology text for the planner: entities with synonyms, relationships, and graph questions."""
    lines = ["Payments ontology (synthetic data):"]
    for name, e in ENTITIES.items():
        lines.append(f"- {name}: {e['description']} Also called: {', '.join(e.get('synonyms', []))}.")
    lines.append("Relationships: " + "; ".join(f"{r['from']} -{r['name']}-> {r['to']}" for r in RELATIONSHIPS) + ".")
    lines.append("Graph questions: " + "; ".join(f"{q['intent']} ({q['tool']})" for q in ONTOLOGY["questions"]) + ".")
    return "\n".join(lines)


def planner_block(mode: str) -> str:
    """Ontology text for the planner: the curated one, or NVIDIA's generated one. The graph is always the curated one."""
    if mode == "curated":
        return prompt_block()
    if mode == "nvidia":
        from finagent.ontology import nvidia
        return nvidia.prompt_block("terms")
    raise ValueError(f"FINAGENT_ONTOLOGY must be curated or nvidia, not {mode!r}")
