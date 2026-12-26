"""Start the real API on a free port with its own run state, so a gate never touches the developer's data."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]


class Server:
    def __init__(self, state: str | None = None, **env: str) -> None:
        self._tmp = tempfile.TemporaryDirectory() if state is None else None
        self.state = Path(state or self._tmp.name)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.env = os.environ | {"FINAGENT_LLM": "standin", "FINAGENT_DATA_BACKEND": "local", "FINAGENT_TRACING": "0",
                                 "FINAGENT_SQLITE_PATH": str(self.state / "runs.db"), "FINAGENT_AUDIT_LOG": str(self.state / "audit.jsonl")} | env

    def __enter__(self) -> "Server":
        self.log = (self.state / "server.log").open("ab")
        self.proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(self.port), "--log-level", "warning"],
                                     cwd=ROOT, env=self.env, stdout=self.log, stderr=self.log)
        for _ in range(240):
            if self.proc.poll() is not None:
                break
            try:
                if httpx.get(self.url + "/api/ready", timeout=2).status_code == 200:
                    return self
            except httpx.HTTPError:
                pass
            time.sleep(0.25)
        tail = (self.state / "server.log").read_text()[-3000:]
        self.__exit__()
        raise RuntimeError("the server did not become ready:\n" + tail)

    def kill(self) -> None:
        """Like a crash: no shutdown code runs."""
        self.proc.kill()
        self.proc.wait()

    def __exit__(self, *_) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(20)
            except subprocess.TimeoutExpired:
                self.kill()
        self.log.close()
        if self._tmp:
            self._tmp.cleanup()

    def ask(self, question: str, **body) -> list[dict]:
        r = httpx.post(self.url + "/api/ask", json={"question": question, **body}, timeout=120)
        r.raise_for_status()
        return events(r.text)


def events(text: str) -> list[dict]:
    return [json.loads(x[6:]) for x in text.splitlines() if x.startswith("data: ")]
