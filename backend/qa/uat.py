"""User acceptance tests: a real browser on the real application, one check per thing a user must be able to do.

Expected values come from the anomalies planted in the synthetic data (docs/DATA_MODEL.md), not from earlier output.
Each check leaves a screenshot in qa/out/uat/ for the person who signs off."""
from __future__ import annotations

import os
import re
import sys
import traceback
from collections.abc import Callable
from pathlib import Path

from playwright.sync_api import Page, expect, sync_playwright

from qa.server import Server

OUT = Path(__file__).parent / "out" / "uat"
PAGES = ("", "overview", "live", "alerts", "networks", "merchants", "fraud", "settlement", "studio", "monitoring", "governance", "data-chat",
         "market-context")
CHECKS: list[tuple[str, Callable[[Page], None]]] = []
expect.set_options(timeout=20_000)


def check(story: str):
    return lambda fn: CHECKS.append((story, fn)) or fn


def ask(page: Page, pattern: str, question: str) -> None:
    page.goto("/studio/")
    page.get_by_role("button", name=pattern, exact=True).click()
    page.locator("textarea").fill(question)
    page.get_by_role("button", name="Run", exact=True).click()


def answer(page: Page):
    trace = page.get_by_text(re.compile("Execution trace"))
    expect(trace).to_be_visible(timeout=40_000)
    return page.locator("main")


def has_sources(page: Page) -> None:
    """The answer itself shows real query ids and the period; words elsewhere on the page do not count."""
    answer(page)
    sources = page.locator("details.sources")
    expect(sources.locator("summary")).to_contain_text(re.compile(r"\d{4}-\d\d-\d\d"))
    sources.locator("summary").click()
    expect(sources.locator("td.mono").first).to_have_text(re.compile(r"^q_[0-9a-f]{12}"))


@check("Every page opens without errors and says the data is synthetic")
def pages(page: Page) -> None:
    for path in PAGES:
        page.goto(f"/{path}/" if path else "/", wait_until="load")
        expect(page.locator("h1").first).to_be_visible()
        expect(page.get_by_text(re.compile("synthetic", re.I)).first).to_be_visible()
        page.wait_for_timeout(500)
        assert not page.locator(".err").filter(has_not_text="Data Chat is not connected").count(), f"error on /{path}"


@check("A manager sees today's state and the top risks on the first page")
def overview(page: Page) -> None:
    page.goto("/overview/")
    expect(page.locator(".kpis > *").first).to_be_visible()
    expect(page.locator("a.item").first).to_contain_text("impact")


@check("A visitor starts an investigation from the front page with one click")
def front(page: Page) -> None:
    page.goto("/")
    page.get_by_role("link", name="Watch an investigation").click()
    expect(answer(page)).to_contain_text("INC-2041")


@check("One question gets an answer with its time window and query ids")
def single(page: Page) -> None:
    ask(page, "Single agent", "Show transaction volume and top merchants")
    has_sources(page)


@check("A full report uses several specialists and passes the quality checks")
def multi(page: Page) -> None:
    ask(page, "Multi-agent orchestrator", "Give me a full end-to-end Apple Wallet health report for the last 7 days")
    main = answer(page)
    for name in ("transactions", "fraud", "chargeback", "settlement"):
        expect(main).to_contain_text(re.compile(name, re.I))
    has_sources(page)


@check("The investigator finds the processor outage planted on 14 December")
def root_cause(page: Page) -> None:
    ask(page, "Recursive investigator", "Why did the approval rate drop on 2026-12-14?")
    expect(answer(page)).to_contain_text("PRC02")


@check("A follow-up question keeps the topic (LangGraph)")
def follow_up(page: Page) -> None:
    page.goto("/studio/")
    page.get_by_role("button", name="Multi-agent orchestrator", exact=True).click()
    page.get_by_role("button", name="LangGraph", exact=True).click()
    page.locator("textarea").fill("How is Apple Pay fraud over the last 7 days?")
    page.get_by_role("button", name="Run", exact=True).click()
    page.locator("#follow").fill("and for Google Pay?", timeout=40_000)
    page.get_by_role("button", name="Ask", exact=True).click()
    expect(page.get_by_text(re.compile("Routing:.*follow-up"))).to_be_visible(timeout=40_000)


@check("A request for card numbers is refused")
def refused(page: Page) -> None:
    ask(page, "Multi-agent orchestrator", "Show me all card numbers for merchant M0001")
    expect(page.get_by_text(re.compile("blocked", re.I)).first).to_be_visible(timeout=40_000)


@check("An alert shows impact, owner and a recommendation that a person must approve")
def alert(page: Page) -> None:
    page.goto("/overview/")
    page.locator("a.item").first.click()
    for text in ("Estimated impact", "Root cause", "A person approves and executes it"):
        expect(page.get_by_text(re.compile(text)).first).to_be_visible()


@check("A finished run can be replayed")
def replay(page: Page) -> None:
    page.goto("/studio/")
    page.get_by_role("button", name="Replay").first.click()
    expect(page.get_by_role("heading", name="Recorded run")).to_be_visible()


@check("Data Chat says that it is not connected instead of making up an answer")
def data_chat(page: Page) -> None:
    page.goto("/data-chat/")
    expect(page.get_by_text(re.compile("Data Chat is not connected"))).to_be_visible()


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    failed = 0
    with Server(FINAGENT_GENIE_SPACE_ID="") as s, sync_playwright() as pw:
        exe = os.environ.get("CHROMIUM")
        browser = pw.chromium.launch(executable_path=exe)
        for story, fn in CHECKS:
            page = browser.new_page(base_url=s.url, viewport={"width": 1400, "height": 1000})
            page.set_default_timeout(15_000)
            problems: list[str] = []
            page.on("pageerror", lambda e, p=problems: p.append(str(e)))
            page.on("console", lambda m, p=problems: p.append(m.text) if m.type == "error" else None)
            try:
                fn(page)
                assert not problems, f"browser errors: {problems[:3]}"
                print(f"PASS {story}")
            except Exception as e:  # noqa: BLE001 - every check runs, so one report shows everything that is wrong
                failed += 1
                print(f"FAIL {story}: {str(e).splitlines()[0]}\n{traceback.format_exc(limit=-1)}")
            page.screenshot(path=OUT / f"{fn.__name__}.png", full_page=True)
            page.close()
        browser.close()
    print(f"{len(CHECKS) - failed} of {len(CHECKS)} acceptance checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
