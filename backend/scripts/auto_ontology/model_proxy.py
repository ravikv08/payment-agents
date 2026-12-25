"""Local OpenAI-compatible proxy to the workspace's model endpoints, so third-party tools never hold the Databricks token.

    python scripts/auto_ontology/model_proxy.py --port 8811

Listens on 127.0.0.1 only and forwards just two routes, chat completions and embeddings, to an allow-list of endpoints.
Callers present a random key (FINAGENT_MODEL_PROXY_KEY). Token counts are written to --usage as JSON lines; prompts are not
logged. The workspace rate-limits embeddings by volume, so they go out one small batch at a time, with a pause on 429."""
from __future__ import annotations

import argparse
import hmac
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests
from databricks.sdk import WorkspaceClient

ALLOWED = {"databricks-gpt-oss-120b": "chat", "databricks-gte-large-en": "embeddings"}
ROUTES = {"/v1/chat/completions": "chat", "/v1/embeddings": "embeddings"}
DROP = {"model", "encoding_format", "user", "store", "parallel_tool_calls"}  # not accepted by the workspace endpoints
EMBED_BATCH, EMBED_GAP_S, BACKOFF_S = 4, 1.0, (5, 10, 20, 40, 60)
_lock, _embed_lock = threading.Lock(), threading.Lock()


class Upstream(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def make_call(cfg, sleep=time.sleep):
    """POST to a workspace endpoint, waiting out rate limits here so a caller with few retries does not give up."""
    def call(name: str, payload: dict) -> dict:
        for wait in (*BACKOFF_S, None):
            r = requests.post(f"{cfg.host}/serving-endpoints/{name}/invocations", headers=cfg.authenticate(), json=payload,
                              timeout=180)
            if r.ok:
                return r.json()
            if r.status_code != 429 or wait is None:
                raise Upstream(r.status_code, r.text[:300])
            sleep(wait)
        raise AssertionError("unreachable")
    return call


def make_embed(call, sleep=time.sleep):
    cache: dict[tuple[str, str], list[float]] = {}

    def embed(name: str, texts: list[str]) -> dict:
        tokens = 0
        with _embed_lock:
            todo = [t for t in dict.fromkeys(texts) if (name, t) not in cache]
            for i in range(0, len(todo), EMBED_BATCH):
                batch = todo[i:i + EMBED_BATCH]
                resp = call(name, {"input": batch})
                tokens += (resp.get("usage") or {}).get("prompt_tokens", 0)
                cache.update({(name, batch[d["index"]]): d["embedding"] for d in resp["data"]})
                sleep(EMBED_GAP_S)
        data = [{"object": "embedding", "index": i, "embedding": cache[(name, t)]} for i, t in enumerate(texts)]
        return {"object": "list", "model": name, "data": data, "usage": {"prompt_tokens": tokens, "total_tokens": tokens}}
    return embed


def endpoint_name(model: str) -> str:
    return "databricks-" + model.split("/")[-1].removeprefix("databricks-")


def flatten(resp: dict) -> dict:
    """Reasoning models can return content as typed parts; OpenAI clients expect a string."""
    for c in resp.get("choices", []):
        parts = c.get("message", {}).get("content")
        if isinstance(parts, list):
            c["message"]["content"] = "".join(p.get("text", "") for p in parts if p.get("type") == "text")
    return resp


def make_handler(call, key: str, usage_path: str | None):
    embed = make_embed(call)

    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, body: dict) -> None:
            raw = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self) -> None:  # noqa: N802 - http.server API
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            if not hmac.compare_digest(self.headers.get("Authorization", ""), f"Bearer {key}"):
                return self._send(401, {"error": {"message": "bad proxy key"}})
            kind, name = ROUTES.get(self.path), endpoint_name(str(body.get("model", "")))
            if kind is None or ALLOWED.get(name) != kind:
                return self._send(403, {"error": {"message": f"{self.path} with {name} is not allowed"}})
            if body.get("stream"):
                return self._send(400, {"error": {"message": "streaming is not supported"}})
            payload = {k: v for k, v in body.items() if k not in DROP}
            if "max_completion_tokens" in payload:
                payload["max_tokens"] = payload.pop("max_completion_tokens")
            t0 = time.perf_counter()
            try:
                if kind == "embeddings":
                    texts = body.get("input") or []
                    resp = embed(name, [texts] if isinstance(texts, str) else texts)
                else:
                    resp = flatten(call(name, payload))
            except (Upstream, requests.RequestException) as e:  # relayed: the caller decides whether to retry
                status = getattr(e, "status", 502)
                self._log(name, status, t0, {})
                return self._send(status, {"error": {"message": f"{type(e).__name__}: {str(e)[:300]}"}})
            self._log(name, 200, t0, resp.get("usage") or {})
            self._send(200, resp)

        def _log(self, name: str, status: int, t0: float, usage: dict) -> None:
            if usage_path:
                rec = {"endpoint": name, "status": status, "ms": round((time.perf_counter() - t0) * 1000),
                       "prompt_tokens": usage.get("prompt_tokens", 0), "completion_tokens": usage.get("completion_tokens", 0)}
                with _lock, open(usage_path, "a") as f:
                    f.write(json.dumps(rec) + "\n")

        def log_message(self, *_a) -> None:
            pass

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=8811)
    ap.add_argument("--usage")
    a = ap.parse_args()
    key = os.environ["FINAGENT_MODEL_PROXY_KEY"]
    ThreadingHTTPServer(("127.0.0.1", a.port), make_handler(make_call(WorkspaceClient().config), key, a.usage)).serve_forever()


if __name__ == "__main__":
    main()
