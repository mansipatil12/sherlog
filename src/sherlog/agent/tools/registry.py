"""Tool implementations. Every result is redacted and truncated before reaching the model."""
from __future__ import annotations

import fnmatch
import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ...context import signature
from ...flaky import interpret, wilson_interval
from ...models import Context, FlakyMeasurement, Hypothesis
from ...redact import Redactor
from ...sandbox.base import Sandbox, SandboxUnavailable


class ToolError(Exception):
    pass


@dataclass
class ToolEnv:
    ctx: Context
    repo_dir: Path | None
    redactor: Redactor
    sandbox: Sandbox | None = None
    max_bytes: int = 12_000
    hypotheses: list[Hypothesis] = field(default_factory=list)
    flaky_measurements: list[FlakyMeasurement] = field(default_factory=list)
    flaky_max_runs: int = 10
    flaky_budget_seconds: int = 600

    def safe_path(self, rel: str) -> Path:
        if self.repo_dir is None:
            raise ToolError("no repository checkout available")
        p = (self.repo_dir / rel).resolve()
        if self.repo_dir.resolve() not in p.parents and p != self.repo_dir.resolve():
            raise ToolError("path escapes repository")
        return p

    def git(self, *args: str) -> str:
        if self.repo_dir is None:
            raise ToolError("no repository checkout available")
        p = subprocess.run(["git", "-C", str(self.repo_dir), *args], capture_output=True, text=True, errors="replace")
        if p.returncode != 0:
            raise ToolError(p.stderr.strip()[:300] or "git failed")
        return p.stdout


def _window(lines: list[str], start: int | None, end: int | None) -> str:
    s = max((start or 1) - 1, 0)
    e = end if end else s + 200
    return "\n".join(f"{i + 1}: {l}" for i, l in enumerate(lines[s:e], start=s))


def read_logs(env: ToolEnv, start_line=None, end_line=None, pattern=None, context_lines=5, **_) -> str:
    lines = env.ctx.log.splitlines()
    if pattern:
        try:
            rx = re.compile(pattern, re.I)
        except re.error as e:
            raise ToolError(f"bad regex: {e}")
        n = min(int(context_lines), 50)
        hits = [i for i, l in enumerate(lines) if rx.search(l)]
        if not hits:
            return "no matches"
        keep: list[int] = []
        for i in hits[:20]:
            keep.extend(range(max(0, i - n), min(len(lines), i + n + 1)))
        out, last = [], -2
        for i in sorted(set(keep)):
            if i != last + 1:
                out.append("--")
            out.append(f"{i + 1}: {lines[i]}")
            last = i
        return f"{len(hits)} matching lines (showing up to 20)\n" + "\n".join(out)
    if start_line is None and end_line is None:  # default: tail, where errors usually are
        start_line = max(1, len(lines) - 150)
    return f"(log has {len(lines)} lines)\n" + _window(lines, start_line, end_line)


def grep_repo(env: ToolEnv, pattern: str, path_glob=None, ignore_case=False, max_results=50, **_) -> str:
    try:
        rx = re.compile(pattern, re.I if ignore_case else 0)
    except re.error as e:
        raise ToolError(f"bad regex: {e}")
    files = env.git("ls-files").splitlines()
    out: list[str] = []
    cap = min(int(max_results), 200)
    for f in files:
        if path_glob and not fnmatch.fnmatch(f, path_glob):
            continue
        p = env.safe_path(f)
        try:
            if p.stat().st_size > 1_000_000:
                continue
            text = p.read_text(errors="strict")
        except (UnicodeDecodeError, OSError):
            continue
        for i, line in enumerate(text.splitlines(), 1):
            if rx.search(line):
                out.append(f"{f}:{i}: {line.strip()[:200]}")
                if len(out) >= cap:
                    return "\n".join(out) + "\n[max_results reached]"
    return "\n".join(out) or "no matches"


def read_file(env: ToolEnv, path: str, start_line=None, end_line=None, ref=None, **_) -> str:
    if ref:
        env.safe_path(path)  # validate path shape
        text = env.git("show", f"{ref}:{path}")
    else:
        p = env.safe_path(path)
        if not p.is_file():
            raise ToolError(f"not a file: {path}")
        text = p.read_text(errors="replace")
    return _window(text.splitlines(), start_line, end_line)


def git_blame(env: ToolEnv, path: str, start_line=None, end_line=None, **_) -> str:
    env.safe_path(path)
    args = ["blame", "--date=short", "-w"]
    if start_line:
        args += ["-L", f"{start_line},{end_line or start_line + 20}"]
    args += [env.ctx.run.sha or "HEAD", "--", path]
    return env.git(*args)


