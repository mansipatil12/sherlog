import pytest
import yaml

from sherlog.context import clean_log, flaky_score, signature, trim_log
from sherlog.models import Context, FailureType, RunInfo, RunRef
from sherlog.triage import triage

from conftest import FIX


def _ctx(log, flaky=0.0):
    run = RunInfo(ref=RunRef(repo="a/b", run_id="1"))
    return Context(run=run, log=clean_log(log), flaky_score=flaky)


MANIFEST = yaml.safe_load((FIX / "logs/MANIFEST.yaml").read_text())


@pytest.mark.parametrize("name,expected", MANIFEST.items())
def test_triage_fixtures(logs, name, expected):
    assert triage(_ctx(logs(name))).failure_type.value == expected


def test_triage_flaky_when_history_unstable(logs):
    assert triage(_ctx(logs("flaky_timeout.log"), flaky=0.8)).failure_type is FailureType.FLAKY_TEST


def test_triage_unknown_is_low_confidence():
    t = triage(_ctx("everything is fine?"))
    assert t.confidence < 0.5


def test_clean_log_strips_ansi_and_timestamps():
    assert clean_log("2026-03-02T10:14:01.1234567Z \x1b[31mboom\x1b[0m") == "boom"


def test_signature_is_stable_across_numbers():
    a = signature("ok\nERROR: build failed at step 12 sha deadbeefcafe")
    b = signature("ok\nERROR: build failed at step 99 sha 0123456789ab")
    assert a == b != ""


def test_flaky_score():
    assert flaky_score(["success", "success", "success"]) == 0.33
    assert flaky_score(["success", "success"], "failure") == 0.5
    assert flaky_score(["failure", "failure", "failure"]) == 0.0
    assert flaky_score(["success", "failure", "success", "failure"]) == 1.0


def test_trim_log_keeps_tail():
    log = "A" * 100 + "TAIL"
    assert trim_log(log, 40).endswith("TAIL") and "truncated" in trim_log(log, 40)
