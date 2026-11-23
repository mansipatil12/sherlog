"""Step 2: collect context (logs, diff, workflow YAML, run history, flakiness)."""
from __future__ import annotations

import re

from .config import Config
from .models import Context, RunRef
from .providers.base import CIProvider

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_TS = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+Z ", re.M)
_ERR = re.compile(r"(?i)(error|failed|failure|traceback|exception|fatal|##\[error\])")


def clean_log(text: str) -> str:
    return _TS.sub("", _ANSI.sub("", text))


def signature(log: str) -> str:
    """Normalized first error line, stable across runs (numbers/hashes/paths collapsed)."""
    for line in clean_log(log).splitlines():
        if _ERR.search(line) and "##[group]" not in line:
            s = re.sub(r"0x[0-9a-f]+|\b[0-9a-f]{7,40}\b", "<h>", line.strip(), flags=re.I)
            s = re.sub(r"\d+(\.\d+)*", "N", s)
            return s[:200]
    return ""


def flaky_score(conclusions: list[str], current: str = "failure") -> float:
    """Share of adjacent run pairs (newest first) whose result flips. 0 = stable, 1 = alternating."""
    seq = [c for c in [current, *conclusions] if c in ("success", "failure")]
    if len(seq) < 3:
        return 0.0
    flips = sum(1 for a, b in zip(seq, seq[1:]) if a != b)
    return round(flips / (len(seq) - 1), 2)


def trim_log(log: str, limit: int = 60_000) -> str:
    if len(log) <= limit:
        return log
    head, tail = limit // 4, limit * 3 // 4  # failures are usually at the end
    return log[:head] + "\n...[log truncated]...\n" + log[-tail:]


def collect_context(provider: CIProvider, ref: RunRef, cfg: Config) -> Context:
    run = provider.get_run(ref)
    job, log = provider.get_failed_log(ref)
    run.job = job
    history = provider.list_runs(ref, run, cfg.history_runs, branch=None)
    sigs: dict[str, str] = {}
    for h in history:
        if h.conclusion == "failure":
            sigs[h.ref.run_id] = signature(provider.get_run_log_for_signature(h.ref))
    ctx = Context(
        run=run, log=clean_log(log), diff=provider.get_commit_diff(ref.repo, run.sha),
        workflow_yaml=provider.get_workflow_yaml(ref, run), history=history,
        history_signatures=sigs, flaky_score=flaky_score([h.conclusion for h in history]),
        default_branch=provider.default_branch(ref.repo),
    )
    return ctx
