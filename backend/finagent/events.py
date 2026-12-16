"""Run event stream: feeds the step visualiser (SSE), MLflow span attributes and the audit trail."""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any




@dataclass
class Emitter:
    run_id: str
    slow_motion: float = 0.0
    queue: asyncio.Queue = field(default_factory=asyncio.Queue)
    log: list[dict] = field(default_factory=list)
    persist: bool = False  # write every event to the checkpoint store (run_events) for replay after the fact

    async def emit(self, kind: str, **data: Any) -> None:
        if kind == "final" and data.get("answer") and "summary" not in data:
            from finagent.summary import structure
            data["summary"] = structure(str(data["answer"]))
        ev = {"run_id": self.run_id, "seq": len(self.log), "t": round(time.time(), 3), "kind": kind, **data}
        self.log.append(ev)
        if self.persist:
            try:
                from finagent.runtime.checkpoints import get_checkpoints
                get_checkpoints().append_event(self.run_id, ev["seq"], ev)
            except Exception as e:  # noqa: BLE001 - losing the replay log must not fail the run; it is reported instead
                self.persist = False
                self.log.append({"run_id": self.run_id, "seq": len(self.log), "t": round(time.time(), 3),
                                 "kind": "warning", "message": f"event persistence disabled: {type(e).__name__}"})
        await self.queue.put(ev)

    async def node(self, node: str, status: str, detail: str = "", **extra: Any) -> None:
        await self.emit("node", node=node, status=status, detail=detail, **extra)
        if self.slow_motion and status in ("running", "done", "error", "skipped"):
            await asyncio.sleep(self.slow_motion)

    async def close(self) -> None:
        await self.queue.put(None)
