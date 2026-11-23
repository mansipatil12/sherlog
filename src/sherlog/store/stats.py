from __future__ import annotations

import statistics
from collections import Counter, defaultdict

from .db import Store


def compute_stats(store: Store, repo: str | None = None, since: str | None = None) -> dict:
    rows = store.all(repo, since)
    n = len(rows)
    if n == 0:
        return {"total": 0, "by_type": {}, "fixed": 0, "fix_rate": 0.0, "median_seconds": 0.0, "by_outcome": {},
                "by_verification": {}}
    by_type: dict[str, dict] = defaultdict(lambda: {"count": 0, "fixed": 0, "secs": []})
    for r in rows:
        b = by_type[r["failure_type"]]
        b["count"] += 1
        b["fixed"] += r["fixed"]
        b["secs"].append(r["seconds_to_diagnose"] or 0)
    fixed = sum(r["fixed"] for r in rows)
    return {
        "total": n, "fixed": fixed, "fix_rate": round(fixed / n, 3),
        "median_seconds": round(statistics.median(r["seconds_to_diagnose"] or 0 for r in rows), 1),
        "avg_confidence": round(statistics.mean(r["confidence"] or 0 for r in rows), 2),
        "by_outcome": dict(Counter(r["outcome"] for r in rows)),
        "by_verification": dict(Counter(r["verification"] for r in rows if r["verification"])),
        "by_type": {k: {"count": v["count"], "fixed": v["fixed"],
                        "median_seconds": round(statistics.median(v["secs"]), 1)}
                    for k, v in sorted(by_type.items(), key=lambda kv: -kv[1]["count"])},
    }
