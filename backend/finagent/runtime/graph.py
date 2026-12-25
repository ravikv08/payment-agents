"""Minimal durable DAG state machine (the default engine; agents/langgraph_engine.py is the LangGraph option).

- Nodes declare dependencies; every node whose deps are satisfied runs concurrently (asyncio).
- A node may return SKIP to mark itself skipped; downstream nodes still run if their other deps are met.
- After each node completes, the whole state is checkpointed. `resume=True` reloads it and runs only the nodes
  not yet completed, so a crash mid-run costs nothing already done.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from finagent.runtime.checkpoints import CheckpointStore

SKIP = object()
NodeFn = Callable[[dict], Awaitable[Any]]


@dataclass
class Node:
    name: str
    fn: NodeFn
    deps: tuple[str, ...] = ()


@dataclass
class Graph:
    nodes: dict[str, Node] = field(default_factory=dict)

    def add(self, name: str, fn: NodeFn, deps: tuple[str, ...] = ()) -> "Graph":
        for d in deps:
            if d not in self.nodes:
                raise ValueError(f"unknown dependency {d} for {name}")
        self.nodes[name] = Node(name, fn, deps)
        return self

    async def run(self, state: dict, run_id: str, store: CheckpointStore, resume: bool = False,
                  max_concurrency: int | None = None) -> dict:
        if resume:
            saved = store.latest(run_id)
            if saved:
                state.update(saved)
        state.setdefault("completed", [])
        state.setdefault("skipped", [])
        state.setdefault("outputs", {})
        done = set(state["completed"]) | set(state["skipped"])
        pending = {n for n in self.nodes if n not in done}
        running: dict[str, asyncio.Task] = {}
        while pending or running:
            for name in sorted(pending):
                if max_concurrency and len(running) >= max_concurrency:
                    break
                if all(d in done for d in self.nodes[name].deps):
                    running[name] = asyncio.create_task(self.nodes[name].fn(state))
                    pending.discard(name)
            if not running:
                raise RuntimeError(f"graph stuck; unsatisfiable nodes: {sorted(pending)}")
            try:
                finished, _ = await asyncio.wait(running.values(), return_when=asyncio.FIRST_COMPLETED)
            except asyncio.CancelledError:  # propagate cancellation to every in-flight node
                for t in running.values():
                    t.cancel()
                await asyncio.gather(*running.values(), return_exceptions=True)
                raise
            for name, task in list(running.items()):
                if task in finished:
                    del running[name]
                    try:
                        out = task.result()  # node errors propagate: the run fails, the checkpoint keeps progress
                    except BaseException:
                        for t in running.values():
                            t.cancel()
                        raise
                    if out is SKIP:
                        state["skipped"].append(name)
                    else:
                        state["outputs"][name] = out
                        state["completed"].append(name)
                    done.add(name)
                    store.save(run_id, name, state)
        return state
