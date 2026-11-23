import pytest

from sherlog.agent.tools.registry import ToolEnv, execute_tool
from sherlog.fix.guards import loosens_assertions, should_open_pr
from sherlog.config import FixConfig
from sherlog.flaky import apply_flaky_evidence, wilson_interval
from sherlog.models import Context, Diagnosis, Edit, FixProposal, FlakyMeasurement, RunInfo, RunRef
from sherlog.pipeline import investigate
from sherlog.redact import Redactor

from fakes.fakes import FakeLLM, SequenceSandbox, call
from test_pipeline import RUN, diag, make

FAIL = (1, "FAILED tests/test_q.py::test_drain - assert 143 < 100")
PASS = (0, "1 passed")


def env(sb, **kw):
    ctx = Context(run=RunInfo(ref=RunRef(repo="a/b", run_id="1")), log="")
    return ToolEnv(ctx=ctx, repo_dir=None, redactor=Redactor(), sandbox=sb, **kw)


def test_wilson_interval_is_honest_about_small_samples():
    lo, hi = wilson_interval(0, 5)
    assert lo == 0.0 and 0.4 < hi < 0.5          # 0/5 failures does NOT prove it never fails
    lo, hi = wilson_interval(2, 5)
    assert lo < 0.4 < hi
    assert wilson_interval(0, 0) == (0.0, 1.0)
    assert wilson_interval(5, 5)[1] == 1.0


def test_measure_flakiness_counts_and_records():
    sb = SequenceSandbox([PASS, FAIL, PASS, FAIL, PASS])
    e = env(sb)
    ok, out = execute_tool(e, "measure_flakiness", {"command": "pytest tests/test_q.py::test_drain", "runs": 5})
    assert ok and "5 completed reruns" in out and "2 failed" in out and "40%" in out and "intermittent" in out
    assert "2x" in out and len(sb.commands) == 5
    m = e.flaky_measurements[0]
    assert (m.runs, m.failures, m.rate) == (5, 2, 0.4) and sum(m.signatures.values()) == 2


def test_measure_flakiness_all_pass_and_all_fail_are_interpreted():
    e = env(SequenceSandbox([PASS]))
    assert "not reproduced" in execute_tool(e, "measure_flakiness", {"command": "x", "runs": 4})[1]
    e = env(SequenceSandbox([FAIL]))
    assert "deterministic" in execute_tool(e, "measure_flakiness", {"command": "x", "runs": 4})[1]


def test_measure_flakiness_timeouts_are_not_failures_and_runs_are_capped():
    e = env(SequenceSandbox([(124, "", True), PASS]), flaky_max_runs=3)
    ok, out = execute_tool(e, "measure_flakiness", {"command": "x", "runs": 50})
    m = e.flaky_measurements[0]
    assert m.timeouts == 1 and m.runs == 2 and m.failures == 0 and "1 timed out" in out
    e = env(SequenceSandbox([(124, "", True)]))
    ok, out = execute_tool(e, "measure_flakiness", {"command": "x", "runs": 2})
    assert "every rerun timed out" in out


def test_measure_flakiness_needs_sandbox_and_respects_budget():
    ok, out = execute_tool(env(None), "measure_flakiness", {"command": "x"})
    assert not ok and "sandbox unavailable" in out
    e = env(SequenceSandbox([PASS]), flaky_budget_seconds=-1)
    execute_tool(e, "measure_flakiness", {"command": "x", "runs": 5})
    assert e.flaky_measurements[0].runs == 0


def D(**kw):
    return Diagnosis(**{**dict(failure_type="flaky_test", root_cause="r", confidence=0.9), **kw})


def M(runs, failures):
    return FlakyMeasurement(command="c", runs=runs, failures=failures)


def test_unmeasured_flaky_claim_is_capped():
    d = apply_flaky_evidence(D(), [])
    assert d.confidence == 0.6 and "not measured" in d.flaky_note and d.flaky is None


@pytest.mark.parametrize("m,cap,word", [(M(5, 2), 0.9, ""), (M(5, 5), 0.5, "deterministic"), (M(5, 0), 0.6, "did not reproduce")])
def test_flaky_evidence_adjusts_confidence(m, cap, word):
    d = apply_flaky_evidence(D(), [M(1, 0), m])
    assert d.confidence == cap and d.flaky.runs == m.runs and word in d.flaky_note


