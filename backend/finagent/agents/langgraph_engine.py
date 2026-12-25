"""The orchestrator on LangGraph: the same stages, agents, tools and checks as the default engine, scheduled by a StateGraph.

    plan -> data_quality -> [chosen specialists in parallel] -> join -> data_analysis (if chosen) -> report -> review

What it adds is short-term memory: LangGraph's checkpointer saves the state after every step under a conversation id, so a
follow-up ("and for Google Pay?") knows the earlier question, and an interrupted run continues at the step it had reached.
Only earlier questions and their scope are remembered, never answers or figures. Long-term memory (memory/store.py) is shared
with the default engine. Agents run as the same durable tasks, so a repeated step never repeats finished work.

LangGraph runs in steps: data_analysis waits for every specialist, not only the two it reads.
State goes to a separate SQLite file, or a separate `langgraph` schema in Postgres, because both use a table named checkpoints.
"""
from __future__ import annotations

import contextlib
import json
from functools import lru_cache
from typing import Annotated, Any, AsyncIterator, TypedDict

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langsmith import tracing_context

from finagent.agents.orchestrator import ALL_AGENTS, OrchestratorRun, follow_up
from finagent.errors import ConversationBusy, ConversationNotFound

KEEP_TURNS = 10
NEW_TURN = {"__new_turn__": True}  # clears the previous turn's agent outputs
PARALLEL = [a for a in ALL_AGENTS if a != "data_analysis"]
_active: set[str] = set()


def _merge(old: dict, new: dict) -> dict:
    return {} if new == NEW_TURN else {**(old or {}), **new}


class State(TypedDict, total=False):
    run_id: str
    question: str
    plan: dict
    data_quality: dict
    outputs: Annotated[dict, _merge]
    answer: str
    redactions: Any
    turns: Annotated[list, lambda old, new: ((old or []) + new)[-KEEP_TURNS:]]


def _plain(v: Any) -> Any:
    """Checkpoints hold plain JSON only, so loading one never has to rebuild a Python object."""
    return json.loads(json.dumps(v, default=str))


def _context(r: OrchestratorRun, turns: list[dict] | None) -> None:
    prev = follow_up(r.question, turns) if r.provider != "anthropic" else (turns or [None])[-1]
    if prev:
        r.context = f"{r.question} (follow-up to: {prev['question']})"


async def _plan(st: State, runtime: Runtime[OrchestratorRun]) -> dict:
    r = runtime.context
    plan = await r.make_plan(st.get("turns"))
    await r.announce(plan)
    return {"plan": _plain(plan)}


async def _gate(st: State, runtime: Runtime[OrchestratorRun]) -> dict:
    dq = await runtime.context.gate(st["plan"])
    if "data_analysis" in st["plan"]["agents"]:
        await runtime.context.em.node("data_analysis", "waiting_dep", "starts after the parallel specialists")
    return {"data_quality": _plain(dq)}


def _specialist(name: str):
    async def node(st: State, runtime: Runtime[OrchestratorRun]) -> dict:
        return {"outputs": {name: _plain(await runtime.context.specialist(name, st["plan"]))}}
    return node


async def _report(st: State, runtime: Runtime[OrchestratorRun]) -> dict:
    answer, redactions = await runtime.context.report(st["plan"])
    return {"answer": answer, "redactions": _plain(redactions)}


async def _review(st: State, runtime: Runtime[OrchestratorRun]) -> dict:
    r, plan = runtime.context, st["plan"]
    await r.review(plan, st["data_quality"], st["answer"], st["redactions"])
    return {"turns": [{"question": r.question, "agents": plan["agents"], "days": plan["days"], "wallet": plan["wallet"]}]}


