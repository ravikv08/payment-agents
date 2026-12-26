"""The front page states figures as fixed text. They must be what the investigator answers on the bundled data."""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

from finagent.agents.investigator import investigate
from finagent.events import Emitter

PAGE = (Path(__file__).resolve().parents[2] / "frontend" / "app" / "page.tsx").read_text()


def test_front_page_figures_come_from_a_real_investigation():
    question = re.search(r'OUTAGE = "(.+?)"', PAGE)[1]
    em = Emitter("frontpage")
    out = asyncio.run(investigate(question, day="2026-12-14", emitter=em))
    answer = out["answer"]
    steps = PAGE[PAGE.index("const STEPS"):PAGE.index("const SPLITS")]
    figures = re.findall(r"\d+(?:\.\d+)?%|\d\d:\d\d|PRC\d+|INC-\d+", steps)
    assert len(figures) >= 10 and all(f in answer for f in figures), [f for f in figures if f not in answer]

    first = {}
    for e in em.log:
        if e["kind"] == "hypothesis" and e["depth"] == 1 and e["verdict"] != "testing":
            first[e["dimension"]] = [e["value"], e["verdict"], round(100 * e["share_of_change"])]
    splits = re.findall(r'\["(\w+)", "(\w+)", "(\w+)", (\d+)\]', PAGE[PAGE.index("const SPLITS"):PAGE.index("const PATTERNS")])
    assert {d.lower(): [v, verdict.lower(), int(n)] for d, v, verdict, n in splits} == first
    queries = {q for e in out["evidence"] for q in e["query_ids"]}
    assert f"<b>{first['processor'][2]}%</b>" in PAGE and f"found in {len(queries)} read-only queries" in PAGE
