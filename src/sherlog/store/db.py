"""SQLite investigation store."""
from __future__ import annotations

import difflib
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel

from ..models import Edit, SimilarFailure

SCHEMA = """
CREATE TABLE IF NOT EXISTS investigations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at TEXT NOT NULL,
  provider TEXT NOT NULL, repo TEXT NOT NULL, run_id TEXT NOT NULL, job TEXT,
  failure_type TEXT NOT NULL, flaky_score REAL, confidence REAL, risk TEXT,
  outcome TEXT NOT NULL, fixed INTEGER NOT NULL DEFAULT 0, pr_url TEXT,
  seconds_to_diagnose REAL, steps INTEGER, input_tokens INTEGER, output_tokens INTEGER,
  model TEXT, root_cause TEXT, verification TEXT DEFAULT '',
  signature TEXT DEFAULT '', fix_json TEXT DEFAULT '', flaky_rate REAL,
  pr_state TEXT DEFAULT '', pr_state_at TEXT DEFAULT '', summary TEXT DEFAULT '', transcript TEXT DEFAULT '', diagnosis_json TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_inv_repo ON investigations(repo);
"""


class Record(BaseModel):
    provider: str
    repo: str
    run_id: str
    job: str = ""
    failure_type: str
    flaky_score: float = 0.0
    confidence: float = 0.0
    risk: str = ""
    outcome: str
    fixed: bool = False
    pr_url: str = ""
    seconds_to_diagnose: float = 0.0
    steps: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    model: str = ""
    root_cause: str = ""
    verification: str = ""  # passed | failed | skipped | '' (no patch / verification off)
    signature: str = ""  # normalized first error line, used to find similar past failures
    fix_json: str = ""  # {"summary", "edits"} of the proposed fix, for reuse as a hint
    summary: str = ""  # plain-language note
    transcript: str = ""  # redacted agent messages (JSON), for follow-up questions
    diagnosis_json: str = ""  # full diagnosis + hypotheses + triage (JSON)
    pr_state: str = ""  # '' | open | merged | closed (filled in by `sherlog sync`)
    flaky_rate: float | None = None  # measured failure rate from sandbox reruns (flaky_test only)


class Store:
    def __init__(self, path: str):
        self.path = path if path == ":memory:" else str(Path(path).expanduser())
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        self._migrate()

    # columns added after v0.1.0: name -> DDL type
    _ADDED = {"verification": "TEXT DEFAULT ''", "signature": "TEXT DEFAULT ''", "fix_json": "TEXT DEFAULT ''",
              "flaky_rate": "REAL",
              "pr_state": "TEXT DEFAULT ''", "pr_state_at": "TEXT DEFAULT ''",
              "summary": "TEXT DEFAULT ''", "transcript": "TEXT DEFAULT ''", "diagnosis_json": "TEXT DEFAULT ''"}

    _HEAVY = ("transcript", "diagnosis_json")

    @property
    def _light(self) -> str:
        cols = [r["name"] for r in self._conn.execute("PRAGMA table_info(investigations)")]
        return ", ".join(c for c in cols if c not in self._HEAVY)

    def _migrate(self) -> None:
        have = {r["name"] for r in self._conn.execute("PRAGMA table_info(investigations)")}
        with self._conn:
            for col, ddl in self._ADDED.items():
                if col not in have:
                    self._conn.execute(f"ALTER TABLE investigations ADD COLUMN {col} {ddl}")

    def add(self, r: Record) -> int:
        d = r.model_dump()
        d["fixed"] = int(d["fixed"])
        d["created_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        cols = ",".join(d)
        with self._conn:
            cur = self._conn.execute(f"INSERT INTO investigations ({cols}) VALUES ({','.join('?' * len(d))})",
                                     list(d.values()))
        return cur.lastrowid  # type: ignore[return-value]

    def all(self, repo: str | None = None, since: str | None = None) -> list[sqlite3.Row]:
        q, args = f"SELECT {self._light} FROM investigations WHERE 1=1", []
        if repo:
            q += " AND repo=?"; args.append(repo)
        if since:
            q += " AND created_at>=?"; args.append(since)
        return self._conn.execute(q + " ORDER BY id", args).fetchall()

    def get(self, inv_id: int):
        return self._conn.execute("SELECT * FROM investigations WHERE id=?", (inv_id,)).fetchone()

    def pending_prs(self):
        """Opened PRs whose final state (merged/closed) we don't know yet."""
        return self._conn.execute(
            f"SELECT {self._light} FROM investigations WHERE outcome='pr' AND pr_url<>'' "
            "AND pr_state IN ('', 'open') ORDER BY id"
        ).fetchall()

    def set_pr_state(self, inv_id: int, state: str) -> None:
        with self._conn:
            self._conn.execute("UPDATE investigations SET pr_state=?, pr_state_at=? WHERE id=?",
                               (state, datetime.now(timezone.utc).isoformat(timespec="seconds"), inv_id))

    def similar(self, repo: str, signature: str, cfg, exclude_run_id: str = "") -> list[SimilarFailure]:
        """Past investigations of the *same repo* with a similar failure signature, best first.

        Scoped to one repo on purpose: another repo's root causes and patches must never leak into this repo's
        prompts or PRs. Ranking prefers verified, merged-quality evidence (verified PRs) over mere guesses.
        """
        if not cfg.enabled or not signature:
            return []
        rows = self._conn.execute(
            f"SELECT {self._light} FROM investigations WHERE repo=? AND signature<>'' AND run_id<>? AND confidence>=? "
            "ORDER BY id DESC LIMIT ?", (repo, exclude_run_id, cfg.min_confidence, cfg.lookback)).fetchall()
        scored: list[tuple[tuple, SimilarFailure]] = []
        for r in rows:
            sim = 1.0 if r["signature"] == signature else difflib.SequenceMatcher(None, signature, r["signature"]).ratio()
            if sim < cfg.min_similarity:
                continue
            fix = json.loads(r["fix_json"]) if r["fix_json"] else {}
            sf = SimilarFailure(
                run_id=r["run_id"], similarity=round(sim, 2), failure_type=r["failure_type"],
                root_cause=r["root_cause"] or "", confidence=r["confidence"] or 0.0, outcome=r["outcome"],
                verification=r["verification"] or "", pr_url=r["pr_url"] or "",
                fix_summary=fix.get("summary", ""), fix_edits=[Edit(**e) for e in fix.get("edits", [])])
            rank = (sf.verification == "passed" and sf.outcome == "pr", sf.similarity, sf.confidence, r["id"])
            scored.append((rank, sf))
        scored.sort(key=lambda t: t[0], reverse=True)
        return [sf for _, sf in scored[: cfg.max_hints]]

    def close(self) -> None:
        self._conn.close()