def get_run_history(env: ToolEnv, limit=20, **_) -> str:
    rows = [f"flaky_score={env.ctx.flaky_score} (0 stable .. 1 alternating)"]
    for h in env.ctx.history[: min(int(limit), 50)]:
        sig = env.ctx.history_signatures.get(h.ref.run_id, "")
        rows.append(f"run {h.ref.run_id} {h.conclusion:8} {h.branch:20} {h.sha[:8]} {sig}")
    return "\n".join(rows)


def run_command_in_sandbox(env: ToolEnv, command: str, timeout_seconds=60, network=False, **_) -> str:
    if env.sandbox is None:
        raise ToolError("sandbox unavailable (Docker missing or disabled); investigate with read-only tools")
    try:
        r = env.sandbox.run(command, timeout=min(int(timeout_seconds), 300), network=bool(network))
    except SandboxUnavailable as e:
        raise ToolError(str(e))
    return f"exit_code={r.exit_code}{' (timed out)' if r.timed_out else ''}\n{r.output[-env.max_bytes:]}"


def measure_flakiness(env: ToolEnv, command: str, runs=5, timeout_seconds=120, network=False, **_) -> str:
    """Rerun a (narrow!) test command several times in the sandbox and report the observed failure rate."""
    if env.sandbox is None:
        raise ToolError("sandbox unavailable (Docker missing or disabled); cannot measure flakiness")
    n = max(1, min(int(runs), env.flaky_max_runs))
    deadline = time.monotonic() + env.flaky_budget_seconds
    done = failures = timeouts = 0
    sigs: dict[str, int] = {}
    for _i in range(n):
        if time.monotonic() > deadline:
            break
        try:
            r = env.sandbox.run(command, timeout=min(int(timeout_seconds), 300), network=bool(network))
        except SandboxUnavailable as e:
            raise ToolError(str(e))
        if r.timed_out:
            timeouts += 1
            continue
        done += 1
        if r.exit_code != 0:
            failures += 1
            s = signature(r.output) or f"exit code {r.exit_code}"
            sigs[s] = sigs.get(s, 0) + 1
    lo, hi = wilson_interval(failures, done)
    m = FlakyMeasurement(command=command, runs=done, failures=failures, timeouts=timeouts,
                         signatures=sigs, ci_low=lo, ci_high=hi)
    env.flaky_measurements.append(m)
    lines = [f"{done} completed reruns of `{command}`: {failures} failed "
             f"(rate {m.rate:.0%}, 95% CI {lo:.0%} to {hi:.0%})" + (f"; {timeouts} timed out" if timeouts else ""),
             interpret(m)]
    if len(sigs) > 0:
        lines.append("failure signatures: " + "; ".join(f"{c}x {s}" for s, c in sorted(sigs.items(), key=lambda kv: -kv[1])))
        if len(sigs) > 1:
            lines.append("note: several different failure signatures: possibly more than one problem.")
    return "\n".join(lines)


def record_hypothesis(env: ToolEnv, statement: str, test_plan: str, status="open", evidence="", **_) -> str:
    for h in env.hypotheses:
        if h.statement == statement:
            h.status, h.evidence = status, evidence or h.evidence
            return f"updated ({status})"
    env.hypotheses.append(Hypothesis(statement=statement, test_plan=test_plan, status=status, evidence=evidence))
    return f"recorded #{len(env.hypotheses)}"


TOOLS: dict[str, Callable[..., str]] = {
    "read_logs": read_logs, "grep_repo": grep_repo, "read_file": read_file, "git_blame": git_blame,
    "get_run_history": get_run_history, "run_command_in_sandbox": run_command_in_sandbox,
    "measure_flakiness": measure_flakiness,
    "record_hypothesis": record_hypothesis,
}


def execute_tool(env: ToolEnv, name: str, args: dict[str, Any]) -> tuple[bool, str]:
    """Returns (ok, redacted+truncated text)."""
    fn = TOOLS.get(name)
    if fn is None:
        return False, f"unknown tool '{name}'"
    try:
        out = fn(env, **args)
        ok = True
    except ToolError as e:
        out, ok = f"error: {e}", False
    except TypeError as e:
        out, ok = f"error: bad arguments: {e}", False
    out = env.redactor.redact(out)
    if len(out.encode()) > env.max_bytes:
        out = out.encode()[: env.max_bytes].decode("utf-8", "ignore") + "\n[output truncated]"
    return ok, out
