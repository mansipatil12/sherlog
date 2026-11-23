from __future__ import annotations

from sherlog.llm.base import LLMResponse, ToolCall
from sherlog.models import RunInfo, RunRef
from sherlog.sandbox.base import SandboxResult


class FakeLLM:
    """Replays scripted responses; records what it was sent."""
    model = "fake-model"

    def __init__(self, script: list[LLMResponse], summary_text: str = ""):
        self.script, self.calls, self.summary_calls = list(script), [], []
        self.summary_text = summary_text  # "" -> sherlog falls back to its template

    def chat(self, system, messages, tools=None):
        if tools is None:  # a tool-less call is the plain-language summary (or a chat answer), not an agent step
            self.summary_calls.append({"system": system, "messages": list(messages)})
            if isinstance(self.summary_text, Exception):
                raise self.summary_text
            return LLMResponse(text=self.summary_text, input_tokens=3, output_tokens=2)
        self.calls.append({"system": system, "messages": list(messages), "tools": tools})
        return self.script.pop(0) if self.script else LLMResponse(text="")


def call(name: str, id: str = "t1", **args) -> LLMResponse:
    return LLMResponse(tool_calls=[ToolCall(id=id, name=name, arguments=args)], input_tokens=10, output_tokens=5)


class FakeSandbox:
    def __init__(self, output="ok", exit_code=0):
        self.output, self.exit_code, self.commands = output, exit_code, []

    def run(self, command, timeout=60, network=False):
        self.commands.append((command, network))
        return SandboxResult(exit_code=self.exit_code, output=self.output)


class FakeProvider:
    name = "fake"

    def __init__(self, log: str, repo="acme/app", sha="a" * 40, branch="feature/x", default="main",
                 conclusions=("success", "success", "success")):
        self.repo, self.sha, self.branch, self.default = repo, sha, branch, default
        self.log = log
        self.conclusions = conclusions
        self.writes: list[tuple] = []

    def parse_run(self, run):
        return RunRef(repo=self.repo, run_id=run.rsplit("/", 1)[-1])

    def _info(self, rid="1", conclusion="failure"):
        return RunInfo(ref=RunRef(repo=self.repo, run_id=rid), name="CI", branch=self.branch, sha=self.sha,
                       conclusion=conclusion, url=f"https://github.com/{self.repo}/actions/runs/{rid}")

    def get_run(self, ref):
        return self._info(ref.run_id)

    def get_failed_log(self, ref):
        return "test", self.log

    def get_run_log_for_signature(self, ref):
        return self.log

    def get_commit_diff(self, repo, sha):
        return "diff --git a/x b/x"

    def get_file(self, repo, path, ref):
        return None

    def get_workflow_yaml(self, ref, run):
        return "name: CI"

    def list_runs(self, ref, run, limit, branch=None):
        return [self._info(str(100 + i), c) for i, c in enumerate(self.conclusions)][:limit]

    def default_branch(self, repo):
        return self.default

    def clone_url(self, repo):
        return "unused"

    def create_branch(self, repo, branch, from_sha):
        self.writes.append(("branch", branch, from_sha))

    def commit_files(self, repo, branch, files, message):
        self.writes.append(("commit", branch, dict(files)))
        return "c0ffee"

    def open_pull_request(self, repo, head, base, title, body):
        self.writes.append(("pr", head, base, title, body))
        return f"https://github.com/{repo}/pull/7"

    pr_states: dict = {}

    def get_pr_state(self, repo, pr_url):
        v = self.pr_states.get(pr_url, "open")
        if isinstance(v, Exception):
            raise v
        return v

    def post_comment(self, repo, run, body):
        self.writes.append(("comment", body))
        return f"https://github.com/{repo}/commit/c#comment"


class PatchAwareSandbox:
    """Succeeds only if the checkout it was given contains the fix (proves the *patched copy* is what runs)."""

    def __init__(self, d, marker="(1 + tax)", file="src/cart.py", log=None):
        self.d, self.marker, self.file, self.log = d, marker, file, log

    def run(self, command, timeout=60, network=False):
        fixed = self.marker in (self.d / self.file).read_text()
        if self.log is not None:
            self.log.append((str(self.d), command, fixed))
        return SandboxResult(exit_code=0 if fixed else 1, output="PASSED" if fixed else "FAILED assert 10 == 12")


class SequenceSandbox:
    """Returns scripted (exit_code, output) results in order; repeats the last one when exhausted."""

    def __init__(self, results):
        self.results, self.commands = list(results), []

    def run(self, command, timeout=60, network=False):
        self.commands.append(command)
        item = self.results.pop(0) if len(self.results) > 1 else self.results[0]
        code, out = item[0], item[1]
        return SandboxResult(exit_code=code, output=out, timed_out=len(item) > 2 and item[2])
