"""What the model sees of a tool call. The gateway result stays complete for the evidence trail, the grounding check, the
downstream agents and the UI; only the copy that enters Claude's context is shaped here (docs/TOOL_DESIGN.md).

- concise (default): long lists shortened, cents dropped where the USD figure is present, evidence cut to what is cited
- detailed: everything
- both: a hard size cap. Whatever is left out is announced in `_notes` with the call that would return it, because a
  silent cut reads as "there is nothing else"
"""
from __future__ import annotations

import json
from typing import Any

from finagent.config import SETTINGS
from finagent.tools.registry import RESPONSE_FORMAT, Tool, ToolInputError

NARROWING = ("days", "limit", "filters", "wallet")


def render(view: dict) -> str:
    return json.dumps(view, separators=(",", ":"), ensure_ascii=False, default=str)


def split_format(args: dict) -> tuple[dict, str]:
    """Separate the presentation argument from the tool arguments; the gateway never sees response_format."""
    fmt = args.get("response_format", "concise")
    if fmt not in RESPONSE_FORMAT["enum"]:
        raise ToolInputError(f"response_format={fmt!r} is not allowed; use 'concise' or 'detailed'")
    return {k: v for k, v in args.items() if k != "response_format"}, fmt


def _prune(v: Any, drop: tuple[str, ...]) -> Any:
    if isinstance(v, dict):
        return {k: _prune(x, drop) for k, x in v.items()
                if k not in drop and not (k.endswith("_minor") and k.removesuffix("_minor") + "_usd" in v)}
    return [_prune(x, drop) for x in v] if isinstance(v, list) else v


def _keep(rows: list, end: str, n: int) -> list:
    return rows[-n:] if end == "tail" else rows[:n]


def model_view(tool: Tool, result: dict, fmt: str = "concise", max_chars: int | None = None) -> dict:
    cap = max_chars or SETTINGS.max_tool_result_chars
    ev = result.get("_evidence", {})
    view = {k: v for k, v in result.items() if k != "_evidence"}
    if fmt == "concise":
        view = _prune(view, tool.concise_drop)
        ev = {k: ev[k] for k in ("query_ids", "window", "row_cap_hit") if k in ev}
    total = {k: len(v) for k, v in view.items() if isinstance(v, list)}
    if fmt == "concise":
        view.update({k: _keep(view[k], *rule) for k, rule in tool.concise_rows.items() if k in view})
    capped: set[str] = set()

    def finish() -> dict:
        notes = []
        for k, n in total.items():
            if len(view[k]) < n:
                end = tool.concise_rows.get(k, ("head", 0))[0]
                hint = (f"narrow the call ({', '.join(p for p in NARROWING if p in tool.input_schema['properties']) or 'no arguments'})"
                        if k in capped else "repeat with response_format='detailed'")
                notes.append(f"{k}: {'last' if end == 'tail' else 'first'} {len(view[k])} of {n} rows. For the rest, {hint}.")
        if ev.get("row_cap_hit"):
            notes.append(f"A query stopped at its limit of {ev['row_cap_hit']} rows, so totals may be too low. Use a smaller window or a filter.")
        return {**view, "_evidence": ev, **({"_notes": notes} if notes else {})}

    out = finish()
    while len(render(out)) > cap:
        k = max((k for k in total if len(view[k]) > 1), key=lambda k: len(render({k: view[k]})), default=None)
        if k is None:
            return {"_evidence": ev, "_notes": ["The result is too large to show. Narrow the call and try again."]}
        view[k] = _keep(view[k], tool.concise_rows.get(k, ("head", 0))[0], len(view[k]) // 2)
        capped.add(k)
        out = finish()
    return out


def describe_error(e: BaseException, tool_name: str) -> str:
    """Error text for the model: what went wrong and what to do next. Internal errors never include the exception text,
    which can carry SQL, table names or hosts; the full reason is in the audit log."""
    if isinstance(e, (ToolInputError, PermissionError)):
        return f"Error: {e}"
    if isinstance(e, TimeoutError):
        return (f"Error: {tool_name} timed out. Try once more with a smaller window or an added filter; if that fails, "
                "say this figure is unavailable.")
    if isinstance(e, ConnectionError):
        return f"Error: the data source is temporarily unavailable. Repeat the same {tool_name} call once; if it fails, say so."
    return (f"Error: {tool_name} failed inside the tool, not because of your arguments. Do not repeat the call. Continue with "
            "other evidence and say this figure is unavailable.")
