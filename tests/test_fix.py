import pytest

from sherlog.config import FixConfig
from sherlog.fix.guards import GuardError, assert_safe_branch, should_open_pr
from sherlog.fix.patcher import PatchError, apply_edits
from sherlog.models import Diagnosis, Edit, FixProposal


def D(conf=0.9, edits=True, ftype="code_bug", forced=False):
    fp = FixProposal(summary="s", edits=[Edit(path="src/cart.py", old="sum(items)", new="sum(items) * (1 + tax)")]) if edits else None
    return Diagnosis(failure_type=ftype, root_cause="r", confidence=conf, fix_proposal=fp, forced=forced)


def test_branch_guard():
    assert_safe_branch("sherlog/fix-1", "main", "sherlog/fix-")
    for bad in ("main", "refs/heads/main", "master", "release", "feature/x"):
        with pytest.raises(GuardError):
            assert_safe_branch(bad, "main", "sherlog/fix-")
    with pytest.raises(GuardError):  # repo-specific default branch name
        assert_safe_branch("stable", "stable", "")


@pytest.mark.parametrize("kw,ok", [
    (dict(), True), (dict(conf=0.79), False), (dict(edits=False), False), (dict(forced=True), False),
    (dict(ftype="secrets_permissions"), False), (dict(ftype="flaky_test"), False), (dict(conf=0.8), True)])
def test_should_open_pr(kw, ok):
    assert should_open_pr(D(**kw), FixConfig())[0] is ok


def test_disabled():
    assert not should_open_pr(D(), FixConfig(enabled=False))[0]


def test_apply_edits(git_repo):
    out = apply_edits(git_repo, D().fix_proposal, FixConfig())
    assert out == {"src/cart.py": "def total(items, tax=0):\n    return sum(items) * (1 + tax)\n"}
    assert "tax)" not in (git_repo / "src/cart.py").read_text().splitlines()[1]  # disk untouched


@pytest.mark.parametrize("edit,msg", [
    (Edit(path="src/cart.py", old="nonexistent", new="x"), "exactly once"),
    (Edit(path="src/cart.py", old="", new="x"), "exactly once"),
    (Edit(path="../x", old="a", new="b"), "escapes"),
    (Edit(path="missing.py", old="a", new="b"), "not found"),
])
def test_apply_edits_rejects(git_repo, edit, msg):
    with pytest.raises(PatchError, match=msg):
        apply_edits(git_repo, FixProposal(edits=[edit]), FixConfig())


def test_ambiguous_match_rejected(git_repo):
    (git_repo / "a.py").write_text("x = 1\nx = 1\n")
    with pytest.raises(PatchError, match="found 2"):
        apply_edits(git_repo, FixProposal(edits=[Edit(path="a.py", old="x = 1", new="x = 2")]), FixConfig())


def test_size_limits(git_repo):
    (git_repo / "big.py").write_text("a\n" * 100)
    big = FixProposal(edits=[Edit(path="big.py", old="a\n" * 100, new="b\n" * 100)])
    with pytest.raises(PatchError, match="changes"):
        apply_edits(git_repo, big, FixConfig(max_changed_lines=50))
    two = FixProposal(edits=[Edit(path="src/cart.py", old="sum", new="min"), Edit(path="README.md", old="hi", new="yo")])
    with pytest.raises(PatchError, match="files"):
        apply_edits(git_repo, two, FixConfig(max_files=1))
