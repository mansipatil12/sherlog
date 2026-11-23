"""Is the stated confidence trustworthy, and is the PR threshold in the right place?

Ground truth is the fate of the PRs sherlog opened: merged = good, closed unmerged = bad. This is a proxy (a
reviewer may merge a mediocre fix or close a good one that was superseded), so treat results as evidence, not proof.
Selection bias: PRs are only opened at or above the threshold, so the data can say whether to RAISE it, but it cannot
show that a LOWER threshold would also work.
"""
from __future__ import annotations

from .flaky import wilson_interval

GRID = [round(0.5 + 0.05 * i, 2) for i in range(10)]  # 0.50 .. 0.95
RESOLVED = ("merged", "closed")


def _rate(merged: int, n: int) -> dict:
    lo, hi = wilson_interval(merged, n)
    return {"n": n, "merged": merged, "rate": round(merged / n, 3) if n else None, "ci_low": lo, "ci_high": hi}


def calibrate(rows, current_threshold: float, target: float = 0.9, min_samples: int = 10) -> dict:
    prs = [r for r in rows if r["outcome"] == "pr"]
    resolved = [r for r in prs if r["pr_state"] in RESOLVED]
    open_n = len(prs) - len(resolved)
    conf = lambda r: r["confidence"] or 0.0  # noqa: E731
    merged = lambda r: r["pr_state"] == "merged"  # noqa: E731

    buckets = []
    for lo in GRID:
        hi = round(lo + 0.05, 2)
        grp = [r for r in resolved if lo <= conf(r) < hi or (hi >= 1.0 and conf(r) == 1.0 and lo == 0.95)]
        if grp:
            m = sum(1 for r in grp if merged(r))
            buckets.append({"lo": lo, "hi": hi, "mean_confidence": round(sum(conf(r) for r in grp) / len(grp), 3),
                            **_rate(m, len(grp))})
    n = len(resolved)
    ece = round(sum(b["n"] / n * abs(b["mean_confidence"] - b["rate"]) for b in buckets), 3) if n else None
    thresholds = []
    for t in GRID:
        grp = [r for r in resolved if conf(r) >= t]
        thresholds.append({"threshold": t, **_rate(sum(1 for r in grp if merged(r)), len(grp))})
    overall = _rate(sum(1 for r in resolved if merged(r)), n)

    out = {"current_threshold": current_threshold, "target_precision": target, "min_samples": min_samples,
           "resolved": n, "open": open_n, "overall": overall,
           "mean_stated_confidence": round(sum(conf(r) for r in resolved) / n, 3) if n else None,
           "expected_calibration_error": ece, "buckets": buckets, "thresholds": thresholds}
    out["recommendation"] = _recommend(out)
    return out


def _recommend(c: dict) -> dict:
    cur, target, n = c["current_threshold"], c["target_precision"], c["resolved"]
    if n < c["min_samples"]:
        return {"action": "insufficient_data", "threshold": cur,
                "reason": f"Only {n} of the {c['min_samples']} resolved PRs needed ({c['open']} still open). "
                          "Keep the current threshold and re-run after more PRs are merged or closed."}
    o = c["overall"]
    if o["rate"] >= target:
        return {"action": "keep", "threshold": cur,
                "reason": f"{o['merged']} of {n} PRs merged ({o['rate']:.0%}, 95% CI {o['ci_low']:.0%} to "
                          f"{o['ci_high']:.0%}), which meets the {target:.0%} target at threshold {cur}. "
                          "The data cannot show whether a lower threshold would also work (PRs are only opened at or "
                          "above it); to explore, lower it by 0.05 and re-check after another batch of PRs."}
    need = max(5, c["min_samples"] // 2)
    for t in c["thresholds"]:
        if t["threshold"] > cur and t["n"] >= need and t["rate"] >= target:
            return {"action": "raise", "threshold": t["threshold"],
                    "reason": f"Overall merge rate is {o['rate']:.0%}, below the {target:.0%} target. PRs with "
                              f"confidence >= {t['threshold']} merged {t['rate']:.0%} ({t['merged']} of {t['n']})."}
    return {"action": "no_threshold_reaches_target", "threshold": cur,
            "reason": f"Overall merge rate is {o['rate']:.0%}, below the {target:.0%} target, and no higher threshold "
                      f"reaches it with at least {need} PRs. Confidence is not separating good fixes from bad ones: "
                      "consider fix.enabled: false (diagnosis-only) or stricter verification."}
