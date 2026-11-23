from __future__ import annotations

import httpx

from ..models import Diagnosis, Outcome, RunInfo
from ..redact import Redactor


class SlackNotifier:
    name = "slack"

    def __init__(self, webhook_url: str, redactor: Redactor | None = None,
                 client: httpx.Client | None = None):
        self.url = webhook_url
        self.redactor = redactor or Redactor()
        self.http = client or httpx.Client(timeout=15)

    def build_payload(self, run: RunInfo, d: Diagnosis, outcome: Outcome, url: str = "") -> dict:
        action = {Outcome.PR: f"PR opened: {url}", Outcome.COMMENT: f"Diagnosis posted: {url}",
                  Outcome.NONE: "No action taken"}[outcome]
        head = f":mag: *sherlog* looked into a failed build of `{run.ref.repo}` (<{run.url}|run #{run.ref.run_id}>)\n"
        plain = f"{d.summary}\n\n" if d.summary else ""
        text = (f"{head}{plain}"
                f"*Type:* {d.failure_type.value}  *Confidence:* {d.confidence:.0%}  *Risk:* {d.risk.value}\n"
                f"*Technical root cause:* {d.root_cause}\n{action}")
        return {"text": self.redactor.redact(text)}

    def notify(self, run: RunInfo, diagnosis: Diagnosis, outcome: Outcome, url: str = "") -> None:
        r = self.http.post(self.url, json=self.build_payload(run, diagnosis, outcome, url))
        r.raise_for_status()
