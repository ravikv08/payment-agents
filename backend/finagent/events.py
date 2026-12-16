"""Run event stream: feeds the step visualiser (SSE), MLflow span attributes and the audit trail."""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

NODES = ["user", "orchestrator", "transactions", "fraud", "chargeback", "data_analysis", "rubric", "judge", "summary"]


@dataclass
class Emitter:
    run_id: str
    slow_motion: float = 0.0
    queue: asyncio.Queue = field(default_factory=asyncio.Queue)
    log: list[dict] = field(default_factory=list)

    async def emit(self, kind: str, **data: Any) -> None:
        if kind == "final" and data.get("answer") and "summary" not in data:
            from finagent.summary import structure
            data["summary"] = structure(str(data["answer"]))
        ev = {"run_id": self.run_id, "t": round(time.time(), 3), "kind": kind, **data}
        self.log.append(ev)
        await self.queue.put(ev)

    async def node(self, node: str, status: str, detail: str = "", **extra: Any) -> None:
        await self.emit("node", node=node, status=status, detail=detail, **extra)
        if self.slow_motion and status in ("running", "done", "error", "skipped"):
            await asyncio.sleep(self.slow_motion)

    async def close(self) -> None:
        await self.queue.put(None)
