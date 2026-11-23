from __future__ import annotations

import os

from ..config import LLMConfig
from .base import LLMClient, LLMError


def create_llm(cfg: LLMConfig) -> LLMClient:
    key = os.environ.get(cfg.api_key_env, "") if cfg.api_key_env else ""
    p = cfg.provider.lower()
    if p == "anthropic":
        from .anthropic import AnthropicClient
        return AnthropicClient(cfg.model, key or None, cfg.base_url, cfg.max_tokens)
    if p == "openai":
        from .openai import OpenAIClient
        return OpenAIClient(cfg.model, key or None, cfg.base_url, cfg.max_tokens)
    if p == "ollama":
        from .ollama import OllamaClient
        return OllamaClient(cfg.model, cfg.base_url, cfg.max_tokens)
    raise LLMError(f"Unknown LLM provider '{cfg.provider}' (expected anthropic, openai, ollama)")
