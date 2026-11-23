#!/usr/bin/env python
"""Download a failed job log, redact it, and save it under tests/fixtures/logs/.

usage: GITHUB_TOKEN=... python scripts/collect_fixture.py <run-url> <name>
"""
import os
import sys
from pathlib import Path

from sherlog.providers.github_actions import GitHubActionsProvider
from sherlog.redact import default_redactor

url, name = sys.argv[1], sys.argv[2]
p = GitHubActionsProvider(os.environ["GITHUB_TOKEN"])
_, log = p.get_failed_log(p.parse_run(url))
out = Path(__file__).parent.parent / "tests/fixtures/logs" / f"{name}.log"
out.write_text(default_redactor().redact(log))
print(f"wrote {out}; review it manually before committing, then add it to MANIFEST.yaml")
