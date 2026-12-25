"""Turn an Auto Ontology YAML export into finagent/ontology/nvidia_auto.json (sanitized, compact, with provenance).

    python scripts/auto_ontology/import_model.py export.yaml --commit <auto-ontology git sha> --model databricks-gpt-oss-120b"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from finagent.ontology.nvidia import PATH, compact  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("export")
    ap.add_argument("--commit", required=True)
    ap.add_argument("--model", required=True)
    a = ap.parse_args()
    body = compact(yaml.safe_load(Path(a.export).read_text()))
    prov = {"tool": "NVIDIA Auto Ontology", "source": "https://github.com/NVIDIA/auto-ontology", "commit": a.commit,
            "chat_model": a.model, "generated": date.today().isoformat(), "human_reviewed": False,
            "input": "19 synthetic business tables, no declared keys or comments, no ground-truth labels"}
    PATH.write_text(json.dumps({"provenance": prov} | body, indent=1, ensure_ascii=False) + "\n")
    print(f"{len(body['terms'])} terms, {sum(len(t['attributes']) for t in body['terms'])} column meanings, "
          f"{len(body['joins'])} joins, {len(body['sql_attributes'])} derived; injection text removed: {body['sanitized']}")


if __name__ == "__main__":
    main()
