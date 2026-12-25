"""Per-agent service principals: the plan, the provisioner, and routing each agent's queries through its own identity."""
from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from finagent.data.store import PerAgentStore
from finagent.security.gateway import AGENT_POLICY, tables_for
from finagent.security.principals import GENIE_TABLES, AgentCredentials, grant_plan, principal_name

ROOT = Path(__file__).resolve().parents[1]
SENSITIVE = {"cards", "anomaly_labels", "eval_ground_truth"}


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeWorkspace:
    def __init__(self, tables):
        self.ids, self._tables, self.acl = {}, set(tables), {}

    def principals(self):
        return dict(self.ids)

    def create_principal(self, name):
        self.ids[name] = f"app-{len(self.ids)}"
        return self.ids[name]

    def tables(self, catalog, schema):
        return self._tables

    def grants(self, kind, name):
        return {p: set(v) for p, v in self.acl.get((kind, name), {}).items() if v}

    def change(self, kind, name, changes):
        for c in changes:
            have = self.acl.setdefault((kind, name), {}).setdefault(c["principal"], set())
            have |= set(c["add"])
            have -= set(c["remove"])


ALL = {t for tables in grant_plan().values() for t in tables}


def test_plan_matches_policy_and_never_reaches_sensitive_tables():
    plan = grant_plan()
    for agent in AGENT_POLICY:
        assert set(plan[principal_name(agent)]) == set(tables_for(agent))
    for sp, tables in plan.items():
        assert not [t for t in tables if t in SENSITIVE or t.startswith("bronze_")], sp
        if sp != "finagent-app-sp":
            assert all(p == ("SELECT",) for p in tables.values()), sp


def test_provisioner_is_idempotent_repairs_drift_and_leaves_others_alone(capsys):
    prov, ws = load("provision_identities"), FakeWorkspace(ALL | {"cards"})
    assert prov.main(["--verify"], ws) == 1 and not ws.ids  # verify never creates anything
    assert prov.main([], ws) == 0 and not ws.ids            # nor does a dry run
    assert prov.main(["--apply"], ws) == 0
    assert set(ws.ids) == set(grant_plan())
    before = {k: {p: set(v) for p, v in a.items()} for k, a in ws.acl.items()}
    assert prov.main(["--apply"], ws) == 0 and before == ws.acl
    fraud = ws.ids["finagent-fraud-sp"]
    ws.acl[("table", "workspace.finagent.cards")] = {fraud: {"SELECT"}, "someone@else": {"SELECT"}}
    assert prov.main(["--verify"], ws) == 1  # a grant the policy does not give is drift
    assert prov.main(["--apply"], ws) == 0
    assert ws.grants("table", "workspace.finagent.cards") == {"someone@else": {"SELECT"}}


def test_planned_table_that_is_not_deployed_is_reported(capsys):
    prov, ws = load("provision_identities"), FakeWorkspace(ALL - {"agent_audit"})
    assert prov.main(["--apply"], ws) == 0
    assert "agent_audit" in capsys.readouterr().out


def operator(names, log):
    proxy = SimpleNamespace(create=lambda i, lifetime: log.append(("create", i, lifetime)) or SimpleNamespace(id="s1", secret="x"),
                            delete=lambda i, s: log.append(("delete", i, s)))
    return SimpleNamespace(service_principals=SimpleNamespace(list=lambda: [
        SimpleNamespace(display_name=n, id=str(i), application_id=f"app-{i}") for i, n in enumerate(names, 1)]),
        service_principal_secrets_proxy=proxy)


def test_credentials_are_short_lived_revoked_and_never_fall_back(monkeypatch):
    log = []
    creds = AgentCredentials("https://h", operator(["finagent-fraud-sp"], log), mint=True)
    monkeypatch.setattr(creds, "_build", lambda cid, secret: cid)
    assert creds.config("fraud") == "app-1" and creds.config("fraud") == "app-1"
    assert log == [("create", 1, "3600s")]
    with pytest.raises(PermissionError, match="does not exist"):
        creds.config("chargeback")
    with pytest.raises(PermissionError):
        creds.config("unknown")
    creds.revoke()
    creds.revoke()
    assert log[1:] == [("delete", 1, "s1")]
    with pytest.raises(PermissionError, match="CLIENT_ID"):
        AgentCredentials("https://h", operator([], log), mint=False).config("fraud")


def test_gateway_queries_as_the_calling_agent():
    async def go():
        from finagent.agents.orchestrator import _anchor
        from finagent.data.store import get_store
        from finagent.security.gateway import RunScope, ToolGateway
        from finagent.security.identity import issue_token

        real, used = get_store(), []

        class As:
            def __init__(self, who):
                self.who = who

            async def query(self, sql, params, max_rows):
                used.append(self.who)
                return await real.query(sql, params, max_rows)

        creds = SimpleNamespace(config=lambda agent: agent)
        store = PerAgentStore(As("app"), creds, As)
        scope = RunScope("r1", "u", {}, await _anchor(real))
        tok = issue_token("chargeback", "r1", AGENT_POLICY["chargeback"]["tools"]).raw
        await ToolGateway(store).invoke(tok, "chargeback_reasons", {"days": 7}, scope)
        assert used and set(used) == {"chargeback"}
    asyncio.run(go())


def test_genie_principal_reads_only_aggregates_and_merchants():
    assert set(grant_plan()["finagent-genie-sp"]) == set(GENIE_TABLES)
    assert all(t == "merchants" or t.startswith("gold_") for t in GENIE_TABLES)


def test_server_shutdown_revokes_minted_secrets(monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app
    from finagent.security import principals

    class Fake:
        revoked = 0

        def revoke(self):
            Fake.revoked += 1

    monkeypatch.setattr(principals, "_LIVE", [Fake()])
    with TestClient(app):
        assert Fake.revoked == 0
    assert Fake.revoked == 1
