"""Read-only data access. Agents never see this object; only the ToolGateway does.

Local:      DuckDB file produced by finagent.data.generate
Databricks: Unity Catalog tables via a SQL warehouse (databricks-sql-connector). On Databricks Apps the
            connection authenticates as the app's service principal (or on-behalf-of the user), so
            Unity Catalog grants are the hard enforcement layer under the in-app policy.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import threading
import time
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Protocol

from finagent.config import SETTINGS, Settings

_PARAM = re.compile(r":([a-zA-Z_][a-zA-Z0-9_]*)")
_WRITE = re.compile(r"\b(insert|update|delete|merge|drop|alter|create|grant|revoke|truncate|copy|call)\b", re.I)


def _plain(v: Any) -> Any:
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    return v


class DataStore(Protocol):
    async def query(self, sql: str, params: dict[str, Any], max_rows: int) -> list[dict[str, Any]]: ...


class LocalDuckDBStore:
    def __init__(self, path: str, writable: bool = False):
        import duckdb

        self.path, self.writable = path, writable
        self._con = duckdb.connect(path, read_only=not writable)
        self._lock = threading.Lock()

    def write(self, fn):
        """Privileged write path for the live ingestion simulator only. Never reachable from agent tools, which go
        through query() and its write-statement guard."""
        if not self.writable:
            raise PermissionError("store opened read-only")
        with self._lock:
            cur = self._con.cursor()
            try:
                return fn(cur)
            finally:
                cur.close()

    def _run(self, sql: str, params: dict[str, Any], max_rows: int) -> list[dict[str, Any]]:
        duck_sql = _PARAM.sub(lambda m: f"${m.group(1)}", sql)
        # A cursor is its own connection, so reads can run side by side. Only the live simulator writes, and it needs the lock.
        with self._lock if self.writable else contextlib.nullcontext():
            cur = self._con.cursor()
            try:
                res = cur.execute(duck_sql, params)
                cols = [d[0] for d in res.description]
                rows = res.fetchmany(max_rows)
            finally:
                cur.close()
        return [{c: _plain(v) for c, v in zip(cols, r)} for r in rows]

    async def query(self, sql: str, params: dict[str, Any], max_rows: int) -> list[dict[str, Any]]:
        if _WRITE.search(sql):
            raise PermissionError("write statements are not allowed on the agent data path")
        return await asyncio.to_thread(self._run, sql, params, max_rows)


class DatabricksSQLStore:
    """Unity Catalog via SQL warehouse. Uses native named parameters (:name).

    Auth comes from the Databricks SDK unified config (app service principal on Databricks Apps; OAuth or a PAT
    in DATABRICKS_TOKEN elsewhere). Connections are pooled because opening one costs ~1 s of the latency budget.
    Cloud fetch is off: agent tools return at most max_rows_per_tool rows, so results come back inline and the
    client never needs direct access to the workspace's storage bucket.
    """

    def __init__(self, s: Settings, pool_size: int = 8, cfg: Any = None):
        import queue

        from databricks import sql as dbsql  # databricks-sql-connector
        from databricks.sdk.core import Config

        cfg = cfg or Config()
        self._connect = lambda: dbsql.connect(
            server_hostname=cfg.host.replace("https://", ""), http_path=s.databricks_http_path,
            credentials_provider=lambda: cfg.authenticate, use_cloud_fetch=False,
            user_agent_entry="finagent-poc")
        self._pool: "queue.LifoQueue" = queue.LifoQueue(maxsize=pool_size)

    def _borrow(self):
        try:
            return self._pool.get_nowait(), True
        except Exception:  # noqa: BLE001 - empty pool
            return self._connect(), False

    def _give_back(self, conn) -> None:
        try:
            self._pool.put_nowait(conn)
        except Exception:  # noqa: BLE001 - pool full
            conn.close()

    @staticmethod
    def _transient(e: Exception) -> bool:
        from databricks.sql.exc import OperationalError, RequestError, ServerOperationError

        return isinstance(e, (RequestError, OperationalError)) and not isinstance(e, ServerOperationError)

    def _run(self, sql: str, params: dict[str, Any], max_rows: int) -> list[dict[str, Any]]:
        conn, pooled = self._borrow()
        try:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                cols = [d[0] for d in cur.description]
                rows = [{c: _plain(v) for c, v in zip(cols, r)} for r in cur.fetchmany(max_rows)]
        except Exception as e:
            with contextlib.suppress(Exception):
                conn.close()
            if pooled and self._transient(e):
                return self._run_fresh(sql, params, max_rows)  # idle pooled session expired: one fresh retry
            if self._transient(e):
                raise ConnectionError(str(e)) from e  # network / session failure: the durable task layer retries
            raise  # SQL, permission or analysis errors are not transient: fail fast
        self._give_back(conn)
        return rows

    def _run_fresh(self, sql: str, params: dict[str, Any], max_rows: int) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                cols = [d[0] for d in cur.description]
                rows = [{c: _plain(v) for c, v in zip(cols, r)} for r in cur.fetchmany(max_rows)]
        except Exception as e:
            conn.close()
            if self._transient(e):
                raise ConnectionError(str(e)) from e
            raise
        self._give_back(conn)
        return rows

    async def query(self, sql: str, params: dict[str, Any], max_rows: int) -> list[dict[str, Any]]:
        if _WRITE.search(sql):
            raise PermissionError("write statements are not allowed on the agent data path")
        return await asyncio.to_thread(self._run, sql, params, max_rows)


class PerAgentStore:
    """Routes each agent's queries through its own service principal, so Unity Catalog enforces AGENT_POLICY too.

    The gateway calls for_agent() with the agent name from the verified token. query() is the app's own dashboard path
    and uses the app identity; agents never reach it because an unknown agent raises instead of falling back."""

    def __init__(self, app_store: Any, credentials: Any, make_store: Any):
        self._app, self._creds, self._make = app_store, credentials, make_store
        self._stores: dict[str, Any] = {}
        self._lock = threading.Lock()

    def for_agent(self, agent: str) -> Any:
        with self._lock:
            if agent not in self._stores:
                self._stores[agent] = self._make(self._creds.config(agent))
            return self._stores[agent]

    async def query(self, sql: str, params: dict[str, Any], max_rows: int) -> list[dict[str, Any]]:
        return await self._app.query(sql, params, max_rows)


class UCAuditSink:
    """Copies audit records to an append-only Unity Catalog table from a background thread, in batches on one connection.

    The request path never waits, and the local JSONL file stays the source of truth. A record that cannot be copied is
    counted in `lost` and logged; /api/ready and /api/metrics report it, so a missing table or grant cannot go unnoticed."""
    BATCH, ATTEMPTS = 100, 3
    COLS = ("ts", "event", "run_id", "agent", "payload", "prev", "hash")

    def __init__(self, s: Settings, connect: Any = None, pause_s: float = 2.0):
        import queue

        self._connect = connect or DatabricksSQLStore(s)._connect
        self._table = f"{s.uc_catalog}.{s.uc_schema}.agent_audit"
        self._q: "queue.Queue[dict]" = queue.Queue(maxsize=10_000)
        self._conn: Any = None
        self._pause = pause_s
        self.lost, self.sent, self.error = 0, 0, ""
        threading.Thread(target=self._drain, daemon=True).start()

    def __call__(self, rec: dict) -> None:
        try:
            self._q.put_nowait(rec)
        except Exception:  # noqa: BLE001 - never block the request path
            self.lost += 1

    def flush(self, timeout_s: float = 10.0) -> bool:
        """Wait for queued records (shutdown). False when some are still unsent."""
        end = time.monotonic() + timeout_s
        while self._q.unfinished_tasks and time.monotonic() < end:
            time.sleep(0.05)
        return not self._q.unfinished_tasks

    def _drain(self) -> None:
        while True:
            batch = [self._q.get()]
            while len(batch) < self.BATCH and not self._q.empty():
                batch.append(self._q.get_nowait())
            for attempt in range(1, self.ATTEMPTS + 1):
                try:
                    self._insert(batch)
                    self.sent, self.error = self.sent + len(batch), ""
                    break
                except Exception as e:  # noqa: BLE001 - retried, then counted
                    self._conn, self.error = None, type(e).__name__
                    if attempt == self.ATTEMPTS:
                        self.lost += len(batch)
                        logging.getLogger("finagent").error("%d audit records not copied to %s", len(batch), self._table, exc_info=e)
                    else:
                        time.sleep(self._pause * attempt)
            for _ in batch:
                self._q.task_done()

    def _insert(self, batch: list[dict]) -> None:
        import json

        if self._conn is None:
            self._conn = self._connect()
        rows, params = [], {}
        for i, rec in enumerate(batch):
            rows.append("(" + ", ".join(f":{c}{i}" for c in self.COLS) + ")")
            params |= {f"{c}{i}": json.dumps(rec, default=str) if c == "payload" else rec.get(c) for c in self.COLS}
        with self._conn.cursor() as cur:
            cur.execute(f"INSERT INTO {self._table} ({', '.join(self.COLS)}) VALUES {', '.join(rows)}", params)


_store: DataStore | None = None


def set_store(store: Any) -> None:
    global _store
    _store = store


def get_store(s: Settings = SETTINGS) -> DataStore:
    global _store
    if _store is None:
        if s.data_backend != "databricks":
            _store = LocalDuckDBStore(s.local_db_path)
        elif s.agent_identity == "service_principal":
            from finagent.security.principals import AgentCredentials

            _store = PerAgentStore(DatabricksSQLStore(s), AgentCredentials(s.databricks_host),
                                   lambda cfg: DatabricksSQLStore(s, pool_size=2, cfg=cfg))
        else:
            _store = DatabricksSQLStore(s)
    return _store
