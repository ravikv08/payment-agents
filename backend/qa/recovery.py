"""Recovery gate: kill the server in the middle of a run, start it again, resume the run, and get the same answer."""
from __future__ import annotations

import sqlite3
import tempfile
import threading
import time
from pathlib import Path

import httpx

from qa.server import Server, events

QUESTION = "Give me a full health report for the last 7 days"


def main() -> int:
    with tempfile.TemporaryDirectory() as state:
        with Server(state) as s:
            expected = s.ask(QUESTION, pattern="orchestrator")[-1]["answer"]
        with Server(state, FINAGENT_SIM_TOOL_LATENCY_MS="400") as s:  # slow tools, so that the kill lands mid-run
            def doomed() -> None:
                try:
                    s.ask(QUESTION, pattern="orchestrator")
                except httpx.HTTPError:
                    pass  # the connection drops with the server
            t = threading.Thread(target=doomed)
            t.start()
            db = sqlite3.connect(Path(state) / "runs.db")
            done = "SELECT r.run_id, count(*) FROM runs r JOIN tasks t USING (run_id) WHERE r.status = 'running' AND t.status = 'succeeded' GROUP BY 1"
            for _ in range(200):
                if row := db.execute(done).fetchone():
                    break
                time.sleep(0.05)
            else:
                raise SystemExit("no specialist finished, so there was nothing to recover")
            s.kill()
            t.join()
        run_id = row[0]
        finished = dict(db.execute("SELECT task_id, attempts FROM tasks WHERE run_id = ? AND status = 'succeeded'", (run_id,)).fetchall())
        with Server(state) as s:
            final = events(httpx.post(f"{s.url}/api/runs/{run_id}/resume", timeout=120).text)[-1]
        after = dict(db.execute("SELECT task_id, attempts FROM tasks WHERE run_id = ?", (run_id,)).fetchall())
        db.close()
    same = final.get("answer") == expected
    kept = all(after[t] == n for t, n in finished.items())
    print(f"killed with {len(finished)} of {len(after)} specialists finished; same answer after resume: {same}; finished work not repeated: {kept}")
    return 0 if same and kept and len(finished) < len(after) else 1


if __name__ == "__main__":
    raise SystemExit(main())
