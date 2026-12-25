"""Copy the business tables from the local dataset into Postgres, as the source database for NVIDIA Auto Ontology.

    SOURCE_PG_DSN=postgresql://... python scripts/auto_ontology/load_source.py

Left out on purpose: anomaly_labels (the ground truth), agent and evaluation tables, bronze (raw copies) and gold (derived).
No keys or comments are declared, so Auto Ontology starts from the same names and values the warehouse has."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from finagent.config import SETTINGS  # noqa: E402

EXCLUDE = {"anomaly_labels", "dq_results", "evaluation_results"}
TYPES = {"DOUBLE": "double precision", "HUGEINT": "numeric", "TIMESTAMP_NS": "timestamp", "UTINYINT": "smallint",
         "TINYINT": "smallint", "TIMESTAMP_S": "timestamp", "TIMESTAMP_MS": "timestamp"}


def source_tables(con) -> list[str]:
    names = [r[0] for r in con.execute("SELECT table_name FROM duckdb_tables() ORDER BY 1").fetchall()]
    return [t for t in names if t not in EXCLUDE and not t.startswith(("bronze_", "gold_", "agent_"))]


def main() -> None:
    import psycopg  # only this command needs Postgres; compare.py and the tests use source_tables

    con = duckdb.connect(SETTINGS.local_db_path, read_only=True)
    with psycopg.connect(os.environ["SOURCE_PG_DSN"], autocommit=True) as pg, tempfile.TemporaryDirectory() as tmp:
        for t in source_tables(con):
            cols = [(r[0], TYPES.get(r[1], r[1])) for r in con.execute(f'DESCRIBE "{t}"').fetchall()]
            pg.execute(f'DROP TABLE IF EXISTS "{t}"')
            pg.execute(f'CREATE TABLE "{t}" (' + ", ".join(f'"{c}" {ty}' for c, ty in cols) + ")")
            path = Path(tmp) / f"{t}.csv"
            con.execute(f"""COPY "{t}" TO '{path}' (HEADER false)""")
            with path.open("rb") as f, pg.cursor() as cur, cur.copy(f'COPY "{t}" FROM STDIN (FORMAT csv)') as cp:
                while chunk := f.read(1 << 20):
                    cp.write(chunk)
            pg.execute(f'ANALYZE "{t}"')
            print(f"{t}: {pg.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]:,} rows, {len(cols)} columns")


if __name__ == "__main__":
    main()
