# Databricks notebook source
# Task 2 of the foundation job: bronze -> silver -> gold with the SAME SQL the local DuckDB build runs
# (backend/finagent/data/medallion.py + sql/gold.sql), then data-quality expectations and ops tables.
# Silver de-duplicates on the business key (idempotent re-delivery) and keeps ingested_at for lateness metrics.
# Status: NOT yet run on a workspace (no credentials provided yet). Fails the job if any DQ check fails.
import argparse
import os
import sys

here = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
sys.path.insert(0, os.path.abspath(os.path.join(here, "..", "..", "backend")))

from pyspark.sql import SparkSession  # noqa: E402

from finagent.data.medallion import DQ_CHECKS, OBSERVATIONS, OPS_DDL, SCHEMA, gold_sql, silver_sql  # noqa: E402

p = argparse.ArgumentParser()
p.add_argument("--catalog", default="finagent_poc")
p.add_argument("--schema", default="payments")
args, _ = p.parse_known_args()
spark = SparkSession.builder.getOrCreate()
ns = f"{args.catalog}.{args.schema}."

for table in SCHEMA:
    spark.sql(silver_sql(table, ns))
    spark.sql(f"COMMENT ON TABLE {ns}{table} IS 'SYNTHETIC silver {table}: typed, de-duplicated, conformed'")
for stmt in gold_sql(ns):
    spark.sql(stmt)
for stmt in OPS_DDL:
    spark.sql(stmt.format(ns=ns))
spark.sql(f"""CREATE TABLE IF NOT EXISTS {ns}agent_audit (ts DOUBLE, event STRING, run_id STRING, agent STRING,
  payload STRING, prev STRING, hash STRING) COMMENT 'Append-only, hash-chained audit trail of agent tool calls'""")
spark.sql(f"ALTER TABLE {ns}agent_audit SET TBLPROPERTIES ('delta.appendOnly' = 'true')")

results = []
for name, q in DQ_CHECKS:
    v = spark.sql(q.format(ns=ns)).collect()[0][0]
    results.append((name, int(v), int(v) == 0))
spark.createDataFrame(results, "check STRING, violations BIGINT, passed BOOLEAN").write.mode("overwrite").saveAsTable(f"{ns}dq_results")
for name, q in OBSERVATIONS:
    print(name, spark.sql(q.format(ns=ns)).collect()[0][0])
failed = [r for r in results if not r[2]]
print(results)
if failed:
    raise RuntimeError(f"data-quality checks failed: {failed}")
