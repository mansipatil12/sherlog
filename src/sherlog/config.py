"""Configuration: sherlog.yaml overlaid by SHERLOG_* environment variables.

Env var naming: SHERLOG_<SECTION>__<KEY>, e.g. SHERLOG_LLM__MODEL=gpt-4o.
Env always wins over the file.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field


class LLMConfig(BaseModel):
    provider: str = "anthropic"  # anthropic | openai | ollama
    model: str = "claude-sonnet-5-5"
    api_key_env: str = ""  # defaults per provider
    base_url: str = ""
    max_tokens: int = 4096


class AgentConfig(BaseModel):
    max_steps: int = 20
    max_seconds: int = 300
    max_tool_output_bytes: int = 12_000
    flaky_max_runs: int = 10  # cap on reruns per measure_flakiness call
    flaky_budget_seconds: int = 600  # wall-clock cap per measure_flakiness call


class FixConfig(BaseModel):
    enabled: bool = True
    min_confidence: float = 0.8
    max_files: int = 3
    max_changed_lines: int = 60
    comment_only_types: list[str] = ["secrets_permissions", "infra_ci_config", "flaky_test"]
    branch_prefix: str = "sherlog/fix-"
    verify: bool = True  # re-run the failing command in the sandbox with the patch applied; PR only if it passes
    verify_timeout_seconds: int = 300


class SandboxConfig(BaseModel):
    enabled: bool = True
    backend: str = "docker"
    image: str = "python:3.12-slim"
    allow_network: bool = False
    timeout_seconds: int = 120
    memory: str = "1g"
    cpus: str = "2"


class ProviderConfig(BaseModel):
    name: str = "github_actions"
    token_env: str = "GITHUB_TOKEN"
    api_url: str = "https://api.github.com"


class NotifierConfig(BaseModel):
    name: str = "slack"
    webhook_env: str = "SLACK_WEBHOOK_URL"


class SimilarConfig(BaseModel):
    enabled: bool = True
    min_similarity: float = 0.85  # 1.0 = identical normalized error line
    max_hints: int = 3
    lookback: int = 300  # most recent investigations of the repo to compare against
    min_confidence: float = 0.5  # ignore past diagnoses the agent itself was unsure about


class CalibrationConfig(BaseModel):
    target_precision: float = 0.9  # share of opened PRs we want to see merged
    min_samples: int = 10  # resolved (merged/closed) PRs needed before recommending anything


class SummaryConfig(BaseModel):
    enabled: bool = True
    use_llm: bool = True  # False = always use the deterministic template (no extra model call)


class ChatConfig(BaseModel):
    store_transcript: bool = True  # keep the (redacted) agent transcript so you can ask questions later
    max_transcript_kb: int = 300
    max_history_turns: int = 10
    max_question_chars: int = 2000


class Config(BaseModel):
    llm: LLMConfig = Field(default_factory=LLMConfig)
    agent: AgentConfig = Field(default_factory=AgentConfig)
    fix: FixConfig = Field(default_factory=FixConfig)
    sandbox: SandboxConfig = Field(default_factory=SandboxConfig)
    similar: SimilarConfig = Field(default_factory=SimilarConfig)
    calibration: CalibrationConfig = Field(default_factory=CalibrationConfig)
    summary: SummaryConfig = Field(default_factory=SummaryConfig)
    chat: ChatConfig = Field(default_factory=ChatConfig)
    provider: ProviderConfig = Field(default_factory=ProviderConfig)
    notifiers: list[NotifierConfig] = Field(default_factory=list)
    history_runs: int = 10
    db_path: str = "~/.sherlog/sherlog.db"
    extra_redact_patterns: list[str] = Field(default_factory=list)


def _set_nested(d: dict[str, Any], keys: list[str], value: Any) -> None:
    for k in keys[:-1]:
        d = d.setdefault(k, {})
    d[keys[-1]] = value


def _coerce(v: str) -> Any:
    try:
        return yaml.safe_load(v)
    except yaml.YAMLError:
        return v


def env_overrides(environ: dict[str, str] | None = None) -> dict[str, Any]:
    environ = os.environ if environ is None else environ
    out: dict[str, Any] = {}
    for k, v in environ.items():
        if not k.startswith("SHERLOG_") or k in ("SHERLOG_CONFIG",):
            continue
        keys = k[len("SHERLOG_"):].lower().split("__")
        _set_nested(out, keys, _coerce(v))
    return out


def _merge(a: dict, b: dict) -> dict:
    for k, v in b.items():
        if isinstance(v, dict) and isinstance(a.get(k), dict):
            _merge(a[k], v)
        else:
            a[k] = v
    return a


def load_config(path: str | Path | None = None, environ: dict[str, str] | None = None) -> Config:
    environ = os.environ if environ is None else environ
    path = path or environ.get("SHERLOG_CONFIG") or "sherlog.yaml"
    data: dict[str, Any] = {}
    p = Path(path)
    if p.exists():
        data = yaml.safe_load(p.read_text()) or {}
    _merge(data, env_overrides(environ))
    return Config.model_validate(data)
