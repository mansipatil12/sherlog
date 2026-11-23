from __future__ import annotations

import os
from typing import Any

import httpx

from .base import LLMError, LLMResponse, ToolCall, ToolSpec


class AnthropicClient:
    def __init__(self, model: str, api_key: str | None = None, base_url: str = "",
                 max_tokens: int = 4096, client: httpx.Client | None = None):
        self.model = model
        self.api_key = api_key or os.environ.get("ANTHROPIC_API_KEY", "")
        self.base_url = (base_url or "https://api.anthropic.com").rstrip("/")
        self.max_tokens = max_tokens
        self.http = client or httpx.Client(timeout=120)

    @staticmethod
    def convert_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for m in messages:
            role = m["role"]
            if role == "user":
                out.append({"role": "user", "content": m["content"]})
            elif role == "assistant":
                blocks: list[dict[str, Any]] = []
                if m.get("content"):
                    blocks.append({"type": "text", "text": m["content"]})
                for tc in m.get("tool_calls") or []:
                    tc = ToolCall.model_validate(tc)
                    blocks.append({"type": "tool_use", "id": tc.id, "name": tc.name, "input": tc.arguments})
                out.append({"role": "assistant", "content": blocks})
            elif role == "tool":
                block = {"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": m["content"]}
                # Consecutive tool results must share one user turn.
                if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list):
                    out[-1]["content"].append(block)
                else:
                    out.append({"role": "user", "content": [block]})
        return out

    def chat(self, system: str, messages: list[dict[str, Any]],
             tools: list[ToolSpec] | None = None) -> LLMResponse:
        if not self.api_key:
            raise LLMError("ANTHROPIC_API_KEY is not set")
        body: dict[str, Any] = {
            "model": self.model, "max_tokens": self.max_tokens, "system": system,
            "messages": self.convert_messages(messages),
        }
        if tools:
            body["tools"] = [{"name": t.name, "description": t.description,
                              "input_schema": t.input_schema} for t in tools]
        r = self.http.post(f"{self.base_url}/v1/messages", json=body, headers={
            "x-api-key": self.api_key, "anthropic-version": "2023-06-01"})
        if r.status_code >= 400:
            raise LLMError(f"Anthropic API error {r.status_code}: {r.text[:300]}")
        data = r.json()
        text, calls = "", []
        for b in data.get("content", []):
            if b["type"] == "text":
                text += b["text"]
            elif b["type"] == "tool_use":
                calls.append(ToolCall(id=b["id"], name=b["name"], arguments=b.get("input") or {}))
        u = data.get("usage", {})
        return LLMResponse(text=text, tool_calls=calls,
                           input_tokens=u.get("input_tokens", 0), output_tokens=u.get("output_tokens", 0))
