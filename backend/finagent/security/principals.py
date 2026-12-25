"""One Databricks service principal per agent: naming, the grant plan derived from AGENT_POLICY, and credentials.

`grant_plan()` is the single source for both databricks/sql/grants.sql (readable) and
scripts/provision_identities.py (applied through the Unity Catalog API), so the two cannot drift.

Unity Catalog identifies a service principal by its application id, not its display name. The rendered SQL shows the
display name for readability; the provisioner resolves it to the application id.
"""
from __future__ import annotations

import atexit
import os
import threading
from typing import Any

from finagent.security.gateway import AGENT_POLICY, tables_for

APP_PRINCIPAL = "finagent-app-sp"
APP_TABLES = ("agent_runs", "agent_findings", "evaluation_results", "agent_audit")
APP_PRIVILEGES = ("MODIFY", "SELECT")
# The Genie lane runs model-written SQL, so its principal can read only these aggregates and the merchant list.
GENIE_PRINCIPAL = "finagent-genie-sp"
GENIE_TABLES = ("gold_auth_latency_hourly", "gold_chargeback_daily", "gold_settlement_daily", "gold_txn_hourly", "merchants")
SECRET_TTL_SECONDS = 3600


def principal_name(agent: str) -> str:
    return f"finagent-{agent.replace('_', '-')}-sp"


def grant_plan() -> dict[str, dict[str, tuple[str, ...]]]:
    """principal display name -> table -> privileges. An agent with no tables gets an empty plan (and no schema access)."""
    plan: dict[str, dict[str, tuple[str, ...]]] = {
        principal_name(a): {t: ("SELECT",) for t in tables_for(a)} for a in AGENT_POLICY}
    plan[GENIE_PRINCIPAL] = {t: ("SELECT",) for t in GENIE_TABLES}
    plan[APP_PRINCIPAL] = {t: APP_PRIVILEGES for t in APP_TABLES}
    return plan


_LIVE: list[AgentCredentials] = []


def revoke_all() -> None:
    """Delete every minted secret. The web server calls this on shutdown, because a stop signal skips atexit."""
    for c in _LIVE:
        c.revoke()


atexit.register(revoke_all)


class AgentCredentials:
    """OAuth (M2M) SDK config per agent, so each agent's queries reach Unity Catalog as its own service principal.

    Credentials come from FINAGENT_SP_<AGENT>_CLIENT_ID / _CLIENT_SECRET (a secret scope in production). With
    FINAGENT_SP_MINT=1, an operator identity mints a one-hour secret instead; it is held in memory only and revoked at
    exit. There is no fallback to the operator's own identity: an agent without a principal gets PermissionError.
    """

    def __init__(self, host: str, operator: Any = None, mint: bool | None = None):
        self._host, self._operator = host, operator
        self._mint = os.environ.get("FINAGENT_SP_MINT") == "1" if mint is None else mint
        self._lock = threading.Lock()
        self._ids: dict[str, tuple[int, str]] | None = None
        self._cfg: dict[str, Any] = {}
        self._minted: list[tuple[int, str]] = []
        _LIVE.append(self)

    def config(self, agent: str) -> Any:
        if agent not in AGENT_POLICY:
            raise PermissionError(f"no service principal for agent '{agent}'")
        return self.principal_config(agent, principal_name(agent))

    def principal_config(self, key: str, principal: str) -> Any:
        with self._lock:
            if key not in self._cfg:
                self._cfg[key] = self._build(*self._credentials(key, principal))
            return self._cfg[key]

    def _build(self, client_id: str, client_secret: str) -> Any:
        from databricks.sdk.core import Config

        return Config(host=self._host, client_id=client_id, client_secret=client_secret, auth_type="oauth-m2m")

    def _credentials(self, agent: str, principal: str) -> tuple[str, str]:
        key = f"FINAGENT_SP_{agent.upper()}"
        cid, secret = os.environ.get(f"{key}_CLIENT_ID"), os.environ.get(f"{key}_CLIENT_SECRET")
        if cid and secret:
            return cid, secret
        if not self._mint:
            raise PermissionError(f"no service principal credentials for '{agent}': set {key}_CLIENT_ID and "
                                  f"{key}_CLIENT_SECRET, or FINAGENT_SP_MINT=1 with an operator identity")
        return self._mint_secret(principal)

    def _mint_secret(self, name: str) -> tuple[str, str]:
        if self._operator is None:
            from databricks.sdk import WorkspaceClient

            self._operator = WorkspaceClient()
        if self._ids is None:
            self._ids = {s.display_name: (int(s.id), s.application_id) for s in self._operator.service_principals.list()}
        if name not in self._ids:
            raise PermissionError(f"service principal '{name}' does not exist: run scripts/provision_identities.py --apply")
        sp_id, app_id = self._ids[name]
        made = self._operator.service_principal_secrets_proxy.create(sp_id, lifetime=f"{SECRET_TTL_SECONDS}s")
        self._minted.append((sp_id, made.id))
        return app_id, made.secret

    def revoke(self) -> None:
        """Delete every secret this process minted. A failure is harmless: the secret expires within the hour."""
        while self._minted:
            sp_id, secret_id = self._minted.pop()
            try:
                self._operator.service_principal_secrets_proxy.delete(sp_id, secret_id)
            except Exception:  # noqa: BLE001
                pass
