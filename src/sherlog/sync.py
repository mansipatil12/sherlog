"""Refresh the merge/close status of PRs sherlog opened (input for confidence calibration)."""
from __future__ import annotations

from collections import Counter

from .providers.base import CIProvider
from .store.db import Store


def sync_pr_states(store: Store, provider: CIProvider) -> dict:
    counts: Counter[str] = Counter()
    errors: list[str] = []
    for r in store.pending_prs():
        try:
            state = provider.get_pr_state(r["repo"], r["pr_url"])
        except Exception as e:  # one deleted/inaccessible PR must not stop the rest
            errors.append(f"{r['pr_url']}: {e}")
            continue
        counts[state] += 1
        if state != (r["pr_state"] or ""):
            store.set_pr_state(r["id"], state)
    return {"checked": sum(counts.values()), "states": dict(counts), "errors": errors}
