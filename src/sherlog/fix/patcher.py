"""Apply exact-match search/replace edits and enforce patch-size limits."""
from __future__ import annotations

import difflib
from pathlib import Path

from ..config import FixConfig
from ..models import FixProposal
from .guards import GuardError


class PatchError(GuardError):
    pass


def apply_edits(repo_dir: Path, proposal: FixProposal, cfg: FixConfig) -> dict[str, str]:
    """Return {path: new_content}. Does not write to disk. Raises PatchError on any problem."""
    root = repo_dir.resolve()
    contents: dict[str, str] = {}
    originals: dict[str, str] = {}
    for e in proposal.edits:
        p = (root / e.path).resolve()
        if root not in p.parents:
            raise PatchError(f"path escapes repo: {e.path}")
        if ".git" in Path(e.path).parts:
            raise PatchError("refusing to edit .git")
        if e.path not in contents:
            if not p.is_file():
                raise PatchError(f"file not found: {e.path}")
            originals[e.path] = contents[e.path] = p.read_text()
        n = contents[e.path].count(e.old)
        if e.old == "" or n != 1:
            raise PatchError(f"edit for {e.path}: 'old' text must match exactly once (found {n})")
        contents[e.path] = contents[e.path].replace(e.old, e.new, 1)
    if len(contents) > cfg.max_files:
        raise PatchError(f"patch touches {len(contents)} files (max {cfg.max_files})")
    changed = sum(len([l for l in difflib.unified_diff(originals[k].splitlines(), v.splitlines(), lineterm="", n=0)
                       if l[:1] in "+-" and l[:3] not in ("+++", "---")])
                  for k, v in contents.items())
    if changed > cfg.max_changed_lines:
        raise PatchError(f"patch changes {changed} lines (max {cfg.max_changed_lines})")
    return {k: v for k, v in contents.items() if v != originals[k]}


def render_diff(repo_dir: Path, new: dict[str, str]) -> str:
    out = []
    for path, content in new.items():
        old = (repo_dir / path).read_text().splitlines(keepends=True)
        out += difflib.unified_diff(old, content.splitlines(keepends=True), f"a/{path}", f"b/{path}")
    return "".join(out)
