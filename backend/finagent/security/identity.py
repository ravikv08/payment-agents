"""Per-agent cryptographic identity with short-lived, scoped credentials.

Zero-trust mapping:
  never trust, always verify -> every tool call presents a signed token that the gateway verifies
  least privilege            -> the token's scope lists the only tools that agent may call
  assume breach              -> tokens expire (default 5 min) and are bound to one run_id, so a leaked
                                token is useless outside that run and window

Locally the tokens are HMAC-SHA256 signed. On Databricks each agent maps to its own service principal
whose Unity Catalog grants mirror the same scope (see databricks/sql/grants.sql), so the platform
enforces the boundary even if the app layer were compromised.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass

from finagent.config import SETTINGS


class AuthError(PermissionError):
    pass


@dataclass(frozen=True)
class ScopedToken:
    agent: str
    run_id: str
    tools: tuple[str, ...]
    exp: float
    raw: str


def _sign(payload: bytes, secret: str) -> str:
    return base64.urlsafe_b64encode(hmac.new(secret.encode(), payload, hashlib.sha256).digest()).decode().rstrip("=")


def issue_token(agent: str, run_id: str, tools: list[str], ttl: int | None = None, secret: str | None = None) -> ScopedToken:
    secret = secret or SETTINGS.token_secret
    exp = time.time() + (ttl if ttl is not None else SETTINGS.token_ttl_seconds)
    body = {"sub": agent, "run": run_id, "scope": sorted(tools), "exp": exp}
    payload = base64.urlsafe_b64encode(json.dumps(body, sort_keys=True).encode()).decode().rstrip("=")
    raw = f"{payload}.{_sign(payload.encode(), secret)}"
    return ScopedToken(agent, run_id, tuple(sorted(tools)), exp, raw)


def verify_token(raw: str, secret: str | None = None) -> ScopedToken:
    secret = secret or SETTINGS.token_secret
    try:
        payload, sig = raw.split(".")
    except ValueError as e:
        raise AuthError("malformed token") from e
    if not hmac.compare_digest(sig, _sign(payload.encode(), secret)):
        raise AuthError("bad signature")
    body = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    if body["exp"] < time.time():
        raise AuthError("token expired")
    return ScopedToken(body["sub"], body["run"], tuple(body["scope"]), body["exp"], raw)
