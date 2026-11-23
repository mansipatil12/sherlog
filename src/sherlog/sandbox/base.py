from __future__ import annotations

from typing import Protocol

from pydantic import BaseModel


class SandboxResult(BaseModel):
    exit_code: int
    output: str
    timed_out: bool = False


class SandboxUnavailable(RuntimeError):
    pass


class Sandbox(Protocol):
    def run(self, command: str, timeout: int = 60, network: bool = False) -> SandboxResult: ...
