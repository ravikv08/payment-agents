"""Runtime configuration. Everything is env-driven so the same code runs locally and as a Databricks App."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def anthropic_key() -> str:
    """FinAgent's own variable first: hosted coding sessions keep ANTHROPIC_API_KEY for themselves and do not pass it on."""
    return _env("FINAGENT_ANTHROPIC_API_KEY") or _env("ANTHROPIC_API_KEY")


@dataclass(frozen=True)
class Settings:
    # ---- data plane -------------------------------------------------------
    data_backend: str = field(default_factory=lambda: _env("FINAGENT_DATA_BACKEND", "local"))  # local | databricks
    local_db_path: str = field(default_factory=lambda: _env("FINAGENT_LOCAL_DB", str(ROOT / "data" / "finagent.duckdb")))
    uc_catalog: str = field(default_factory=lambda: _env("FINAGENT_CATALOG", "finagent_poc"))
    uc_schema: str = field(default_factory=lambda: _env("FINAGENT_SCHEMA", "payments"))
    databricks_host: str = field(default_factory=lambda: _env("DATABRICKS_HOST"))
    databricks_http_path: str = field(default_factory=lambda: _env("DATABRICKS_WAREHOUSE_HTTP_PATH") or (
        f"/sql/1.0/warehouses/{_env('DATABRICKS_WAREHOUSE_ID')}" if _env("DATABRICKS_WAREHOUSE_ID") else ""))

    # shared = every agent queries as the app identity; service_principal = each agent queries as its own principal
    agent_identity: str = field(default_factory=lambda: _env("FINAGENT_AGENT_IDENTITY", "shared"))

    # ---- model plane ------------------------------------------------------
    llm_provider: str = field(default_factory=lambda: _env("FINAGENT_LLM", "auto"))  # auto | anthropic | standin
    ontology: str = field(default_factory=lambda: _env("FINAGENT_ONTOLOGY", "curated"))  # curated | nvidia (planner context only)
    orchestrator: str = field(default_factory=lambda: _env("FINAGENT_ORCHESTRATOR", "custom"))  # custom | langgraph
    orchestrator_model: str = field(default_factory=lambda: _env("FINAGENT_ORCHESTRATOR_MODEL", "claude-opus-5-5"))
    worker_model: str = field(default_factory=lambda: _env("FINAGENT_WORKER_MODEL", "claude-opus-5-5"))
    judge_model: str = field(default_factory=lambda: _env("FINAGENT_JUDGE_MODEL", "claude-opus-5-5"))
    worker_effort: str = field(default_factory=lambda: _env("FINAGENT_WORKER_EFFORT", "medium"))

    # ---- security plane ---------------------------------------------------
    token_secret: str = field(default_factory=lambda: _env("FINAGENT_TOKEN_SECRET", "dev-only-rotate-me"))
    token_ttl_seconds: int = field(default_factory=lambda: int(_env("FINAGENT_TOKEN_TTL", "300")))
    audit_log_path: str = field(default_factory=lambda: _env("FINAGENT_AUDIT_LOG", str(ROOT / "data" / "audit.jsonl")))
    max_tool_calls_per_agent: int = field(default_factory=lambda: int(_env("FINAGENT_MAX_TOOL_CALLS", "10")))
    max_rows_per_tool: int = 200
    # Cap on one tool result in the model's context (~4k tokens at 4 characters per token)
    max_tool_result_chars: int = field(default_factory=lambda: int(_env("FINAGENT_MAX_TOOL_RESULT_CHARS", "16000")))
    # Simulated warehouse round-trip added to every tool call (latency experiments only; 0 = off, reported when on)
    slow_scan_seconds: float = field(default_factory=lambda: float(_env("FINAGENT_SLOW_SCAN_SECONDS", "0")))  # async-tool demo: a pretend long job
    sim_tool_latency_ms: int = field(default_factory=lambda: int(_env("FINAGENT_SIM_TOOL_LATENCY_MS", "0")))

    # Who the user is. local = one fixed user, identity headers ignored. proxy = the signed-in user from the platform's
    # X-Forwarded-Email header; safe only where every request passes through that proxy (Databricks Apps).
    # demo = a public link: every browser is its own anonymous visitor, nobody is an operator, and only synthetic data and
    # the stand-in are allowed.
    auth: str = field(default_factory=lambda: _env("FINAGENT_AUTH", "local"))
    operators: str = field(default_factory=lambda: _env("FINAGENT_OPERATORS"))  # comma-separated emails; proxy mode only
    # ---- capacity ---------------------------------------------------------
    max_runs: int = field(default_factory=lambda: int(_env("FINAGENT_MAX_RUNS", "16")))  # agent runs at once, per server process
    max_runs_per_user: int = field(default_factory=lambda: int(_env("FINAGENT_MAX_RUNS_PER_USER", "4")))
    # public demo only, per visitor address and per server process
    demo_runs_per_minute: int = field(default_factory=lambda: int(_env("FINAGENT_DEMO_RUNS_PER_MINUTE", "10")))
    demo_requests_per_minute: int = field(default_factory=lambda: int(_env("FINAGENT_DEMO_REQUESTS_PER_MINUTE", "300")))
    run_timeout_s: float = field(default_factory=lambda: float(_env("FINAGENT_RUN_TIMEOUT_S", "300")))

    # ---- observability ----------------------------------------------------
    mlflow_experiment: str = field(default_factory=lambda: _env("MLFLOW_EXPERIMENT_NAME", "finagent-poc"))
    tracing: bool = field(default_factory=lambda: _env("FINAGENT_TRACING", "1") == "1")

    def table(self, name: str) -> str:
        if self.data_backend == "databricks":
            return f"{self.uc_catalog}.{self.uc_schema}.{name}"
        return name

    @property
    def resolved_llm(self) -> str:
        if self.llm_provider != "auto":
            return self.llm_provider
        if anthropic_key() or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
            return "anthropic"
        return "standin"


    def check_production_safety(self) -> None:
        """Refuse to start against a real workspace with development secrets."""
        if self.data_backend == "databricks" and self.token_secret == "dev-only-rotate-me":
            raise RuntimeError("FINAGENT_TOKEN_SECRET must be set from a secret scope when FINAGENT_DATA_BACKEND=databricks")
        if self.auth not in ("local", "proxy", "demo"):
            raise RuntimeError(f"FINAGENT_AUTH must be local, proxy or demo, not {self.auth!r}")
        if os.environ.get("VERCEL") and self.auth != "demo":
            raise RuntimeError("FINAGENT_AUTH must be demo on a public host, or every visitor would be an operator")
        if self.auth == "demo" and (self.data_backend != "local" or self.resolved_llm != "standin" or _env("FINAGENT_GENIE_SPACE_ID")):
            raise RuntimeError("A public demo runs on local synthetic data and the stand-in only: strangers must not reach a "
                               "warehouse, a Genie space or a billed model")
        if os.environ.get("DATABRICKS_APP_NAME") and self.auth != "proxy":
            raise RuntimeError("FINAGENT_AUTH must be proxy on Databricks Apps, or every visitor would share one identity")


SETTINGS = Settings()
