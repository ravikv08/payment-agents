"""Quick-start gate: install into an empty environment with the README's own line, then ask a question and a follow-up.

The other gates run on the lock file, which holds every optional package, so they cannot see one that a new user would miss."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import venv
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]


def main() -> int:
    target = re.search(r'^pip install -e "(\.\[[\w,]+\])"$', (BACKEND.parent / "README.md").read_text(), re.M)
    if not target:
        print("the README has no install line of the form: pip install -e \".[dev]\"")
        return 1
    with tempfile.TemporaryDirectory() as d:
        venv.create(d, with_pip=True)
        py = str(Path(d) / ("Scripts" if os.name == "nt" else "bin") / "python")
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "VIRTUAL_ENV")} | {"FINAGENT_LLM": "standin", "FINAGENT_DATA_BACKEND": "local"}
        for step in (["-m", "pip", "install", "-q", "--disable-pip-version-check", "-e", target[1]],
                     ["-c", "import app.main"],
                     ["scripts/trace_request.py", "How is Apple Pay fraud over the last 7 days?", "--then", "and for Google Pay?"]):
            r = subprocess.run([py, *step], cwd=BACKEND, env=env, capture_output=True, text=True)
            if r.returncode:
                print(r.stdout[-3000:], r.stderr[-3000:], sep="\n")
                return 1
    if "kept from the earlier question" not in r.stdout:
        print(r.stdout[-3000:])
        return 1
    print(f"pip install -e {target[1]}: the server loads, and a question and its follow-up are answered")
    return 0


if __name__ == "__main__":
    sys.exit(main())
