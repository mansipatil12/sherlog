import json

from sherlog.agent.prompts import initial_message, render_similar
from sherlog.config import Config, SimilarConfig
from sherlog.context import signature
from sherlog.models import Context, FailureType, RunInfo, RunRef, Triage
from sherlog.pipeline import investigate
from sherlog.store.db import Record, Store

from fakes.fakes import FakeLLM
from test_pipeline import EDIT, RUN, diag, make

SIG = "AssertionError: assert N.N == N.N"
FIX = json.dumps({"summary": "apply tax", "edits": [{"path": "src/cart.py", "old": "sum(items)", "new": "sum(items) * (1 + tax)"}]})


def rec(run_id="1", repo="a/b", sig=SIG, **kw):
    base = dict(provider="p", repo=repo, run_id=run_id, failure_type="code_bug", outcome="pr", fixed=True,
                confidence=0.9, signature=sig, root_cause="total ignores tax", fix_json=FIX, verification="passed")
    return Record(**{**base, **kw})


def cfg(**kw):
    return SimilarConfig(**kw)


def test_exact_and_fuzzy_match():
    s = Store(":memory:")
    s.add(rec("1"))
    s.add(rec("2", sig="AssertionError: assert N.N == N.NN"))      # near-identical
    s.add(rec("3", sig="ModuleNotFoundError: No module named 'x'"))  # unrelated
    got = s.similar("a/b", SIG, cfg())
    assert [g.run_id for g in got] == ["1", "2"] and got[0].similarity == 1.0 and 0.85 <= got[1].similarity < 1.0
    assert got[0].fix_edits[0].path == "src/cart.py" and got[0].fix_summary == "apply tax"


def test_scoped_to_repo_and_excludes_current_run():
    s = Store(":memory:")
    s.add(rec("1", repo="a/b"))
    s.add(rec("2", repo="other/private"))
    s.add(rec("3", repo="a/b"))
    assert [g.run_id for g in s.similar("a/b", SIG, cfg(), exclude_run_id="3")] == ["1"]
    assert all(g.run_id != "2" for g in s.similar("a/b", SIG, cfg()))


def test_filters_low_confidence_empty_signature_and_disabled():
    s = Store(":memory:")
    s.add(rec("1", confidence=0.3))
    s.add(rec("2", sig=""))
    assert s.similar("a/b", SIG, cfg()) == []
    s.add(rec("3"))
    assert s.similar("a/b", SIG, cfg(enabled=False)) == []
    assert s.similar("a/b", "", cfg()) == []


def test_ranking_prefers_verified_pr_then_similarity_and_limits():
    s = Store(":memory:")
    s.add(rec("guess", outcome="comment", fixed=False, verification="", fix_json=""))
    s.add(rec("fuzzy-pr", sig="AssertionError: assert N.N == N.NN"))
    s.add(rec("exact-pr"))
    s.add(rec("exact-guess2", outcome="comment", fixed=False, verification="skipped"))
    got = [g.run_id for g in s.similar("a/b", SIG, cfg())]
    assert got[:2] == ["exact-pr", "fuzzy-pr"]            # verified PRs first, then by similarity
    assert len(s.similar("a/b", SIG, cfg(max_hints=2))) == 2


def test_prompt_renders_hint_with_caveats():
    s = Store(":memory:")
    s.add(rec("1", pr_url="http://pr/1"))
    ctx = Context(run=RunInfo(ref=RunRef(repo="a/b", run_id="9")), log="x", similar=s.similar("a/b", SIG, cfg()))
    out = initial_message(ctx, Triage(failure_type=FailureType.CODE_BUG, confidence=0.5))
    assert "<similar_past_failures>" in out and "total ignores tax" in out and "patch verification=passed" in out
    assert "old: sum(items)" in out and 'similarity="1.0"' in out
    assert render_similar(Context(run=ctx.run, log="x")) == ""        # nothing rendered when no matches


# ---- end to end through the pipeline ----

def test_second_failure_gets_first_investigations_fix_as_hint(git_repo, logs):
    deps, prov, store, _ = make(git_repo, logs, llm := FakeLLM([diag(edits=EDIT), diag(edits=EDIT)]))
    first = investigate(deps, RUN)
    assert first.outcome.value == "pr"
    row = store.all()[0]
    assert row["signature"] == signature(logs("pytest_assertion.log")) != ""
    assert json.loads(row["fix_json"])["edits"][0]["path"] == "src/cart.py"

    second = investigate(deps, RUN.replace("555", "777"))
    prompt = llm.calls[1]["messages"][0]["content"]
    assert "<similar_past_failures>" in prompt and 'run="555"' in prompt and "total() ignores tax" in prompt
    assert "return sum(items) * (1 + tax)" in prompt
    assert "<similar_past_failures>" not in llm.calls[0]["messages"][0]["content"]   # first run had no history
    assert any("similar past failure" in n for n in second.notes)
    assert "similar_past_failures" in llm.calls[1]["system"]            # system prompt tells model to verify hints


def test_rerunning_same_run_does_not_hint_itself(git_repo, logs):
    deps, _, store, _ = make(git_repo, logs, llm := FakeLLM([diag(edits=EDIT), diag(edits=EDIT)]))
    investigate(deps, RUN)
    investigate(deps, RUN)
    assert "<similar_past_failures>" not in llm.calls[1]["messages"][0]["content"]


def test_disabled_in_config(git_repo, logs):
    deps, _, store, _ = make(git_repo, logs, llm := FakeLLM([diag(edits=EDIT), diag(edits=EDIT)]))
    deps.cfg.similar.enabled = False
    investigate(deps, RUN)
    investigate(deps, RUN.replace("555", "777"))
    assert "<similar_past_failures>" not in llm.calls[1]["messages"][0]["content"]


def test_stored_fix_and_root_cause_are_redacted(git_repo, logs):
    secret = "AKIAIOSFODNN7EXAMPLE"
    leaky = [{"path": "src/cart.py", "old": "return sum(items)", "new": f"return sum(items)  # {secret}"}]
    deps, _, store, _ = make(git_repo, logs, FakeLLM([diag(edits=leaky, root_cause=f"key {secret} in code")]))
    investigate(deps, RUN)
    row = store.all()[0]
    assert secret not in row["fix_json"] and secret not in row["root_cause"] and "[REDACTED]" in row["fix_json"]


def test_dry_run_reads_history_but_stores_nothing(git_repo, logs):
    deps, _, store, _ = make(git_repo, logs, llm := FakeLLM([diag(edits=EDIT), diag(edits=EDIT)]))
    investigate(deps, RUN)
    investigate(deps, RUN.replace("555", "777"), dry_run=True)
    assert "<similar_past_failures>" in llm.calls[1]["messages"][0]["content"] and len(store.all()) == 1
