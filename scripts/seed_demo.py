#!/usr/bin/env python
"""Write SAMPLE investigations to a throwaway DB so you can preview the dashboard.

usage: python scripts/seed_demo.py /tmp/sherlog-demo.db && sherlog dashboard --db /tmp/sherlog-demo.db

Every row is synthetic ([SAMPLE] in the root cause, repo 'demo/...'). Never point this at your real DB path.
"""
import random
import sys

from sherlog.store.db import Record, Store

path = sys.argv[1]
if "sherlog.db" in path:
    sys.exit("refusing to write sample data into what looks like the real database")
rng, store = random.Random(7), Store(path)
types = ["test_failure", "code_bug", "dependency_issue", "flaky_test", "infra_ci_config", "secrets_permissions"]
causes = {"test_failure": "total() ignores the tax argument", "code_bug": "undefined variable ctx in handler",
          "dependency_issue": "requests==2.99.0 does not exist", "flaky_test": "queue drain timing assertion",
          "infra_ci_config": "runner disk is full", "secrets_permissions": "GITHUB_TOKEN lacks write permission"}
for i in range(60):
    ft = rng.choice(types)
    conf = round(rng.uniform(0.45, 0.97), 2)
    pr = conf >= 0.8 and ft in ("test_failure", "code_bug", "dependency_issue")
    merged = pr and rng.random() < (0.30 + (conf - 0.8) * 3.8)   # higher confidence merges more often
    store.add(Record(provider="github_actions", repo=f"demo/{rng.choice(['api', 'web', 'infra'])}", run_id=str(1000 + i),
                     job="test", failure_type=ft, confidence=conf, risk=rng.choice(["low", "medium"]),
                     outcome="pr" if pr else "comment", fixed=pr, seconds_to_diagnose=round(rng.uniform(20, 140), 1),
                     pr_url=f"https://github.com/demo/x/pull/{i}" if pr else "",
                     pr_state=("merged" if merged else "closed") if pr and i % 7 else ("open" if pr else ""),
                     verification="passed" if pr else "", root_cause=f"[SAMPLE] {causes[ft]}", model="sample"))
print(f"wrote 60 SAMPLE rows to {path}")
