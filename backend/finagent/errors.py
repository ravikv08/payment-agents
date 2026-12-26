"""What a user may read about a failure. Exception text can carry SQL, table names or hosts, so only a UserError's message
reaches a response or an answer; anything else shows its type, and the details go to the server log."""
from __future__ import annotations

import logging
import re

log = logging.getLogger("finagent")
_DETAIL = re.compile(r"(\b\w*(?:Error|Exception|Violation|Interrupt|Exit)\b):.*", re.S)


class UserError(Exception):
    """A problem the user can act on. The message is written for them."""


class ConversationNotFound(UserError, LookupError):
    pass


class ConversationBusy(UserError, RuntimeError):
    pass


class BadRequest(UserError, ValueError):
    pass


def public(e: BaseException, where: str) -> str:
    if isinstance(e, UserError):
        return str(e)
    log.error("%s failed", where, exc_info=e)
    return type(e).__name__


def without_detail(text: str | None) -> str | None:
    """Cut a stored "SomeError: detail" down to the error type."""
    return _DETAIL.sub(r"\1", text) if text else text
