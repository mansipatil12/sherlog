"""Safety guards. These are enforced in code, independent of token permissions."""
from __future__ import annotations

from ..config import FixConfig
from ..models import Diagnosis

PROTECTED = {"main", "master", "develop", "trunk", "production", "prod", "release"}


class GuardError(RuntimeError):
    pass


def assert_safe_branch(branch: str, default_branch: str, prefix: str) -> None:
    b = branch.removeprefix("refs/heads/")
    if b == default_branch or b.lower() in PROTECTED:
        raise GuardError(f"refusing to write to protected/default branch '{b}'")
    if not b.startswith(prefix):
        raise GuardError(f"branch '{b}' must start with '{prefix}'")


def should_open_pr(d: Diagnosis, cfg: FixConfig) -> tuple[bool, str]:
    if not cfg.enabled:
        return False, "fixes disabled in config"
    if d.fix_proposal is None or not d.fix_proposal.edits:
        return False, "no fix proposed"
    if d.forced:
        return False, "agent did not converge"
    if d.failure_type.value in cfg.comment_only_types:
        return False, f"{d.failure_type.value} is comment-only"
    if d.confidence < cfg.min_confidence:
        return False, f"confidence {d.confidence:.2f} below threshold {cfg.min_confidence:.2f}"
    return True, "ok"
