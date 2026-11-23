"""Local checkout of the failing commit (needed by grep_repo/read_file/git_blame and the sandbox)."""
from __future__ import annotations

import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


def _git(*args: str, cwd: str | None = None) -> str:
    p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if p.returncode != 0:
        # never echo args: they may contain an auth header
        raise RuntimeError(f"git {args[0]} failed: {p.stderr.strip()[:200]}")
    return p.stdout


def _is_checkout_of(path: Path, sha: str) -> bool:
    try:
        return _git("rev-parse", "HEAD", cwd=str(path)).strip() == sha
    except Exception:
        return False


@contextmanager
def checkout(clone_url: str, sha: str, token: str = "", local: Path | None = None) -> Iterator[Path]:
    """Reuse `local` if it is already at `sha` (the Actions workspace); else clone to a temp dir."""
    if local is not None and _is_checkout_of(local, sha):
        yield local
        return
    with tempfile.TemporaryDirectory(prefix="sherlog-") as tmp:
        cfg = ["-c", f"http.extraheader=Authorization: Bearer {token}"] if token else []
        _git(*cfg, "clone", "--quiet", "--no-tags", "--filter=blob:none", clone_url, tmp)
        _git("checkout", "--quiet", sha, cwd=tmp)
        yield Path(tmp)
