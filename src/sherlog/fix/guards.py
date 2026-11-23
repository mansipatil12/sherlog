"""Safety guards. These are enforced in code, independent of token permissions."""
from __future__ import annotations

import re

from ..config import FixConfig
from ..models import Diagnosis, Edit, FailureType

PROTECTED = {"main", "master", "develop", "trunk", "production", "prod", "release"}


class GuardError(RuntimeError):
    pass


def assert_safe_branch(branch: str, default_branch: str, prefix: str) -> None:
    b = branch.removeprefix("refs/heads/")
    if b == default_branch or b.lower() in PROTECTED:
        raise GuardError(f"refusing to write to protected/default branch '{b}'")
    if not b.startswith(prefix):
        raise GuardError(f"branch '{b}' must start with '{prefix}'")


_ASSERT = re.compile(r"\b(assert\w*|expect\w*|should\w*|toBe\w*|toEqual|toHaveBeen\w*|toMatch\w*|XCTAssert\w*|"
                     r"require\.\w+|t\.(?:Fatal|Error)\w*)")
_TOLERANCE = re.compile(r"(approx|toBeCloseTo|delta\s*=|tolerance|abs_tol|rel_tol|\batol\b|\brtol\b|InDelta|"
                        r"retry|retries|flaky\(|sleep\()", re.I)


def loosens_assertions(edits: list[Edit]) -> str | None:
    """Heuristic: does this patch weaken a test instead of fixing the cause? Returns the reason, or None."""
    for e in edits:
        if len(_ASSERT.findall(e.new)) < len(_ASSERT.findall(e.old)):
            return f"removes an assertion in {e.path}"
        if len(_TOLERANCE.findall(e.new)) > len(_TOLERANCE.findall(e.old)):
            return f"adds a tolerance, retry or sleep in {e.path}"
    return None


def should_open_pr(d: Diagnosis, cfg: FixConfig) -> tuple[bool, str]:
    if not cfg.enabled:
        return False, "fixes disabled in config"
    if d.fix_proposal is None or not d.fix_proposal.edits:
        return False, "no fix proposed"
    if d.forced:
        return False, "agent did not converge"
    if d.failure_type.value in cfg.comment_only_types:
        return False, f"{d.failure_type.value} is comment-only"
    if d.failure_type == FailureType.FLAKY_TEST:
        why = loosens_assertions(d.fix_proposal.edits)
        if why:
            return False, f"flaky-test patch {why}; quarantine or fix the cause instead"
    if d.confidence < cfg.min_confidence:
        return False, f"confidence {d.confidence:.2f} below threshold {cfg.min_confidence:.2f}"
    return True, "ok"
