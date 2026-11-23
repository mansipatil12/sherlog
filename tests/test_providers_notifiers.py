import base64
import json

import httpx
import pytest

from sherlog.models import Diagnosis, Outcome, RunInfo, RunRef
from sherlog.notifiers.slack import SlackNotifier
from sherlog.plugins import get_plugin
from sherlog.providers.github_actions import GitHubActionsProvider, GitHubError


def gh(routes):
    calls = []

    def handler(req: httpx.Request):
        calls.append((req.method, req.url.path, json.loads(req.content) if req.content else None))
        for (m, path), resp in routes.items():
            if req.method == m and req.url.path == path:
                return resp if isinstance(resp, httpx.Response) else httpx.Response(200, json=resp)
        return httpx.Response(404, json={"message": "nf"})
    return GitHubActionsProvider("tok", client=httpx.Client(transport=httpx.MockTransport(handler))), calls


def test_parse_run(monkeypatch):
    p, _ = gh({})
    assert p.parse_run("https://github.com/acme/app/actions/runs/123/job/9") == RunRef(repo="acme/app", run_id="123")
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    assert p.parse_run("77").repo == "o/r"
    with pytest.raises(GitHubError):
        p.parse_run("garbage")


RUN = {"id": 5, "name": "CI", "head_branch": "b", "head_sha": "s" * 40, "conclusion": "failure",
       "html_url": "u", "created_at": "2026-03-01T00:00:00Z", "pull_requests": [{"number": 3}],
       "path": ".github/workflows/ci.yml", "workflow_id": 11}
JOBS = {"jobs": [{"id": 1, "name": "lint", "conclusion": "success"}, {"id": 2, "name": "test", "conclusion": "failure"}]}


def test_get_run_and_failed_log():
    p, calls = gh({("GET", "/repos/a/b/actions/runs/5"): RUN, ("GET", "/repos/a/b/actions/runs/5/jobs"): JOBS,
                   ("GET", "/repos/a/b/actions/jobs/2/logs"): httpx.Response(200, text="LOG")})
    ref = RunRef(repo="a/b", run_id="5")
    info = p.get_run(ref)
    assert info.job == "test" and info.pr_number == 3 and info.branch == "b"
    assert p.get_failed_log(ref) == ("test", "LOG")


def test_list_runs_filters_same_workflow_and_self():
    runs = {"runs": [dict(RUN, id=5), dict(RUN, id=4, conclusion="success"),
                     dict(RUN, id=3, workflow_id=99), dict(RUN, id=2)]}
    p, _ = gh({("GET", "/repos/a/b/actions/runs"): runs, ("GET", "/repos/a/b/actions/runs/5"): RUN})
    ref = RunRef(repo="a/b", run_id="5")
    got = p.list_runs(ref, RunInfo(ref=ref), 10)
    assert [r.ref.run_id for r in got] == ["4", "2"]


def test_get_file_decodes_and_404s():
    enc = base64.b64encode(b"hello").decode()
    p, _ = gh({("GET", "/repos/a/b/contents/x.py"): {"encoding": "base64", "content": enc}})
    assert p.get_file("a/b", "x.py", "s") == "hello" and p.get_file("a/b", "nope.py", "s") is None


def test_write_paths():
    p, calls = gh({
        ("POST", "/repos/a/b/git/refs"): {}, ("GET", "/repos/a/b/contents/f.py"): {"sha": "old"},
        ("PUT", "/repos/a/b/contents/f.py"): {"commit": {"sha": "c1"}},
        ("POST", "/repos/a/b/pulls"): {"html_url": "PR"},
        ("POST", "/repos/a/b/issues/3/comments"): {"html_url": "CM"},
        ("POST", "/repos/a/b/commits/abc/comments"): {"html_url": "CC"}})
    p.create_branch("a/b", "sherlog/fix-5", "sha")
    assert p.commit_files("a/b", "sherlog/fix-5", {"f.py": "x"}, "msg") == "c1"
    put = [c for c in calls if c[0] == "PUT"][0][2]
    assert put["branch"] == "sherlog/fix-5" and put["sha"] == "old" and base64.b64decode(put["content"]) == b"x"
    assert p.open_pull_request("a/b", "h", "base", "t", "body") == "PR"
    assert p.post_comment("a/b", RunInfo(ref=RunRef(repo="a/b", run_id="5"), pr_number=3), "x") == "CM"
    assert p.post_comment("a/b", RunInfo(ref=RunRef(repo="a/b", run_id="5"), sha="abc"), "x") == "CC"


def test_http_error_raises():
    p, _ = gh({})
    with pytest.raises(GitHubError, match="404"):
        p.default_branch("a/b")


def test_slack_payload_is_redacted_and_posted():
    got = {}

    def h(req):
        got["body"] = json.loads(req.content)
        return httpx.Response(200)
    s = SlackNotifier("https://hooks.example/x", client=httpx.Client(transport=httpx.MockTransport(h)))
    d = Diagnosis(failure_type="dependency_issue", root_cause="leaked AKIAIOSFODNN7EXAMPLE pinned", confidence=0.7)
    run = RunInfo(ref=RunRef(repo="a/b", run_id="5"), url="http://r")
    s.notify(run, d, Outcome.COMMENT, "http://c")
    t = got["body"]["text"]
    assert "dependency_issue" in t and "70%" in t and "AKIAIOSFODNN7EXAMPLE" not in t


def test_plugin_lookup():
    assert get_plugin("sherlog.providers", "github_actions") is GitHubActionsProvider
    assert get_plugin("sherlog.notifiers", "slack") is SlackNotifier
    with pytest.raises(KeyError):
        get_plugin("sherlog.providers", "circleci")
