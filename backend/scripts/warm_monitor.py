"""Run the alert monitor's first catch-up and save its state, so a new server starts with a complete alert list."""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.api_v1 import _catch_up  # noqa: E402

asyncio.run(_catch_up())
