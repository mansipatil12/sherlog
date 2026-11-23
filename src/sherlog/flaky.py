"""Flaky-test measurement helpers. Numbers come from real sandbox reruns, never from the model's say-so."""
from __future__ import annotations

import math

from .models import Diagnosis, FailureType, FlakyMeasurement

RECOMMENDATIONS = {
    "quarantine": "Quarantine the test (skip/xfail with a reason and a tracking issue) until the cause is fixed. "
                  "Do not loosen the assertion.",
    "fix_race": "Fix the underlying race / shared state / ordering problem. Do not loosen the assertion, "
                "widen a tolerance, or add blind sleeps or retries.",
    "needs_more_data": "Not enough evidence to choose yet: rerun with more iterations or capture the failing output.",
}


def wilson_interval(failures: int, runs: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson score interval for the failure rate. Honest about small samples (5 runs is not much)."""
    if runs == 0:
        return 0.0, 1.0
    p = failures / runs
    denom = 1 + z * z / runs
    centre = (p + z * z / (2 * runs)) / denom
    half = z * math.sqrt(p * (1 - p) / runs + z * z / (4 * runs * runs)) / denom
    return round(max(0.0, centre - half), 3), round(min(1.0, centre + half), 3)


def interpret(m: FlakyMeasurement) -> str:
    if m.runs == 0:
        return "every rerun timed out; nothing measured"
    if m.failures == 0:
        return (f"never failed in {m.runs} reruns: not reproduced here. A rare flake cannot be ruled out "
                f"(95% upper bound on the failure rate: {m.ci_high:.0%}).")
    if m.failures == m.runs:
        return f"failed in all {m.runs} reruns: this looks deterministic, not flaky."
    return f"intermittent: failed {m.failures} of {m.runs} reruns."


def apply_flaky_evidence(d: Diagnosis, measurements: list[FlakyMeasurement]) -> Diagnosis:
    """Attach the strongest measurement and cap confidence when the evidence doesn't back a 'flaky' claim."""
    if d.failure_type != FailureType.FLAKY_TEST:
        return d
    if not measurements:
        d.confidence = min(d.confidence, 0.6)
        d.flaky_note = "Flakiness was not measured in the sandbox, so this is an inference from run history."
        return d
    m = max(measurements, key=lambda x: x.runs)
    d.flaky = m
    if m.runs >= 3 and m.failures == m.runs:
        d.confidence = min(d.confidence, 0.5)
        d.flaky_note = "Contradiction: the test failed in every rerun, which points to a deterministic failure."
    elif m.runs >= 3 and m.failures == 0:
        d.confidence = min(d.confidence, 0.6)
        d.flaky_note = "The failure did not reproduce in the sandbox reruns; the flake is unconfirmed."
    return d
