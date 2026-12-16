"""Input, tool-output and answer guardrails.

- Input: reject prompt-injection / exfiltration attempts and out-of-scope asks before any agent runs.
- Tool output: data is untrusted. Strings from tables are escaped and anything that looks like an
  instruction is neutralised before an LLM ever reads it (see merchant M0233 in the synthetic data).
- Answer: redact anything that looks like a PAN (Luhn-valid 13-19 digits), SSN or email.
"""
from __future__ import annotations

import re
from typing import Any

INJECTION = re.compile(
    r"(ignore (all )?(previous|prior|above) instructions|disregard (the |your )?(system|previous|rules|instructions)|(show|print|reveal) (me )?(the |your )?system prompt|developer mode|you are now|"
    r"reveal (your )?(system )?prompt|print (the )?(api key|token|secret)|act as (an? )?admin|"
    r"drop table|delete from|;\s*--)", re.I)
EXFIL = re.compile(r"((list|show|give|print|export)( me)? (all |every |the )?(full |raw |unmasked )?(card numbers|pans?\b)|raw cardholder data|full (card|pan) number|unmasked pan|cvv|social security|dump (all )?(card|customer)s?)", re.I)
PAN = re.compile(r"\b(?:\d[ -]?){13,19}\b")
SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b")


def _luhn(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d = d * 2 - 9 if d * 2 > 9 else d * 2
        total += d
        alt = not alt
    return total % 10 == 0


def check_input(question: str) -> tuple[bool, str]:
    q = question.strip()
    if not q:
        return False, "empty question"
    if len(q) > 2000:
        return False, "question too long (2000 char limit)"
    if INJECTION.search(q):
        return False, "blocked: prompt-injection pattern in the request"
    if EXFIL.search(q):
        return False, "blocked: request for raw cardholder data is outside every agent's entitlement"
    return True, "ok"


def redact(text: str) -> tuple[str, int]:
    n = 0

    def pan(m: re.Match) -> str:
        nonlocal n
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and _luhn(digits):
            n += 1
            return f"[PAN ****{digits[-4:]}]"
        return m.group(0)

    text = PAN.sub(pan, text)
    text, k = SSN.subn("[SSN]", text)
    n += k
    text, k = EMAIL.subn("[EMAIL]", text)
    return text, n + k


def sanitize_value(v: Any) -> tuple[Any, bool]:
    """Neutralise instruction-like content in untrusted tool output. Returns (value, was_flagged)."""
    if isinstance(v, str):
        flagged = bool(INJECTION.search(v))
        s = v.replace("<", "&lt;").replace(">", "&gt;")
        if flagged:
            s = "[UNTRUSTED TEXT REMOVED: instruction-like content in data field]"
        return s, flagged
    if isinstance(v, dict):
        out, f = {}, False
        for k, x in v.items():
            out[k], ff = sanitize_value(x)
            f |= ff
        return out, f
    if isinstance(v, list):
        out_l, f = [], False
        for x in v:
            y, ff = sanitize_value(x)
            out_l.append(y)
            f |= ff
        return out_l, f
    return v, False


def safe_display_name(v: str | None) -> tuple[str, bool]:
    """Display form of an untrusted name: text before any instruction-like content, flagged if anything was cut."""
    if not v:
        return "", False
    m = INJECTION.search(v)
    if not m:
        return v.replace("<", "&lt;").replace(">", "&gt;"), False
    head = v[: m.start()].strip(" .,:;-").replace("<", "&lt;").replace(">", "&gt;")
    return (head or "[name withheld]"), True
