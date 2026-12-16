"""Agent memory, kept as four distinct kinds (PRD section 06). None of them is ever a source for a financial figure:
every number in an answer must come from a tool result in the current run.

| Kind        | What it holds                                         | Where                                    |
|-------------|-------------------------------------------------------|------------------------------------------|
| working     | the current run's plan, task results, blackboard      | run state + checkpoints (runtime/)       |
| episodic    | past runs and the findings they produced, with evidence | `episodes`, `findings` tables (this file) |
| semantic    | governed definitions: metric catalog, policies, codes | read-only, from code (`definitions()`)   |
| procedural  | how to investigate: versioned playbooks               | read-only, from code (`PLAYBOOKS`)       |

Episodic recall returns prior findings labelled `prior_unverified`: an agent may use them to choose what to test
first, never to state a fact. Same SQL on SQLite (local) and Postgres (FINAGENT_PG_DSN); on Databricks the findings are
also mirrored to the `agent_findings` Delta table by the app principal.
"""
from __future__ import annotations

import json
import re
import time
import uuid
from dataclasses import dataclass

from finagent.data.generate import DECLINE
from finagent.data.metrics import CATALOG

DDL = [
    """CREATE TABLE IF NOT EXISTS episodes (run_id TEXT PRIMARY KEY, pattern TEXT, question TEXT, summary TEXT,
         entities TEXT, created_at DOUBLE PRECISION)""",
    """CREATE TABLE IF NOT EXISTS findings (finding_id TEXT PRIMARY KEY, run_id TEXT, agent TEXT, claim TEXT,
         entity TEXT, verdict TEXT, evidence TEXT, created_at DOUBLE PRECISION)""",
]

# ---------------------------------------------------------------------------------------------- procedural memory
PLAYBOOKS = {
    "approval_rate": {
        "version": "2026-12-16.1",
        "hypotheses": ["processor_id", "issuer_id", "wallet", "txn_type", "merchant_id", "token_age_bucket", "rail"],
        "per_level": 4,
        "signature": ["decline_code", "hour"],
        "confirm_drop_pp": 1.0,
        "supported_share": 0.5, "supported_lift": 1.5,
        "corroborate_with": "incident_log",
    },
}


# ---------------------------------------------------------------------------------------------- semantic memory
@dataclass(frozen=True)
class Definition:
    key: str
    text: str
    source: str
    not_a_data_source: bool = True


def definitions() -> list[Definition]:
    out = [Definition(f"metric:{m.name}", f"{m.name}: {m.description}. Numerator: {m.numerator}. Denominator: "
                      f"{m.denominator}. Eligibility: {m.eligibility}. Window: {m.window}.", "finagent/data/metrics.py")
           for m in CATALOG.values()]
    out += [Definition(f"decline:{c}", f"Response code {c} means {n}.", "finagent/data/generate.py") for c, n in DECLINE.items()]
    out += [Definition("policy:no_money_movement", "Agents never move money, block merchants or file reports; they recommend "
                       "and a human decides.", "docs/SECURITY.md"),
            Definition("policy:causation", "A cause is called supported only when an independent record (incident, "
                       "processor notice) corroborates the statistical association.", "docs/ARCHITECTURE.md")]
    return out


def lookup(text: str, k: int = 3) -> list[Definition]:
    """Keyword retrieval over governed definitions (a vector index can replace this; the contract stays the same)."""
    words = set(re.findall(r"[a-z0-9_]+", text.lower()))
    scored = [(len(words & set(re.findall(r"[a-z0-9_]+", d.text.lower() + " " + d.key.lower()))), d) for d in definitions()]
    return [d for s, d in sorted(scored, key=lambda x: -x[0]) if s > 0][:k]


# ---------------------------------------------------------------------------------------------- episodic memory
class Memory:
    def __init__(self, cp):
        self.cp = cp
        for d in DDL:
            cp._exec(d if cp.ph == "%s" else d.replace("DOUBLE PRECISION", "REAL"))

    def _q(self, s: str) -> str:
        return self.cp._q(s)

    def record_episode(self, run_id: str, pattern: str, question: str, summary: str, entities: list[str]) -> None:
        self.cp._exec(self._q("INSERT INTO episodes VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (run_id) DO UPDATE SET "
                              "summary = excluded.summary, entities = excluded.entities"),
                      (run_id, pattern, question, summary[:2000], json.dumps(sorted(set(entities))), time.time()))

    def record_finding(self, run_id: str, agent: str, claim: str, entity: str, verdict: str, evidence: dict) -> str:
        fid = "f_" + uuid.uuid4().hex[:12]
        self.cp._exec(self._q("INSERT INTO findings VALUES (?, ?, ?, ?, ?, ?, ?, ?)"),
                      (fid, run_id, agent, claim, entity, verdict, json.dumps(evidence, default=str), time.time()))
        return fid

    def findings_for_run(self, run_id: str) -> list[dict]:
        rows = self.cp._exec(self._q("SELECT finding_id, agent, claim, entity, verdict, evidence FROM findings "
                                     "WHERE run_id = ? ORDER BY created_at"), (run_id,), True)
        return [{"finding_id": r[0], "agent": r[1], "claim": r[2], "entity": r[3], "verdict": r[4],
                 "evidence": json.loads(r[5])} for r in rows]

    def recall(self, entity: str, exclude_run: str | None = None, k: int = 3) -> list[dict]:
        """Prior findings about an entity. Always labelled prior_unverified: a hint for what to test, not a fact."""
        rows = self.cp._exec(self._q("SELECT run_id, claim, verdict, created_at FROM findings WHERE entity = ? "
                                     "AND run_id <> ? ORDER BY created_at DESC LIMIT ?"), (entity, exclude_run or "", k), True)
        return [{"run_id": r[0], "claim": r[1], "verdict": r[2], "status": "prior_unverified"} for r in rows]

    def similar_episodes(self, question: str, k: int = 3) -> list[dict]:
        words = set(re.findall(r"[a-z]{4,}", question.lower()))
        rows = self.cp._exec(self._q("SELECT run_id, pattern, question, summary FROM episodes ORDER BY created_at DESC LIMIT 200"), (), True)
        scored = sorted(((len(words & set(re.findall(r"[a-z]{4,}", r[2].lower()))), r) for r in rows), key=lambda x: -x[0])
        return [{"run_id": r[0], "pattern": r[1], "question": r[2], "status": "prior_unverified"} for s, r in scored if s][:k]
