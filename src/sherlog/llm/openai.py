"""OpenAI chat-completions client. Also serves any OpenAI-compatible endpoint
(vLLM, LM Studio, Azure-style gateways) via base_url, and is the base for Ollama."""
from __future__ import annotations

import json
import os
from typing import Any

import httpx

from .base import LLMError, LLMResponse, ToolCall, ToolSpec


class OpenAIClient:
    def __init__(self, model: str, api_key: str | None = None, base_url: str = "",
                 max_tokens: int = 4096, client: httpx.Client | None = None,
                 require_key: bool = True):
        self.model = model
        self.api_key = api_key or os.environ.get("OPENAI_API_KEY", "")
        self.base_url = (base_url or "https://api.openai.com/v1").rstrip("/")
        self.max_tokens = max_tokens
        self.require_key = require_key
        self.http = client or httpx.Client(timeout=300)

    @staticmethod
    def convert_messages(system: str, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = [{"role": "system", "content": system}]
        for m in messages:
            if m["role"] == "assistant":
                msg: dict[str, Any] = {"role": "assistant", "content": m.get("content") or None}
                tcs = [ToolCall.model_validate(t) for t in m.get("tool_calls") or []]
                if tcs:
                    msg["tool_calls"] = [{"id": t.id, "type": "function",
                                          "function": {"name": t.name, "arguments": json.dumps(t.arguments)}}
                                         for t in tcs]
                out.append(msg)
            elif m["role"] == "tool":
                out.append({"role": "tool", "tool_call_id": m["tool_call_id"], "content": m["content"]})
            else:
                out.append({"role": "user", "content": m["content"]})
        return out

    def chat(self, system: str, messages: list[dict[str, Any]],
             tools: list[ToolSpec] | None = None) -> LLMResponse:
        if self.require_key and not self.api_key:
            raise LLMError("OPENAI_API_KEY is not set")
        body: dict[str, Any] = {"model": self.model, "messages": self.convert_messages(system, messages),
                                "max_tokens": self.max_tokens}
        if tools:
            body["tools"] = [{"type": "function", "function": {
                "name": t.name, "description": t.description, "parameters": t.input_schema}} for t in tools]
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        r = self.http.post(f"{self.base_url}/chat/completions", json=body, headers=headers)
        if r.status_code >= 400:
            raise LLMError(f"LLM API error {r.status_code}: {r.text[:300]}")
        data = r.json()
        msg = data["choices"][0]["message"]
        calls = []
        for i, tc in enumerate(msg.get("tool_calls") or []):
            raw = tc["function"].get("arguments") or "{}"
            try:
                args = json.loads(raw) if isinstance(raw, str) else raw
            except json.JSONDecodeError:
                args = {}
            calls.append(ToolCall(id=tc.get("id") or f"call_{i}", name=tc["function"]["name"], arguments=args))
        u = data.get("usage", {})
        return LLMResponse(text=msg.get("content") or "", tool_calls=calls,
                           input_tokens=u.get("prompt_tokens", 0), output_tokens=u.get("completion_tokens", 0))
