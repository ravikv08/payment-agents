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


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _hermetic_run_state(tmp_path):
    """Each test gets its own checkpoint/task store, so fixed run ids never collide across tests or sessions."""
    from finagent.runtime import checkpoints as cpmod
    from finagent.runtime.checkpoints import SQLiteCheckpointStore
    old = cpmod._store
    cpmod.set_checkpoints(SQLiteCheckpointStore(tmp_path / "cp.db"))
    yield
    cpmod.set_checkpoints(old)


@pytest.fixture
def settings():
    """Change frozen settings for one test: settings(auth="proxy", max_runs=2)."""
    old = {}

    def change(**kw):
        for k, v in kw.items():
            old.setdefault(k, getattr(SETTINGS, k))
            object.__setattr__(SETTINGS, k, v)
    yield change
    for k, v in old.items():
        object.__setattr__(SETTINGS, k, v)
