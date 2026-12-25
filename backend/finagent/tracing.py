"""MLflow tracing helpers. Tracing never breaks a request, but it never fails silently either: see status().

Local: traces go to mlflow.db, which needs full MLflow (pip install -e 'backend[tracing]'); the default mlflow-skinny can
only send traces to a server. Databricks: set MLFLOW_TRACKING_URI=databricks; the default
experiment is then /Shared/finagent-poc. Span data is uploaded to the workspace's storage host, so a network allowlist
needs that host (for example us-east-2.storage.cloud.databricks.com) as well as the workspace host.
"""
from __future__ import annotations

import contextlib
import importlib.util
import os
from typing import Any, Iterator

from finagent.config import SETTINGS

_ready = False
_mlflow = None
_error: str | None = None


def experiment_name(name: str, tracking_uri: str) -> str:
    """Databricks experiments are workspace paths; a bare name is placed under /Shared."""
    return f"/Shared/{name}" if tracking_uri.startswith("databricks") and not name.startswith("/") else name


def init() -> None:
    global _ready, _mlflow, _error
    if _ready or not SETTINGS.tracing:
        return
    try:
        os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")
        os.environ.setdefault("MLFLOW_DISABLE_TELEMETRY", "true")
        import mlflow

        if "MLFLOW_TRACKING_URI" not in os.environ and importlib.util.find_spec("sqlalchemy") is None:
            raise RuntimeError("local traces need full MLflow: pip install -e 'backend[tracing]', or set MLFLOW_TRACKING_URI")
        mlflow.set_experiment(experiment_name(SETTINGS.mlflow_experiment, mlflow.get_tracking_uri()))
        if SETTINGS.resolved_llm == "anthropic":
            mlflow.anthropic.autolog()  # captures every Claude call as an LLM span, incl. tokens
        _mlflow = mlflow
    except Exception as e:  # noqa: BLE001 - tracing must never break the request path
        _mlflow, _error = None, f"{type(e).__name__}: {str(e)[:200]}"
    _ready = True


def status() -> dict:
    """What /api/health reports: whether runs are traced, where to, and why not."""
    if not SETTINGS.tracing:
        return {"enabled": False, "reason": "FINAGENT_TRACING=0"}
    init()
    if _mlflow is None:
        return {"enabled": False, "reason": _error or "MLflow is not available"}
    uri = _mlflow.get_tracking_uri()
    return {"enabled": True, "destination": "databricks" if uri.startswith("databricks") else "local",
            "experiment": experiment_name(SETTINGS.mlflow_experiment, uri)}


def flush() -> None:
    """Block until queued traces are exported (scripts and shutdown; the request path never waits)."""
    if _mlflow is not None:
        with contextlib.suppress(Exception):
            _mlflow.flush_trace_async_logging()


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
        if s.parent_id is None:  # label the whole trace, so a stand-in run is never mistaken for a Claude run
            with contextlib.suppress(Exception):
                _mlflow.update_current_trace(tags={
                    "finagent.llm": SETTINGS.resolved_llm, "finagent.data_backend": SETTINGS.data_backend,
                    "finagent.agent_identity": SETTINGS.agent_identity, "finagent.data": "synthetic"})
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
