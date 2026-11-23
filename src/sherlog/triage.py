"""Step 3: classify the failure. Heuristics first (cheap, deterministic); the agent can override."""
from __future__ import annotations

import re

from .models import Context, FailureType, Triage

_RULES: list[tuple[FailureType, float, re.Pattern[str], str]] = [
    (FailureType.SECRETS_PERMISSIONS, 0.85, re.compile(
        r"(?i)(resource not accessible by integration|permission denied \(publickey\)|"
        r"authentication failed|bad credentials|401 unauthorized|403 forbidden|"
        r"denied: requested access|secret .* (not found|is empty)|could not read username|"
        r"AccessDenied|not authorized to perform)"), "auth/permission error in log"),
    (FailureType.DEPENDENCY_ISSUE, 0.8, re.compile(
        r"(?i)(no matching distribution found|could not find a version that satisfies|"
        r"ERESOLVE|npm ERR! (code )?E404|unable to resolve dependency|ModuleNotFoundError|"
        r"cannot find module|dependency resolution|version conflict|incompatible with|"
        r"go: .*: (no required module|missing go\.sum)|could not resolve dependencies|"
        r"error: failed to select a version)"), "dependency resolution/version error"),
    (FailureType.INFRA_CI_CONFIG, 0.75, re.compile(
        r"(?i)(the runner has received a shutdown signal|no space left on device|"
        r"unable to resolve action|invalid workflow file|yaml syntax|"
        r"the operation was canceled|runner .* lost communication|##\[error\]process completed with exit code 137|"
        r"unexpected value '|timeout of \d+ms exceeded while waiting for runner|"
        r"docker: error response from daemon|rate limit exceeded)"), "runner/workflow configuration error"),
    (FailureType.TEST_FAILURE, 0.7, re.compile(
        r"(?i)(\d+ failed|FAILED tests?/|AssertionError|--- FAIL:|Tests?:\s+\d+ failed|"
        r"\d+ failing|FAIL\s+\S+\.(test|spec)\.|test result: FAILED|Failures: [1-9])"), "test runner reported failures"),
    (FailureType.CODE_BUG, 0.6, re.compile(
        r"(?i)(SyntaxError|TypeError|NameError|error TS\d+|error\[E\d+\]|cannot find symbol|"
        r"undefined: |compilation failed|build failed|error: cannot|ImportError|mypy: |ruff|eslint)"), "compile/type/lint error"),
]


def triage(ctx: Context) -> Triage:
    if ctx.flaky_score >= 0.5 and _RULES[3][2].search(ctx.log):
        return Triage(failure_type=FailureType.FLAKY_TEST, confidence=0.6,
                      reason=f"test failure with unstable history (flip rate {ctx.flaky_score})")
    for ftype, conf, pat, why in _RULES:
        if pat.search(ctx.log):
            return Triage(failure_type=ftype, confidence=conf, reason=why)
    return Triage(failure_type=FailureType.CODE_BUG, confidence=0.2, reason="no known signature; defaulting")