def test_non_flaky_diagnosis_untouched():
    d = D(failure_type="code_bug")
    assert apply_flaky_evidence(d, [M(5, 5)]).confidence == 0.9


@pytest.mark.parametrize("old,new,reason", [
    ("assert x == 1\nassert y == 2", "assert x == 1", "removes an assertion"),
    ("expect(t).toBeLessThan(100)", "", "removes an assertion"),
    ("assert t < 100", "assert t == pytest.approx(100, abs=50)", "tolerance"),
    ("await q.drain()", "await q.drain(); await sleep(500)", "tolerance, retry or sleep"),
    ("def test(): run()", "@flaky(max_runs=3)\ndef test(): run()", "tolerance, retry or sleep"),
])
def test_loosening_detected(old, new, reason):
    assert reason in loosens_assertions([Edit(path="t.py", old=old, new=new)])


@pytest.mark.parametrize("old,new", [
    ("def test_drain(): ...", "@pytest.mark.skip(reason='flaky, see #123')\ndef test_drain(): ..."),
    ("shared = []", "shared = None  # reset per test"),
    ("assert x == 1", "assert x == 2"),
])
def test_legit_changes_not_flagged(old, new):
    assert loosens_assertions([Edit(path="t.py", old=old, new=new)]) is None


def test_flaky_pr_blocked_when_it_loosens_even_if_comment_only_disabled():
    fp = FixProposal(edits=[Edit(path="t.py", old="assert t < 100", new="assert t < 1000, approx")])
    d = D(fix_proposal=fp)
    ok, why = should_open_pr(d, FixConfig(comment_only_types=[]))
    assert not ok and "flaky-test patch" in why
    d2 = D(failure_type="test_failure", fix_proposal=fp)      # same patch on a deterministic failure is judged by other rules
    assert should_open_pr(d2, FixConfig(comment_only_types=[]))[0]


def test_pipeline_flaky_flow_attaches_measurement_to_comment_and_db(git_repo, logs):
    script = [call("measure_flakiness", command="pytest tests/test_q.py", runs=5),
              call("submit_diagnosis", id="t2", failure_type="flaky_test", root_cause="timing-dependent assertion",
                   confidence=0.9, risk="low", flaky_recommendation="quarantine",
                   evidence=[{"source": "log:1", "excerpt": "Received: 143"}])]
    deps, prov, store, _ = make(git_repo, logs, FakeLLM(script),
                                sandbox_factory=lambda d: SequenceSandbox([PASS, FAIL, PASS, FAIL, PASS]))
    res = investigate(deps, RUN)
    body = prov.writes[0][1]
    assert res.outcome.value == "comment"                     # flaky_test is comment-only by default
    assert "### Flakiness" in body and "**2** failed" in body and "Recommendation: `quarantine`" in body
    assert "Do not loosen the assertion" in body
    assert store.all()[0]["flaky_rate"] == 0.4 and res.diagnosis.confidence == 0.9


def test_pipeline_unmeasured_flaky_claim_is_downgraded(git_repo, logs):
    deps, prov, store, _ = make(git_repo, logs, FakeLLM([call(
        "submit_diagnosis", failure_type="flaky_test", root_cause="seems flaky", confidence=0.95, risk="low",
        evidence=[{"source": "x", "excerpt": "y"}])]))
    res = investigate(deps, RUN)
    assert res.diagnosis.confidence == 0.6 and "not measured" in prov.writes[0][1]


def test_agent_sees_measure_tool_only_with_sandbox(git_repo, logs):
    deps, *_ = make(git_repo, logs, llm := FakeLLM([diag(conf=0.2)]))
    investigate(deps, RUN)
    assert "measure_flakiness" in {t.name for t in llm.calls[0]["tools"]}
    deps, *_ = make(git_repo, logs, llm := FakeLLM([diag(conf=0.2)]), sandbox_factory=None)
    investigate(deps, RUN)
    assert "measure_flakiness" not in {t.name for t in llm.calls[0]["tools"]}
    assert "NEVER 'fix' a flaky test" in llm.calls[0]["system"]