@lru_cache(1)
def builder() -> StateGraph:
    g = StateGraph(State, context_schema=OrchestratorRun)
    g.add_node("plan", _plan)
    g.add_node("data_quality", _gate)
    for name in ALL_AGENTS:
        g.add_node(name, _specialist(name))
    g.add_node("join", lambda st: {})
    g.add_node("report", _report)
    g.add_node("review", _review)
    g.add_edge(START, "plan")
    g.add_conditional_edges("plan", lambda st: END if st["plan"].get("out_of_scope") else "data_quality", ["data_quality", END])
    g.add_conditional_edges("data_quality", lambda st: [a for a in PARALLEL if a in st["plan"]["agents"]], PARALLEL)
    for name in PARALLEL:
        g.add_edge(name, "join")
    g.add_conditional_edges("join", lambda st: "data_analysis" if "data_analysis" in st["plan"]["agents"] else "report",
                            ["data_analysis", "report"])
    g.add_edge("data_analysis", "report")
    g.add_edge("report", "review")
    g.add_edge("review", END)
    return g


@contextlib.asynccontextmanager
async def saver(cp) -> AsyncIterator[Any]:
    """A checkpointer next to the app's own store: SQLite locally, Postgres when FINAGENT_PG_DSN is set."""
    serde = JsonPlusSerializer(allowed_msgpack_modules=None)  # refuse to rebuild arbitrary classes from a stored checkpoint
    if hasattr(cp, "dsn"):
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row
        cp._exec("CREATE SCHEMA IF NOT EXISTS langgraph")
        async with await AsyncConnection.connect(cp.dsn, autocommit=True, prepare_threshold=0, row_factory=dict_row) as con:
            await con.execute("SET search_path TO langgraph")
            s = AsyncPostgresSaver(con, serde=serde)
            await s.setup()
            yield s
        return
    import aiosqlite
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
    async with aiosqlite.connect(cp.path.with_suffix(".langgraph.db")) as con:
        yield AsyncSqliteSaver(con, serde=serde)


def open_thread(cp, run_id: str, thread_id: str | None, user: str) -> str:
    """The conversation for a new run. A thread id is its first run's id; only the user who started it can continue it."""
    if thread_id:
        first = cp.conversation(thread_id)
        if not first or first["thread_id"] != thread_id or first["user"] != user:
            raise ConversationNotFound("unknown conversation")
        _check_free(thread_id)
    cp.link_conversation(run_id, thread_id or run_id, user)
    return thread_id or run_id


def reopen(link: dict, run_id: str, user: str) -> str:
    """The conversation of an interrupted run. Only its latest run can be resumed: a later question replaced the saved state."""
    if link["user"] != user:
        raise ConversationNotFound("unknown conversation")
    if link["latest_run"] != run_id:
        raise ConversationNotFound("this conversation has moved on; ask the question again")
    _check_free(link["thread_id"])
    return link["thread_id"]


def _check_free(thread_id: str) -> None:
    if thread_id in _active:
        raise ConversationBusy("this conversation is still answering the previous question")


async def run(r: OrchestratorRun) -> bool:
    """Run or resume one turn. False: the question was declined and `r.out` holds the reply."""
    _check_free(r.thread_id)
    _active.add(r.thread_id)
    try:
        async with saver(r.cp) as s:
            graph = builder().compile(checkpointer=s)
            config = {"configurable": {"thread_id": r.thread_id}, "recursion_limit": 12, "max_concurrency": None if r.parallel else 1}
            snap = await graph.aget_state(config)
            st, start = snap.values, {"run_id": r.run_id, "question": r.question, "outputs": NEW_TURN}
            _context(r, st.get("turns"))
            if r.resumed and st.get("run_id") == r.run_id:
                start = None
                if "plan" in st and "plan" not in snap.next:
                    # A finished sibling's result is saved with the step in progress, not yet in the state
                    done = st.get("outputs", {}) | {k: v for t in snap.tasks for k, v in ((t.result or {}).get("outputs") or {}).items()}
                    await r.em.node("orchestrator", "running", f"resuming run {r.run_id} from checkpoint ({len(done)} agents already done)")
                    if not await r.announce(st["plan"]):
                        return False
                    if "data_quality" in st:
                        await r.show_gate(st["data_quality"])
                    await r.restore(done)
                    if not snap.next:  # it had finished: show the saved answer again
                        await r.review(st["plan"], st["data_quality"], st["answer"], st["redactions"])
                        return True
            with tracing_context(enabled=False):  # traces go to MLflow; never to LangSmith, whatever the shell has set
                await graph.ainvoke(start, config, context=r, durability="sync")
            return not r.out.get("abstained")
    finally:
        _active.discard(r.thread_id)
