from __future__ import annotations

from typing import Protocol

from ..models import Diagnosis, Outcome, RunInfo


class Notifier(Protocol):
    name: str

    def notify(self, run: RunInfo, diagnosis: Diagnosis, outcome: Outcome, url: str = "") -> None: ...
