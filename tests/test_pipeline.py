from contextlib import contextmanager

import pytest

from sherlog.config import Config
from sherlog.llm.base import LLMResponse
from sherlog.notifiers.slack import SlackNotifier
from sherlog.pipeline import Deps, investigate
from sherlog.redact import Redactor
from sherlog.store.db import Store
from sherlog.store.stats import compute_stats

from conftest import head_sha
from fakes.fakes import FakeLLM, FakeProvider, FakeSandbox, call


def make(git_repo, logs, llm, **prov_kw):
    prov = FakeProvider(logs("pytest_assertion.log"), sha=head_sha(git_repo), **prov_kw)

    @contextmanager
    def co(url, sha):
        yield git_repo

    store = Store(":memory:")
    notified = []

    class N:
        name = "n"
        def notify(self, run, d, outcome, url=""): notified.append((outcome, url))

    deps = Deps(cfg=Config(), provider=prov, llm=llm, store=store, redactor=Redactor(),
                notifiers=[N()], checkout=co, sandbox_factory=lambda d: FakeSandbox())
    return deps, prov, store, notified


def diag(conf=0.9, edits=None, ftype="code_bug", **kw):
    d = dict(failure_type=ftype, root_cause="total() ignores tax", confidence=conf, risk="low",
             evidence=[{"source": "log:9", "excerpt": "assert 10.0 == 12.0"}])
    if edits is not None:
        d["fix_proposal"] = {"summary": "apply tax", "edits": edits}
    return call("submit_diagnosis", **{**d, **kw})


EDIT = [{"path": "src/cart.py", "old": "return sum(items)", "new": "return sum(items) * (1 + tax)"}]
RUN = "https://github.com/acme/app/actions/runs/555"


def test_high_confidence_opens_pr_never_on_default_branch(git_repo, logs):
    deps, prov, store, notified = make(git_repo, logs, FakeLLM([diag(edits=EDIT)]))
    res = investigate(deps, RUN)
    assert res.outcome.value == "pr" and res.url.endswith("/pull/7")
    kinds = [w[0] for w in prov.writes]
    assert kinds == ["branch", "commit", "pr"]
    assert prov.writes[0][1] == "sherlog/fix-555"
    assert prov.writes[2][2] == "feature/x"            # PR targets the failing branch
    body = prov.writes[2][4]
    assert "Root cause" in body and "assert 10.0 == 12.0" in body and "`low`" in body and "```diff" in body
    assert "sum(items) * (1 + tax)" in prov.writes[1][2]["src/cart.py"]
    assert "sum(items)\n" in (git_repo / "src/cart.py").read_text()  # local checkout untouched
    row = store.all()[0]
    assert row["fixed"] == 1 and row["outcome"] == "pr" and row["failure_type"] == "code_bug"
    assert notified == [(res.outcome, res.url)]


def test_pr_targets_default_when_run_was_on_default(git_repo, logs):
    deps, prov, *_ = make(git_repo, logs, FakeLLM([diag(edits=EDIT)]), branch="main")
    investigate(deps, RUN)
    assert prov.writes[2][1] != "main" and prov.writes[2][2] == "main"
    assert all(w[1] != "main" for w in prov.writes if w[0] in ("branch", "commit"))


def test_low_confidence_comments_only(git_repo, logs):
    deps, prov, store, _ = make(git_repo, logs, FakeLLM([diag(conf=0.5, edits=EDIT)]))
    res = investigate(deps, RUN)
    assert res.outcome.value == "comment" and [w[0] for w in prov.writes] == ["comment"]
    assert "No PR opened" in prov.writes[0][1] and store.all()[0]["fixed"] == 0


def test_bad_patch_falls_back_to_comment_without_remote_writes(git_repo, logs):
    bad = [{"path": "src/cart.py", "old": "does not exist", "new": "x"}]
    deps, prov, *_ = make(git_repo, logs, FakeLLM([diag(edits=bad)]))
    res = investigate(deps, RUN)
    assert res.outcome.value == "comment" and [w[0] for w in prov.writes] == ["comment"]
    assert any("fix rejected" in n for n in res.notes)


def test_dry_run_writes_nothing(git_repo, logs):
    deps, prov, store, notified = make(git_repo, logs, FakeLLM([diag(edits=EDIT)]))
    res = investigate(deps, RUN, dry_run=True)
    assert prov.writes == [] and store.all() == [] and res.outcome.value == "none"


def test_secrets_never_reach_model_or_pr(git_repo, logs):
    prov_log = logs("pytest_assertion.log") + "\nAWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY\n"
    deps, prov, *_ = make(git_repo, logs, llm := FakeLLM([call("read_logs", pattern="AWS"),
                                                           diag(edits=EDIT, root_cause="leaks wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY")]))
    prov.log = prov_log
    investigate(deps, RUN)
    sent = str(llm.calls)
    assert "wJalrXUtnFEMI" not in sent
    assert all("wJalrXUtnFEMI" not in str(w) for w in prov.writes)


def test_flaky_history_feeds_prompt(git_repo, logs):
    deps, *_ = make(git_repo, logs, llm := FakeLLM([diag(conf=0.3)]),
                    conclusions=("success", "failure", "success", "failure"))
    investigate(deps, RUN)
    assert 'flakiness score="1.0"' in llm.calls[0]["messages"][0]["content"]


def test_notifier_failure_does_not_lose_result(git_repo, logs):
    deps, prov, store, _ = make(git_repo, logs, FakeLLM([diag(conf=0.2)]))

    class Boom:
        name = "boom"
        def notify(self, *a, **k): raise RuntimeError("down")
    deps.notifiers = [Boom()]
    res = investigate(deps, RUN)
    assert len(store.all()) == 1 and any("boom failed" in n for n in res.notes)


def test_stats(git_repo, logs):
    deps, _, store, _ = make(git_repo, logs, FakeLLM([diag(edits=EDIT), diag(conf=0.4, ftype="test_failure")]))
    investigate(deps, RUN)
    investigate(deps, RUN.replace("555", "556"))
    s = compute_stats(store)
    assert s["total"] == 2 and s["fixed"] == 1 and s["fix_rate"] == 0.5
    assert s["by_type"]["code_bug"]["fixed"] == 1 and s["by_outcome"] == {"pr": 1, "comment": 1}
    assert compute_stats(store, repo="other/x")["total"] == 0
    assert compute_stats(Store(":memory:"))["total"] == 0
