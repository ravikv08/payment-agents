"""Tamper-evident, append-only audit log.

Each record carries the SHA-256 of the previous record, so editing or deleting any line breaks the chain
(`verify_chain`). Locally it is a JSONL file; on Databricks, ship the same records to a Unity Catalog
Delta table with an append-only grant (see databricks/sql/grants.sql) and correlate with system.access.audit.
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

from finagent.config import SETTINGS

_lock = threading.Lock()
GENESIS = "0" * 64


class AuditLog:
    def __init__(self, path: str | Path | None = None, sink=None):
        self.sink = sink  # optional replica, e.g. Unity Catalog table (UCAuditSink)
        self.path = Path(path or SETTINGS.audit_log_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._last = self._tail_hash()
        self._checked: tuple[float, tuple[bool, int]] | None = None

    def _tail_hash(self) -> str:
        if not self.path.exists() or self.path.stat().st_size == 0:
            return GENESIS
        with self.path.open("rb") as f:
            last = f.read().splitlines()[-1]
        return json.loads(last)["hash"]

    def write(self, event: str, **fields: Any) -> dict:
        with _lock:
            rec = {"ts": time.time(), "event": event, **fields, "prev": self._last}
            body = json.dumps(rec, sort_keys=True, default=str)
            rec["hash"] = hashlib.sha256(body.encode()).hexdigest()
            with self.path.open("a") as f:
                f.write(json.dumps(rec, sort_keys=True, default=str) + "\n")
            self._last = rec["hash"]
        if self.sink:
            self.sink(rec)
        return rec

    def tail(self, n: int = 50) -> list[dict]:
        if not self.path.exists():
            return []
        with self.path.open() as f:
            return [json.loads(x) for x in deque(f, maxlen=n)]

    def status(self, max_age_s: float = 60.0) -> tuple[bool, int]:
        """verify_chain, at most once a minute: it reads the whole file, and pages ask for it on every load."""
        if self._checked is None or time.monotonic() - self._checked[0] > max_age_s:
            self._checked = (time.monotonic(), verify_chain(self.path) if self.path.exists() else (True, 0))
        return self._checked[1]

    @property
    def lost(self) -> int:
        """Records that never reached the durable copy."""
        return getattr(self.sink, "lost", 0)

    def flush(self) -> None:
        if hasattr(self.sink, "flush"):
            self.sink.flush()


def verify_chain(path: str | Path) -> tuple[bool, int]:
    """Returns (ok, records_checked)."""
    prev = GENESIS
    n = 0
    for line in Path(path).read_text().splitlines():
        rec = json.loads(line)
        h = rec.pop("hash")
        if rec["prev"] != prev or hashlib.sha256(json.dumps(rec, sort_keys=True, default=str).encode()).hexdigest() != h:
            return False, n
        prev = h
        n += 1
    return True, n


_audit: AuditLog | None = None


def get_audit() -> AuditLog:
    global _audit
    if _audit is None:
        sink = None
        if SETTINGS.data_backend == "databricks":
            from finagent.data.store import UCAuditSink
            sink = UCAuditSink(SETTINGS)
        _audit = AuditLog(sink=sink)
    return _audit
