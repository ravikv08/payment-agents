"""Delete run history older than a retention period: questions, answers, events, saved state, memory and conversations.

    python scripts/purge_history.py --days 90            # shows what would go
    python scripts/purge_history.py --days 90 --apply

A conversation goes only when its newest question is old enough. Alerts and the audit log stay: they are the record of who did
what, and the audit log cannot lose a line without breaking its hash chain. Schedule this daily where the app is deployed."""
from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from finagent.memory.store import Memory  # noqa: E402
from finagent.runtime.checkpoints import get_checkpoints  # noqa: E402
from finagent.runtime.tasks import TaskStore  # noqa: E402

TABLES = ("tasks", "run_events", "checkpoints", "episodes", "findings", "conversations", "run_owners", "runs")  # runs last: a rerun finds the rest


def purge(days: float, apply: bool) -> dict:
    cp = get_checkpoints()
    Memory(cp), TaskStore(cp)  # create their tables where nothing has used them yet
    cutoff = time.time() - 86400 * days
    q = cp._q
    old = {r[0] for r in cp._exec(q("SELECT run_id FROM runs WHERE updated_at < ? AND status <> 'running'"), (cutoff,), True)}
    links = cp._exec("SELECT run_id, thread_id FROM conversations", (), True)
    active = {t for r, t in links if r not in old}
    old -= {r for r, t in links if t in active}
    threads = sorted({t for r, t in links if r in old})
    if apply and old:
        if threads:
            asyncio.run(_forget(cp, threads))
        for run_id in old:
            for t in TABLES:
                cp._exec(q(f"DELETE FROM {t} WHERE run_id = ?"), (run_id,))
    return {"runs": len(old), "conversations": len(threads), "deleted": bool(apply and old)}


async def _forget(cp, threads: list[str]) -> None:
    from finagent.agents.langgraph_engine import saver
    async with saver(cp) as state:
        for t in threads:
            await state.adelete_thread(t)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=float, required=True)
    ap.add_argument("--apply", action="store_true", help="delete; without it nothing changes")
    a = ap.parse_args()
    if a.days < 1:
        ap.error("--days must be at least 1")
    print(purge(a.days, a.apply))
