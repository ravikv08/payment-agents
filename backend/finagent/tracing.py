"""MLflow tracing helpers. No-ops cleanly when MLflow is absent or tracing is disabled.

On Databricks set MLFLOW_TRACKING_URI=databricks and MLFLOW_EXPERIMENT_NAME=/Shared/finagent-poc; traces then
land in the workspace experiment (and can be synced to a Unity Catalog table for SQL analysis).
"""
from __future__ import annotations

import contextlib
import os
from typing import Any, Iterator

from finagent.config import SETTINGS

_ready = False
_mlflow = None


def init() -> None:
    global _ready, _mlflow
    if _ready or not SETTINGS.tracing:
        return
    try:
        os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")
        os.environ.setdefault("MLFLOW_DISABLE_TELEMETRY", "true")
        import mlflow

        mlflow.set_experiment(SETTINGS.mlflow_experiment)
        if SETTINGS.resolved_llm == "anthropic":
            mlflow.anthropic.autolog()  # captures every Claude call as an LLM span, incl. tokens
        _mlflow = mlflow
    except Exception:  # noqa: BLE001 - tracing must never break the request path
        _mlflow = None
    _ready = True


class _NullSpan:
    def set_inputs(self, *_: Any) -> None: ...
    def set_outputs(self, *_: Any) -> None: ...
    def set_attributes(self, *_: Any) -> None: ...
    def set_attribute(self, *_: Any) -> None: ...


@contextlib.contextmanager
def span(name: str, span_type: str = "UNKNOWN", inputs: Any = None, **attrs: Any) -> Iterator[Any]:
    init()
    if _mlflow is None:
        yield _NullSpan()
        return
    with _mlflow.start_span(name=name, span_type=span_type) as s:
        if inputs is not None:
            s.set_inputs(inputs)
        if attrs:
            s.set_attributes(attrs)
        yield s


def last_trace_id() -> str | None:
    if _mlflow is None:
        return None
    try:
        return _mlflow.get_last_active_trace_id()
    except Exception:  # noqa: BLE001
        return None
