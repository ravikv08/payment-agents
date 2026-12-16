# Databricks notebook source
# Task 1 of the foundation job: generate seeded synthetic data and land it as BRONZE Delta tables
# (raw JSON payload + ingest metadata, append-only, includes the simulated duplicate and late deliveries).
# SYNTHETIC ONLY: a hypothetical client modelled on a push-to-card / A2A / card-issuing processor. No real data.
# Status: written against Databricks serverless jobs; NOT yet run on a workspace (no credentials provided yet).
import argparse
import json
import os
import sys

here = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
sys.path.insert(0, os.path.abspath(os.path.join(here, "..", "..", "backend")))

from pyspark.sql import SparkSession  # noqa: E402

from finagent.data.generate import generate  # noqa: E402
from finagent.data.medallion import SCHEMA, _bronze_frame  # noqa: E402

p = argparse.ArgumentParser()
p.add_argument("--catalog", default="finagent_poc")
p.add_argument("--schema", default="payments")
p.add_argument("--rows", type=int, default=100_000)  # 1M fine on serverless; 10M: run with a larger driver
p.add_argument("--seed", type=int, default=7)
args, _ = p.parse_known_args()

spark = SparkSession.builder.getOrCreate()
spark.sql(f"CREATE CATALOG IF NOT EXISTS {args.catalog}")
spark.sql(f"CREATE SCHEMA IF NOT EXISTS {args.catalog}.{args.schema} COMMENT 'FinAgent Intelligence: SYNTHETIC payments data'")
ns = f"{args.catalog}.{args.schema}."

raw = generate(args.rows, args.seed)
frames = {**raw.tables, "anomaly_labels": raw.anomalies}
assert set(frames) == set(SCHEMA), set(frames) ^ set(SCHEMA)
for name, df in frames.items():
    b = _bronze_frame(name, df, raw)
    (spark.createDataFrame(b).write.mode("overwrite").option("overwriteSchema", "true").saveAsTable(f"{ns}bronze_{name}"))
    spark.sql(f"COMMENT ON TABLE {ns}bronze_{name} IS 'SYNTHETIC bronze landing for {name}: raw JSON payload + ingest metadata'")
    print(f"{ns}bronze_{name}", len(b))

# ground truth is eval-only; it is written to a table no agent principal is granted
gt = spark.createDataFrame([(k, json.dumps(v, default=str)) for k, v in raw.ground_truth.items()], "key STRING, value STRING")
gt.write.mode("overwrite").saveAsTable(f"{ns}eval_ground_truth")
print(json.dumps(raw.ground_truth, indent=2, default=str))
