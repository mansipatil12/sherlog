from sherlog.agent.loop import run_agent
from sherlog.agent.tools.registry import ToolEnv, execute_tool
from sherlog.config import AgentConfig
from sherlog.llm.base import LLMResponse
from sherlog.models import Context, FailureType, RunInfo, RunRef, Triage
from sherlog.redact import Redactor

from conftest import head_sha
from fakes.fakes import FakeLLM, FakeSandbox, call


def make_env(repo=None, log="line1\nboom ERROR here\nline3\n", sandbox=None, **kw):
    run = RunInfo(ref=RunRef(repo="a/b", run_id="1"), sha=head_sha(repo) if repo else "")
    return ToolEnv(ctx=Context(run=run, log=log, **kw), repo_dir=repo, redactor=Redactor(), sandbox=sandbox)


def test_read_logs_pattern_and_range():
    env = make_env()
    ok, out = execute_tool(env, "read_logs", {"pattern": "error", "context_lines": 1})
    assert ok and "2: boom ERROR here" in out and "1: line1" in out
    assert "no matches" in execute_tool(env, "read_logs", {"pattern": "zzz"})[1]
    assert "3: line3" in execute_tool(env, "read_logs", {"start_line": 3})[1]
    assert not execute_tool(env, "read_logs", {"pattern": "("})[0]


def test_repo_tools(git_repo):
    env = make_env(git_repo)
    assert "src/cart.py:1:" in execute_tool(env, "grep_repo", {"pattern": "def total"})[1]
    assert "no matches" in execute_tool(env, "grep_repo", {"pattern": "nope", "path_glob": "*.md"})[1]
    assert "2:     return sum(items)" in execute_tool(env, "read_file", {"path": "src/cart.py"})[1]
    ok, out = execute_tool(env, "read_file", {"path": "src/cart.py", "ref": env.ctx.run.sha})
    assert ok and "def total" in out
    ok, out = execute_tool(env, "git_blame", {"path": "src/cart.py", "start_line": 1, "end_line": 2})
    assert ok and "def total" in out


def test_path_traversal_blocked(git_repo):
    env = make_env(git_repo)
    ok, out = execute_tool(env, "read_file", {"path": "../../etc/passwd"})
    assert not ok and "escapes" in out


def test_tool_output_is_redacted_and_truncated(git_repo):
    (git_repo / "src/cfg.py").write_text("KEY = 'AKIAIOSFODNN7EXAMPLE'\n" + "x = 1\n" * 5000)
    env = make_env(git_repo)
    env.max_bytes = 500
    ok, out = execute_tool(env, "read_file", {"path": "src/cfg.py", "end_line": 3000})
    assert "AKIAIOSFODNN7EXAMPLE" not in out and "truncated" in out and len(out) < 700


def test_sandbox_tool_and_unavailable():
    sb = FakeSandbox("hello", 3)
    ok, out = execute_tool(make_env(sandbox=sb), "run_command_in_sandbox", {"command": "pytest -x"})
    assert ok and "exit_code=3" in out and "hello" in out and sb.commands == [("pytest -x", False)]
    ok, out = execute_tool(make_env(), "run_command_in_sandbox", {"command": "ls"})
    assert not ok and "unavailable" in out


def test_history_tool():
    from sherlog.models import RunInfo as R
    h = [R(ref=RunRef(repo="a/b", run_id="9"), conclusion="failure", sha="abc12345", branch="main")]
    env = make_env(history=h, history_signatures={"9": "timeout N"}, flaky_score=0.5)
    out = execute_tool(env, "get_run_history", {})[1]
    assert "flaky_score=0.5" in out and "timeout N" in out


def test_unknown_tool_and_bad_args():
    env = make_env()
    assert not execute_tool(env, "rm_rf", {})[0]
    assert not execute_tool(env, "read_logs", {"start_line": "x"})[0]


GOOD = dict(failure_type="code_bug", root_cause="total ignores tax", confidence=0.9, risk="low",
            evidence=[{"source": "log:9", "excerpt": "assert 10 == 12"}])
TRI = Triage(failure_type=FailureType.TEST_FAILURE, confidence=0.7)


def run(llm, env=None):
    env = env or make_env()
    return run_agent(llm, env.ctx, TRI, env, AgentConfig(max_steps=6), Redactor()), env


def test_agent_tool_loop_then_submit():
    llm = FakeLLM([call("record_hypothesis", statement="h1", test_plan="grep"),
                   call("read_logs", id="t2", pattern="boom"),
                   call("submit_diagnosis", id="t3", **GOOD)])
    res, env = run(llm)
    assert res.diagnosis.confidence == 0.9 and not res.diagnosis.forced and res.steps == 3
    assert env.hypotheses[0].statement == "h1" and res.input_tokens == 30
    # tool results were fed back to the model
    assert any(m["role"] == "tool" and "boom" in m["content"] for m in llm.calls[-1]["messages"])


def test_agent_hides_sandbox_tool_when_unavailable():
    llm = FakeLLM([call("submit_diagnosis", **GOOD)])
    run(llm)
    assert "run_command_in_sandbox" not in {t.name for t in llm.calls[0]["tools"]}
    llm = FakeLLM([call("submit_diagnosis", **GOOD)])
    run(llm, make_env(sandbox=FakeSandbox()))
    assert "run_command_in_sandbox" in {t.name for t in llm.calls[0]["tools"]}


def test_agent_invalid_submit_gets_error_and_retries():
    bad = dict(GOOD, confidence=7)
    llm = FakeLLM([call("submit_diagnosis", **bad), call("submit_diagnosis", id="t2", **GOOD)])
    res, _ = run(llm)
    assert res.diagnosis.confidence == 0.9
    assert "invalid diagnosis" in llm.calls[1]["messages"][-1]["content"]


def test_agent_forced_when_budget_exhausted_is_low_confidence():
    llm = FakeLLM([call("read_logs", id=f"t{i}", pattern="x") for i in range(10)])
    res, _ = run(llm)
    assert res.diagnosis.forced and res.diagnosis.confidence <= 0.4 and res.diagnosis.risk.value == "high"


def test_agent_nudges_once_on_prose_then_gives_up():
    llm = FakeLLM([LLMResponse(text="I think it's bad"), LLMResponse(text="still prose")])
    res, _ = run(llm)
    assert res.diagnosis.forced and len(llm.calls) == 2
    assert "submit_diagnosis" in llm.calls[1]["messages"][-1]["content"]


def test_initial_prompt_is_redacted_and_system_warns_about_injection():
    env = make_env(log="token ghp_abcdefghijklmnopqrstuvwxyz0123456789 failed")
    llm = FakeLLM([call("submit_diagnosis", **GOOD)])
    run(llm, env)
    assert "ghp_abcdef" not in llm.calls[0]["messages"][0]["content"]
    assert "untrusted" in llm.calls[0]["system"]
