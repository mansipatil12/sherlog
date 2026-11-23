"""Ollama via its OpenAI-compatible endpoint (http://localhost:11434/v1)."""
from __future__ import annotations

import httpx

from .openai import OpenAIClient


class OllamaClient(OpenAIClient):
    def __init__(self, model: str, base_url: str = "", max_tokens: int = 4096,
                 client: httpx.Client | None = None, **_: object):
        super().__init__(model, api_key="ollama", base_url=base_url or "http://localhost:11434/v1",
                         max_tokens=max_tokens, client=client, require_key=False)
