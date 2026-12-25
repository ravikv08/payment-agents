"""Durable task records and a supervised executor for delegated agent work (PRD section 05, async execution).

Every delegated unit of work gets a record:
  task_id, run_id, parent_id, agent, idempotency_key, status, attempts, timestamps, result, error,
  duplicate_callbacks

Semantics
- Idempotency: the key is a hash of (run_id, agent, inputs). Submitting the same work twice returns the existing
  record; a task that already succeeded is not re-run (its stored result is returned).
- Completion is first-writer-wins: a late or duplicate callback for a task already in a terminal state is ignored
  and counted in duplicate_callbacks, never applied.
- Timeouts, bounded retries with backoff, and cancellation are enforced here, outside the model.
- Partial failure is a normal outcome: a failed task is recorded and the caller decides what downstream can do.

Statuses: queued -> running -> succeeded | failed | timed_out | cancelled
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from finagent.errors import without_detail

TERMINAL = {"succeeded", "failed", "timed_out", "cancelled"}

DDL = """CREATE TABLE IF NOT EXISTS tasks (
  task_id TEXT PRIMARY KEY, run_id TEXT, parent_id TEXT, agent TEXT, idempotency_key TEXT UNIQUE,
  status TEXT, attempts INTEGER, created_at DOUBLE PRECISION, started_at DOUBLE PRECISION,
  finished_at DOUBLE PRECISION, result_json TEXT, error TEXT, duplicate_callbacks INTEGER)"""
COLS = ["task_id", "run_id", "parent_id", "agent", "idempotency_key", "status", "attempts", "created_at",
        "started_at", "finished_at", "result_json", "error", "duplicate_callbacks"]


def public_task(t: dict) -> dict:
    """A task record without its result or internal error text."""
    return {k: v for k, v in t.items() if k != "result_json"} | {"error": without_detail(t.get("error"))}


def idempotency_key(run_id: str, agent: str, inputs: dict) -> str:
    return hashlib.sha256(json.dumps([run_id, agent, inputs], sort_keys=True, default=str).encode()).hexdigest()[:32]


class TaskStore:
    """Task table on the same backend as checkpoints (SQLite locally, Postgres when FINAGENT_PG_DSN is set)."""

    def __init__(self, cp):
        self.cp = cp
        ddl = DDL if cp.ph == "%s" else DDL.replace("DOUBLE PRECISION", "REAL")
        cp._exec(ddl)

    def _q(self, sql: str) -> str:
        return self.cp._q(sql)

    def get(self, task_id: str) -> dict | None:
        rows = self.cp._exec(self._q(f"SELECT {', '.join(COLS)} FROM tasks WHERE task_id = ?"), (task_id,), True)
        return dict(zip(COLS, rows[0])) if rows else None

    def by_key(self, key: str) -> dict | None:
        rows = self.cp._exec(self._q(f"SELECT {', '.join(COLS)} FROM tasks WHERE idempotency_key = ?"), (key,), True)
        return dict(zip(COLS, rows[0])) if rows else None

    def for_run(self, run_id: str) -> list[dict]:
        rows = self.cp._exec(self._q(f"SELECT {', '.join(COLS)} FROM tasks WHERE run_id = ? ORDER BY created_at"), (run_id,), True)
        return [dict(zip(COLS, r)) for r in rows]

    def submit(self, run_id: str, agent: str, inputs: dict, parent_id: str | None = None) -> dict:
        key = idempotency_key(run_id, agent, inputs)
        existing = self.by_key(key)
        if existing:
            return existing
        tid = "task_" + uuid.uuid4().hex[:12]
        self.cp._exec(self._q("INSERT INTO tasks VALUES (?, ?, ?, ?, ?, 'queued', 0, ?, NULL, NULL, NULL, NULL, 0)"),
                      (tid, run_id, parent_id, agent, key, time.time()))
        return self.get(tid)

    def mark_running(self, task_id: str) -> None:
        self.cp._exec(self._q("UPDATE tasks SET status = 'running', attempts = attempts + 1, started_at = ? "
                              "WHERE task_id = ?"), (time.time(), task_id))

    def complete(self, task_id: str, status: str, result: Any = None, error: str | None = None) -> bool:
        """First writer wins. Returns False (and counts a duplicate) if the task is already terminal."""
        if status not in TERMINAL:
            raise ValueError(f"{status!r} does not end a task")
        cur = self.get(task_id)
        if cur is None:
            raise KeyError(task_id)
        if cur["status"] in TERMINAL:
            self.cp._exec(self._q("UPDATE tasks SET duplicate_callbacks = duplicate_callbacks + 1 WHERE task_id = ?"), (task_id,))
            return False
        self.cp._exec(self._q("UPDATE tasks SET status = ?, finished_at = ?, result_json = ?, error = COALESCE(?, error) WHERE task_id = ?"),
                      (status, time.time(), json.dumps(result, default=str) if result is not None else None, error, task_id))
        return True

    def requeue(self, task_id: str, error: str) -> None:
        self.cp._exec(self._q("UPDATE tasks SET status = 'queued', error = ? WHERE task_id = ?"), (error, task_id))


@dataclass
class RetryPolicy:
    timeout_s: float = 90.0
    max_attempts: int = 2          # 1 retry
    backoff_s: float = 0.2
    retry_on: tuple[type[BaseException], ...] = (asyncio.TimeoutError, ConnectionError, OSError)


async def supervise(store: TaskStore, task: dict, work: Callable[[], Awaitable[Any]],
                    policy: RetryPolicy | None = None) -> dict:
    """Run `work` for a task record with timeout, retries and cancellation; return the final record.

    An already-succeeded task (same idempotency key) is not re-run.
    """
    policy = policy or RetryPolicy()
    if task["status"] == "succeeded":
        return task
    tid = task["task_id"]
    for attempt in range(1, policy.max_attempts + 1):
        store.mark_running(tid)
        try:
            result = await asyncio.wait_for(work(), timeout=policy.timeout_s)
            store.complete(tid, "succeeded", result=result)
            return store.get(tid)
        except asyncio.CancelledError:
            store.complete(tid, "cancelled", error="cancelled by operator or parent run")
            raise
        except policy.retry_on as e:  # transient: retry with backoff, then give up
            kind = "timed_out" if isinstance(e, asyncio.TimeoutError) else "failed"
            msg = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
            if attempt < policy.max_attempts:
                store.requeue(tid, f"attempt {attempt}: {msg}")
                await asyncio.sleep(policy.backoff_s * attempt)
                continue
            store.complete(tid, kind, error=f"after {attempt} attempts: {msg}")
            return store.get(tid)
        except Exception as e:  # noqa: BLE001 - non-transient: fail fast, no retry
            store.complete(tid, "failed", error=f"{type(e).__name__}: {e}")
            return store.get(tid)
    return store.get(tid)
