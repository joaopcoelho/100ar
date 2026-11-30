"""Minimal Messages API client (stdlib only) with JSON (structured) outputs and token accounting.

Claude Sonnet/Opus 5.5 reject forced tool use (tool_choice "tool"/"any"), so each step asks for
a JSON reply matching a schema via output_config.format (structured outputs).
"""
from __future__ import annotations

import base64
import copy
import json
import os
import time
import urllib.error
import urllib.request

API = "https://api.anthropic.com/v1/messages"


class Budget(Exception):
    pass


class Claude:
    def __init__(self, model: str, max_input_tokens: int = 600_000, log=None):
        self.key = os.environ["ANTHROPIC_API_KEY"]
        self.model = model
        self.max_input = max_input_tokens
        self.usage: list[dict] = []
        self.log = log  # callable(step, request, response) for debugging artifacts

    @property
    def input_tokens(self) -> int:
        return sum(u["input_tokens"] for u in self.usage)

    @property
    def output_tokens(self) -> int:
        return sum(u["output_tokens"] for u in self.usage)

    def call(self, step: str, system: str, content: list, tool: dict, max_tokens: int = 8000, model: str | None = None) -> dict:
        """Send one user turn and get back JSON matching tool["input_schema"]."""
        if self.input_tokens > self.max_input:
            raise Budget(f"input token budget {self.max_input} exceeded before {step}")
        schema = strict_schema(tool["input_schema"])
        for attempt in (1, 2):
            body = {
                "model": model or self.model,
                "max_tokens": max_tokens,
                "system": system + f"\n\nTask: {tool['description']}",
                "messages": [{"role": "user", "content": content}],
                "output_config": {"format": {"type": "json_schema", "schema": schema}},
            }
            data = self._post(body)
            u = data.get("usage", {})
            self.usage.append({"step": step, "model": body["model"],
                               "input_tokens": u.get("input_tokens", 0), "output_tokens": u.get("output_tokens", 0)})
            if self.log:
                self.log(step if attempt == 1 else f"{step}-retry", {k: v for k, v in body.items() if k != "messages"}, data)
            stop = data.get("stop_reason")
            if stop == "max_tokens" and attempt == 1:
                max_tokens *= 2
                continue
            if stop == "refusal":
                raise RuntimeError(f"{step}: model refused")
            txt = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
            try:
                return json.loads(txt)
            except json.JSONDecodeError as e:
                raise RuntimeError(f"{step}: reply is not JSON (stop_reason={stop}): {txt[:300]}") from e
        raise RuntimeError(f"{step}: reply truncated at {max_tokens} tokens")

    def _post(self, body: dict, tries: int = 5) -> dict:
        payload = json.dumps(body).encode()
        headers = {"x-api-key": self.key, "anthropic-version": "2023-06-01", "content-type": "application/json"}
        for i in range(tries):
            req = urllib.request.Request(API, data=payload, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=600) as r:
                    return json.loads(r.read())
            except urllib.error.HTTPError as e:
                msg = e.read().decode(errors="replace")[:500]
                if e.code in (429, 500, 502, 503, 529) and i < tries - 1:
                    time.sleep(min(60, 5 * 2 ** i))
                    continue
                raise RuntimeError(f"API {e.code}: {msg}") from None
            except (urllib.error.URLError, TimeoutError):
                if i < tries - 1:
                    time.sleep(10)
                    continue
                raise
        raise RuntimeError("unreachable")


def image(jpeg: bytes) -> dict:
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(jpeg).decode()}}


def text(s: str) -> dict:
    return {"type": "text", "text": s}


_UNSUPPORTED = ("minimum", "maximum", "minItems", "maxItems", "minLength", "maxLength", "exclusiveMinimum", "exclusiveMaximum")


def strict_schema(schema: dict) -> dict:
    """Make a schema acceptable to structured outputs: additionalProperties false on every object,
    numeric/length limits moved into the description (our own code enforces them)."""
    s = copy.deepcopy(schema)

    def walk(node):
        if isinstance(node, dict):
            limits = {k: node.pop(k) for k in _UNSUPPORTED if k in node}
            if limits:
                note = ", ".join(f"{k} {v}" for k, v in limits.items())
                node["description"] = (node.get("description", "") + f" ({note})").strip()
            t = node.get("type")
            if t == "object" or (isinstance(t, list) and "object" in t) or "properties" in node:
                node["additionalProperties"] = False
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(s)
    return s
