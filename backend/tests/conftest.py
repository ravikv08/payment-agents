"""Build the local synthetic database once if it is missing (fresh clone), so tests are self-contained."""
from __future__ import annotations

import os

os.environ.setdefault("FINAGENT_LLM", "standin")
os.environ.setdefault("FINAGENT_TRACING", "0")
os.environ.setdefault("MLFLOW_DISABLE_TELEMETRY", "true")

from pathlib import Path  # noqa: E402

from finagent.config import SETTINGS  # noqa: E402

if not Path(SETTINGS.local_db_path).exists() or not (Path(SETTINGS.local_db_path).parent / "ground_truth.json").exists():
    from finagent.data.generate import generate
    from finagent.data.medallion import build_local
    build_local(generate(100_000, 7), SETTINGS.local_db_path)
