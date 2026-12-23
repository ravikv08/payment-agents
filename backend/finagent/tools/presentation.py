"""What the model sees of a tool call. The gateway result stays complete for the evidence trail, the grounding check, the
downstream agents and the UI; only the copy that enters Claude's context is shaped here (docs/TOOL_DESIGN.md).

- concise (default): long lists shortened, cents dropped where the USD figure is present, evidence cut to what is cited
- detailed: everything
- both: a hard size cap. Whatever is left out is announced in `_notes` with the call that would return it, because a
  silent cut reads as "there is nothing else"
"""
from __future__ import annotations

import copy
import json
from typing import Any

from finagent.config import SETTINGS
from finagent.security.gateway import POLICY_ERRORS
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


def _has(v: Any, key: str) -> bool:
    if isinstance(v, dict):
        return key in v or any(_has(x, key) for x in v.values())
    return isinstance(v, list) and any(_has(x, key) for x in v)


def _biggest_list(node: Any, label: str = "") -> tuple[dict, str, str] | None:
    """(parent, key, label) of the list to shorten next. When one row holds most of a list, look inside that row, so one
    very large row does not push out the others."""
    lists = [(node, k, f"{label}{k}") for k, v in node.items() if isinstance(v, list) and v]
    lists += [found for k, v in node.items() if isinstance(v, dict) and (found := _biggest_list(v, f"{label}{k}."))]
    if not lists:
        return None
    parent, key, name = max(lists, key=lambda x: len(render({"": x[0][x[1]]})))
    rows = parent[key]
    i = max(range(len(rows)), key=lambda i: len(render({"": rows[i]})))
    if isinstance(rows[i], dict) and 2 * len(render({"": rows[i]})) > len(render({"": rows})):
        inner = _biggest_list(rows[i], f"{name}[{i}].")
        if inner:
            return inner
    return (parent, key, name) if len(rows) > 1 else None


def model_view(tool: Tool, result: dict, fmt: str = "concise", max_chars: int | None = None) -> dict:
    cap = max_chars or SETTINGS.max_tool_result_chars
    ev = result.get("_evidence", {})
    view = {k: v for k, v in result.items() if k != "_evidence"}
    notes: dict[str, str] = {}  # what was left out -> how to get it
    narrow = f"narrow the call ({', '.join(p for p in NARROWING if p in tool.input_schema['properties']) or 'no arguments'})"

    def shorten(parent: dict, key: str, label: str, n: int, total: int, hint: str) -> None:
        end = tool.concise_rows.get(label, ("head", 0))[0]
        parent[key] = _keep(parent[key], end, n)
        notes[label] = f"{label}: {'last' if end == 'tail' else 'first'} {n} of {total} rows. For the rest, {hint}."

    if fmt == "concise":
        dropped = [k for k in tool.concise_drop if _has(view, k)]
        if dropped:
            notes[""] = f"Fields left out: {', '.join(dropped)}. To see them, repeat with response_format='detailed'."
        view = _prune(view, tool.concise_drop)
        ev = {k: ev[k] for k in ("query_ids", "window", "row_cap_hit") if k in ev}
        for k, (_, n) in tool.concise_rows.items():
            if len(view.get(k, [])) > n:
                shorten(view, k, k, n, len(view[k]), "repeat with response_format='detailed'")

    def finish() -> dict:
        out = list(notes.values())
        if ev.get("row_cap_hit"):
            out.append(f"A query stopped at its limit of {ev['row_cap_hit']} rows, so totals may be too low. Use a smaller window or a filter.")
        return {**view, "_evidence": ev, **({"_notes": out} if out else {})}

    if len(render(finish())) > cap:
        view = copy.deepcopy(view)  # the evidence copy is never modified
        totals = {k: len(v) for k, v in result.items() if isinstance(v, list)}
        while len(render(finish())) > cap and view:
            found = _biggest_list(view)
            if found:
                parent, key, label = found
                n = len(parent[key])
                shorten(parent, key, label, n // 2, totals.setdefault(label, n), narrow)
                for gone in [x for x in notes if x.startswith(f"{label}[") and int(x[len(label) + 1:].split("]")[0]) >= n // 2]:
                    del notes[gone]  # the row that note was about is no longer shown
            else:  # nothing left to shorten: give up the largest field, keep the small ones
                key = max(view, key=lambda k: len(render({k: view[k]})))
                del view[key]
                notes[key] = f"{key}: too large to show. To see it, {narrow}."
    return finish()


def describe_error(e: BaseException, tool_name: str) -> str:
    """Error text for the model: what went wrong and what to do next. Internal errors never include the exception text,
    which can carry SQL, table names or hosts; the full reason is in the audit log."""
    if isinstance(e, (ToolInputError, *POLICY_ERRORS)):
        return f"Error: {e}"
    if isinstance(e, TimeoutError):
        return (f"Error: {tool_name} timed out. Try once more with a smaller window or an added filter; if that fails, "
                "say this figure is unavailable.")
    if isinstance(e, ConnectionError):
        return f"Error: the data source is temporarily unavailable. Repeat the same {tool_name} call once; if it fails, say so."
    return (f"Error: {tool_name} failed inside the tool, not because of your arguments. Do not repeat the call. Continue with "
            "other evidence and say this figure is unavailable.")
