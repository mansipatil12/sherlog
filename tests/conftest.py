import subprocess
from pathlib import Path

import pytest

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture
def logs():
    return lambda name: (FIX / "logs" / name).read_text()


@pytest.fixture
def git_repo(tmp_path):
    """A tiny real git repo with one buggy file; HEAD is the 'failing commit'."""
    r = tmp_path / "repo"
    (r / "src").mkdir(parents=True)
    (r / "src/cart.py").write_text("def total(items, tax=0):\n    return sum(items)\n")
    (r / "README.md").write_text("hi\n")
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin:/usr/local/bin"}
    for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "init"]):
        subprocess.run(["git", "-C", str(r), *args], check=True, env=env)
    return r


def head_sha(repo: Path) -> str:
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
