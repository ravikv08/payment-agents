"""Durable run state. Postgres in Docker / production (FINAGENT_PG_DSN); SQLite file in local mode.

Tables
  runs(run_id, pattern, question, status, created_at, updated_at)
  checkpoints(run_id, seq, node, state_json, created_at)   -- full state after every completed node
  conversations(run_id, thread_id, user_id)                 -- LangGraph runs only; its own state is stored separately
  run_owners(run_id, user_id, shared)                       -- who started a run; shared = evidence on a team alert
  monitor_state(monitor_id, state_json, updated_at)         -- monitoring agent cursor, incidents, cooldowns

A crashed or interrupted run resumes from its last checkpoint: completed nodes are not re-run (no duplicate
tool calls, no duplicate spend), which is what makes long multi-agent runs operable.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Protocol

from finagent.config import ROOT


class CheckpointStore(Protocol):
    kind: str
    def start_run(self, run_id: str, pattern: str, question: str) -> None: ...
    def save(self, run_id: str, node: str, state: dict) -> None: ...
    def finish(self, run_id: str, status: str) -> None: ...
    def latest(self, run_id: str) -> dict | None: ...
    def run_info(self, run_id: str) -> dict | None: ...
    def list_runs(self, limit: int = 20, user: str | None = None) -> list[dict]: ...
    def link_conversation(self, run_id: str, thread_id: str, user: str) -> None: ...
    def conversation(self, run_id: str) -> dict | None: ...
    def append_event(self, run_id: str, seq: int, ev: dict) -> None: ...
    def events(self, run_id: str) -> list[dict]: ...
    def save_monitor(self, monitor_id: str, state: dict) -> None: ...
    def load_monitor(self, monitor_id: str) -> dict | None: ...


DDL = [
    """CREATE TABLE IF NOT EXISTS runs (run_id TEXT PRIMARY KEY, pattern TEXT, question TEXT, status TEXT,
         created_at DOUBLE PRECISION, updated_at DOUBLE PRECISION)""",
    """CREATE TABLE IF NOT EXISTS checkpoints (run_id TEXT, seq INTEGER, node TEXT, state_json TEXT,
         created_at DOUBLE PRECISION, PRIMARY KEY (run_id, seq))""",
    """CREATE TABLE IF NOT EXISTS run_events (run_id TEXT, seq INTEGER, kind TEXT, event_json TEXT,
         PRIMARY KEY (run_id, seq))""",
    """CREATE TABLE IF NOT EXISTS conversations (run_id TEXT PRIMARY KEY, thread_id TEXT, user_id TEXT)""",
    """CREATE TABLE IF NOT EXISTS run_owners (run_id TEXT PRIMARY KEY, user_id TEXT, shared INTEGER)""",
    """CREATE TABLE IF NOT EXISTS monitor_state (monitor_id TEXT PRIMARY KEY, state_json TEXT, updated_at DOUBLE PRECISION)""",
]


class _SQLBase:
    ph = "?"

    def _exec(self, sql: str, args: tuple = (), fetch: bool = False):
        raise NotImplementedError

    def _q(self, sql: str) -> str:
        return sql.replace("?", self.ph)

    def start_run(self, run_id, pattern, question):
        now = time.time()
        self._exec(self._q("INSERT INTO runs VALUES (?, ?, ?, 'running', ?, ?) ON CONFLICT (run_id) DO UPDATE SET status = 'running', updated_at = ?"),
                   (run_id, pattern, question, now, now, now))

    def save(self, run_id, node, state):
        rows = self._exec(self._q("SELECT COALESCE(MAX(seq), 0) FROM checkpoints WHERE run_id = ?"), (run_id,), True)
        seq = (rows[0][0] or 0) + 1
        self._exec(self._q("INSERT INTO checkpoints VALUES (?, ?, ?, ?, ?)"), (run_id, seq, node, json.dumps(state, default=str), time.time()))
        self._exec(self._q("UPDATE runs SET updated_at = ? WHERE run_id = ?"), (time.time(), run_id))

    def finish(self, run_id, status):
        self._exec(self._q("UPDATE runs SET status = ?, updated_at = ? WHERE run_id = ?"), (status, time.time(), run_id))

    def latest(self, run_id):
        rows = self._exec(self._q("SELECT state_json FROM checkpoints WHERE run_id = ? ORDER BY seq DESC LIMIT 1"), (run_id,), True)
        return json.loads(rows[0][0]) if rows else None

    def run_info(self, run_id):
        rows = self._exec(self._q("SELECT run_id, pattern, question, status, created_at, updated_at FROM runs WHERE run_id = ?"), (run_id,), True)
        return dict(zip(["run_id", "pattern", "question", "status", "created_at", "updated_at"], rows[0])) if rows else None

    def list_runs(self, limit=20, user=None):
        """Newest runs; with `user`, only theirs and the shared ones."""
        seen = "" if user is None else "WHERE o.shared = 1 OR o.user_id = ? "
        rows = self._exec(self._q("SELECT r.run_id, pattern, question, status, created_at, updated_at FROM runs r LEFT JOIN run_owners o "
                                  f"ON o.run_id = r.run_id {seen}ORDER BY created_at DESC LIMIT ?"), ((limit,) if user is None else (user, limit)), True)
        return [dict(zip(["run_id", "pattern", "question", "status", "created_at", "updated_at"], r)) for r in rows]

    def set_owner(self, run_id, user, shared=False):
        self._exec(self._q("INSERT INTO run_owners VALUES (?, ?, ?) ON CONFLICT (run_id) DO NOTHING"), (run_id, user, int(shared)))

    def owner(self, run_id):
        rows = self._exec(self._q("SELECT user_id, shared FROM run_owners WHERE run_id = ?"), (run_id,), True)
        return {"user": rows[0][0], "shared": bool(rows[0][1])} if rows else None

    def link_conversation(self, run_id, thread_id, user):
        """LangGraph runs only: which conversation a run belongs to, and whose it is."""
        self._exec(self._q("INSERT INTO conversations VALUES (?, ?, ?) ON CONFLICT (run_id) DO NOTHING"), (run_id, thread_id, user))

    def conversation(self, run_id):
        rows = self._exec(self._q("SELECT thread_id, user_id FROM conversations WHERE run_id = ?"), (run_id,), True)
        if not rows:
            return None
        last = self._exec(self._q("SELECT c.run_id FROM conversations c JOIN runs r ON r.run_id = c.run_id WHERE c.thread_id = ? "
                                  "ORDER BY r.created_at DESC LIMIT 1"), (rows[0][0],), True)
        return {"thread_id": rows[0][0], "user": rows[0][1], "latest_run": last[0][0] if last else None}

    def append_event(self, run_id, seq, ev):
        """Durable execution log: every event the UI saw, in order, for exact replay (no re-execution)."""
        self._exec(self._q("INSERT INTO run_events VALUES (?, ?, ?, ?) ON CONFLICT (run_id, seq) DO NOTHING"),
                   (run_id, seq, ev.get("kind"), json.dumps(ev, default=str)))

    def events(self, run_id):
        rows = self._exec(self._q("SELECT event_json FROM run_events WHERE run_id = ? ORDER BY seq"), (run_id,), True)
        return [json.loads(r[0]) for r in rows]

    def save_monitor(self, monitor_id, state):
        self._exec(self._q("INSERT INTO monitor_state VALUES (?, ?, ?) ON CONFLICT (monitor_id) DO UPDATE SET state_json = excluded.state_json, updated_at = excluded.updated_at"),
                   (monitor_id, json.dumps(state, default=str), time.time()))

    def load_monitor(self, monitor_id):
        rows = self._exec(self._q("SELECT state_json FROM monitor_state WHERE monitor_id = ?"), (monitor_id,), True)
        return json.loads(rows[0][0]) if rows else None


class SQLiteCheckpointStore(_SQLBase):
    kind = "sqlite (local mode)"

    def __init__(self, path: str | Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = Path(path)
        self._con = sqlite3.connect(str(path), check_same_thread=False)
        # Write-ahead log: a commit survives a crash of this process without waiting for the disk. A run commits about 50 times,
        # and that wait was half its time. Only a power cut can lose the last commits; Postgres is the store for production.
        self._con.execute("PRAGMA journal_mode = WAL")
        self._con.execute("PRAGMA synchronous = NORMAL")
        self._lock = threading.Lock()
        for d in DDL:
            self._exec(d.replace("DOUBLE PRECISION", "REAL"))

    def _exec(self, sql, args=(), fetch=False):
        with self._lock:
            cur = self._con.execute(sql, args)
            out = cur.fetchall() if fetch else None
            if self._con.in_transaction:
                self._con.commit()
            return out


class PostgresCheckpointStore(_SQLBase):
    kind = "postgres"
    ph = "%s"

    def __init__(self, dsn: str):
        import psycopg

        self.dsn = dsn
        self._con = psycopg.connect(dsn, autocommit=True)
        self._lock = threading.Lock()
        for d in DDL:
            self._exec(d)

    def _exec(self, sql, args=(), fetch=False):
        with self._lock, self._con.cursor() as cur:
            cur.execute(sql, args)
            return cur.fetchall() if fetch else None


_store: CheckpointStore | None = None


def get_checkpoints() -> CheckpointStore:
    global _store
    if _store is None:
        dsn = os.environ.get("FINAGENT_PG_DSN", "").strip()
        if dsn:
            _store = PostgresCheckpointStore(dsn)
        else:
            _store = SQLiteCheckpointStore(os.environ.get("FINAGENT_SQLITE_PATH", str(ROOT / "data" / "checkpoints.db")))
    return _store


def set_checkpoints(store: Any) -> None:
    global _store
    _store = store
