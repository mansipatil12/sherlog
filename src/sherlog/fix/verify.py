"""Patch verification: the failing command must fail without the patch and pass with it."""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path
from typing import Callable

from pydantic import BaseModel

from ..config import Config
from ..redact import Redactor
from ..sandbox.base import Sandbox, SandboxUnavailable

PASSED, FAILED, SKIPPED = "passed", "failed", "skipped"
_TAIL = 1500


class Verification(BaseModel):
    status: str  # passed | failed | skipped
    reason: str
    baseline_exit: int | None = None
    patched_exit: int | None = None
    output_tail: str = ""  # output of the decisive run, redacted

    @property
    def ok(self) -> bool:
        return self.status == PASSED


def verify_patch(command: str, repo_dir: Path, patched_files: dict[str, str],
                 sandbox_factory: Callable[[Path], Sandbox] | None, cfg: Config,
                 redactor: Redactor) -> Verification:
    if not command.strip():
        return Verification(status=SKIPPED, reason="the agent gave no verify_command")
    if sandbox_factory is None:
        return Verification(status=SKIPPED, reason="no sandbox available")
    timeout = cfg.fix.verify_timeout_seconds
    net = cfg.sandbox.allow_network
    tail = lambda s: redactor.redact(s[-_TAIL:])  # noqa: E731
    try:
        base = sandbox_factory(repo_dir).run(command, timeout=timeout, network=net)
    except SandboxUnavailable as e:
        return Verification(status=SKIPPED, reason=f"sandbox unavailable: {e}")
    if base.exit_code == 0:
        return Verification(status=SKIPPED, baseline_exit=0, output_tail=tail(base.output),
                            reason="verify_command already passes without the patch, so it does not reproduce the failure")
    if base.timed_out:
        return Verification(status=SKIPPED, baseline_exit=base.exit_code, output_tail=tail(base.output),
                            reason="verify_command timed out before the patch")

    with tempfile.TemporaryDirectory(prefix="sherlog-patched-") as tmp:
        patched = Path(tmp) / "repo"
        shutil.copytree(repo_dir, patched, symlinks=True, ignore=shutil.ignore_patterns(".git"))
        for rel, content in patched_files.items():
            dest = (patched / rel).resolve()
            if patched.resolve() not in dest.parents:
                return Verification(status=FAILED, reason=f"patched path escapes repo: {rel}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content)
        try:
            after = sandbox_factory(patched).run(command, timeout=timeout, network=net)
        except SandboxUnavailable as e:
            return Verification(status=SKIPPED, baseline_exit=base.exit_code, reason=f"sandbox unavailable: {e}")
    if after.exit_code == 0:
        return Verification(status=PASSED, baseline_exit=base.exit_code, patched_exit=0,
                            reason="fails without the patch, passes with it", output_tail=tail(after.output))
    return Verification(status=FAILED, baseline_exit=base.exit_code, patched_exit=after.exit_code,
                        reason="still fails with the patch applied" + (" (timed out)" if after.timed_out else ""),
                        output_tail=tail(after.output))
