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
from fakes.fakes import FakeLLM, FakeProvider, FakeSandbox, PatchAwareSandbox, call


def make(git_repo, logs, llm, sandbox_factory="default", **prov_kw):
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
                notifiers=[N()], checkout=co,
                sandbox_factory=(lambda d: PatchAwareSandbox(d)) if sandbox_factory == "default" else sandbox_factory)
    return deps, prov, store, notified


def diag(conf=0.9, edits=None, ftype="code_bug", verify="pytest tests/test_cart.py", **kw):
    d = dict(failure_type=ftype, root_cause="total() ignores tax", confidence=conf, risk="low",
             evidence=[{"source": "log:9", "excerpt": "assert 10.0 == 12.0"}])
    if edits is not None:
        d["fix_proposal"] = {"summary": "apply tax", "edits": edits, "verify_command": verify}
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
    assert "Patch verification ✅ passed" in body and "pytest tests/test_cart.py" in body
    assert store.all()[0]["verification"] == "passed"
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
    assert any("patch rejected" in n for n in res.notes)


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


# ---- patch verification ----

def test_failing_verification_blocks_pr_and_explains(git_repo, logs):
    nofix = PatchAwareSandbox  # marker never present after patch -> still fails
    deps, prov, store, _ = make(git_repo, logs, FakeLLM([diag(edits=EDIT)]),
                                sandbox_factory=lambda d: nofix(d, marker="NEVER-PRESENT"))
    res = investigate(deps, RUN)
    assert res.outcome.value == "comment" and [w[0] for w in prov.writes] == ["comment"]
    body = prov.writes[0][1]
    assert "Patch verification ❌ failed" in body and "still fails with the patch applied" in body
    assert "FAILED assert 10 == 12" in body
    row = store.all()[0]
    assert row["verification"] == "failed" and row["fixed"] == 0


def test_verify_command_must_fail_before_patch(git_repo, logs):
    always_pass = lambda d: FakeSandbox("all green", 0)  # noqa: E731
    deps, prov, store, _ = make(git_repo, logs, FakeLLM([diag(edits=EDIT)]), sandbox_factory=always_pass)
    res = investigate(deps, RUN)
    assert res.outcome.value == "comment" and "does not reproduce" in prov.writes[0][1]
    assert store.all()[0]["verification"] == "skipped"


@pytest.mark.parametrize("kw", [dict(verify=""), dict(verify="   ")])
def test_missing_verify_command_means_no_pr(git_repo, logs, kw):
    deps, prov, *_ = make(git_repo, logs, FakeLLM([diag(edits=EDIT, **kw)]))
    res = investigate(deps, RUN)
    assert res.outcome.value == "comment" and "no verify_command" in prov.writes[0][1]


def test_no_sandbox_means_no_pr(git_repo, logs):
    deps, prov, *_ = make(git_repo, logs, FakeLLM([diag(edits=EDIT)]), sandbox_factory=None)
    res = investigate(deps, RUN)
    assert res.outcome.value == "comment" and "no sandbox available" in prov.writes[0][1]


def test_sandbox_creation_failure_means_no_pr(git_repo, logs):
    from sherlog.sandbox.base import SandboxUnavailable

    def boom(d):
        raise SandboxUnavailable("docker not found")
    deps, prov, *_ = make(git_repo, logs, FakeLLM([diag(edits=EDIT)]), sandbox_factory=boom)
    res = investigate(deps, RUN)
    assert res.outcome.value == "comment" and "docker not found" in prov.writes[0][1]


def test_verification_can_be_disabled(git_repo, logs):
    deps, prov, store, _ = make(git_repo, logs, FakeLLM([diag(edits=EDIT, verify="")]), sandbox_factory=None)
    deps.cfg.fix.verify = False
    res = investigate(deps, RUN)
    assert res.outcome.value == "pr" and store.all()[0]["verification"] == ""


def test_verification_runs_baseline_then_patched_copy_and_leaves_checkout_alone(git_repo, logs):
    log = []
    deps, prov, *_ = make(git_repo, logs, FakeLLM([diag(edits=EDIT)]),
                          sandbox_factory=lambda d: PatchAwareSandbox(d, log=log))
    investigate(deps, RUN)
    assert [(c, fixed) for _, c, fixed in log] == [("pytest tests/test_cart.py", False), ("pytest tests/test_cart.py", True)]
    assert log[0][0] == str(git_repo) and log[1][0] != str(git_repo)     # patched run used a separate copy
    assert "(1 + tax)" not in (git_repo / "src/cart.py").read_text()
    assert not __import__("pathlib").Path(log[1][0]).exists()            # temp copy cleaned up


def test_verification_output_is_redacted(git_repo, logs):
    class Leaky(PatchAwareSandbox):
        def run(self, command, timeout=60, network=False):
            r = super().run(command, timeout, network)
            return r.model_copy(update={"output": r.output + " AKIAIOSFODNN7EXAMPLE"})
    deps, prov, *_ = make(git_repo, logs, FakeLLM([diag(edits=EDIT)]),
                          sandbox_factory=lambda d: Leaky(d, marker="NEVER-PRESENT"))
    investigate(deps, RUN)
    assert "AKIAIOSFODNN7EXAMPLE" not in prov.writes[0][1] and "[REDACTED]" in prov.writes[0][1]


def test_old_database_is_migrated(tmp_path):
    import sqlite3
    db = tmp_path / "old.db"
    c = sqlite3.connect(db)
    c.executescript("""CREATE TABLE investigations (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL,
      provider TEXT NOT NULL, repo TEXT NOT NULL, run_id TEXT NOT NULL, job TEXT, failure_type TEXT NOT NULL,
      flaky_score REAL, confidence REAL, risk TEXT, outcome TEXT NOT NULL, fixed INTEGER NOT NULL DEFAULT 0,
      pr_url TEXT, seconds_to_diagnose REAL, steps INTEGER, input_tokens INTEGER, output_tokens INTEGER,
      model TEXT, root_cause TEXT);
      INSERT INTO investigations (created_at,provider,repo,run_id,failure_type,outcome) VALUES ('x','p','a/b','1','code_bug','pr');""")
    c.commit(); c.close()
    from sherlog.store.db import Record
    s = Store(str(db))
    row = s.all()[0]
    assert {"verification", "signature", "fix_json"} <= set(row.keys())
    assert s.similar("a/b", "x", __import__("sherlog.config", fromlist=["SimilarConfig"]).SimilarConfig()) == []
    s.add(Record(provider="p", repo="a/b", run_id="2", failure_type="code_bug", outcome="pr", verification="passed"))
    assert compute_stats(s)["by_verification"] == {"passed": 1}


def test_baseline_timeout_is_not_verification(git_repo):
    from sherlog.config import Config
    from sherlog.fix.verify import verify_patch
    from sherlog.redact import Redactor
    from sherlog.sandbox.base import SandboxResult

    class Slow:
        def run(self, command, timeout=60, network=False):
            return SandboxResult(exit_code=124, output="", timed_out=True)
    v = verify_patch("pytest", git_repo, {}, lambda d: Slow(), Config(), Redactor())
    assert v.status == "skipped" and "timed out" in v.reason
