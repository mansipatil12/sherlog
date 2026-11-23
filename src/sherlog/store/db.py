"""SQLite investigation store."""
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel

SCHEMA = """
CREATE TABLE IF NOT EXISTS investigations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at TEXT NOT NULL,
  provider TEXT NOT NULL, repo TEXT NOT NULL, run_id TEXT NOT NULL, job TEXT,
  failure_type TEXT NOT NULL, flaky_score REAL, confidence REAL, risk TEXT,
  outcome TEXT NOT NULL, fixed INTEGER NOT NULL DEFAULT 0, pr_url TEXT,
  seconds_to_diagnose REAL, steps INTEGER, input_tokens INTEGER, output_tokens INTEGER,
  model TEXT, root_cause TEXT, verification TEXT DEFAULT ''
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


class Store:
    def __init__(self, path: str):
        self.path = path if path == ":memory:" else str(Path(path).expanduser())
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(investigations)")}
        if "verification" not in cols:  # migrate DBs created before patch verification existed
            with self._conn:
                self._conn.execute("ALTER TABLE investigations ADD COLUMN verification TEXT DEFAULT ''")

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
        q, args = "SELECT * FROM investigations WHERE 1=1", []
        if repo:
            q += " AND repo=?"; args.append(repo)
        if since:
            q += " AND created_at>=?"; args.append(since)
        return self._conn.execute(q + " ORDER BY id", args).fetchall()

    def close(self) -> None:
        self._conn.close()
