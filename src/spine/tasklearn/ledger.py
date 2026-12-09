"""What `spine tasklearn` remembers between runs, in a small sqlite file in spine's state dir.

Three facts: which feedback lines were already filed, which permanent lines Chris undid (and so
must not be promoted again), and which promotions were held back because the checklist was full.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from pathlib import Path

from ..paths import ensure_spine_home, spine_home
from ..task.model import now_stamp
from .card import normalized_line
from .constants import TASKLEARN_DB_BUSY_TIMEOUT_SECONDS, TASKLEARN_DB_FILE_NAME

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS processed_feedback (
    feedback_key TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    line TEXT NOT NULL,
    processed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS blocked_lines (
    kind TEXT NOT NULL,
    line_key TEXT NOT NULL,
    line TEXT NOT NULL,
    blocked_at TEXT NOT NULL,
    PRIMARY KEY (kind, line_key)
);
CREATE TABLE IF NOT EXISTS checklist_proposals (
    kind TEXT NOT NULL,
    line_key TEXT NOT NULL,
    line TEXT NOT NULL,
    task_ids TEXT NOT NULL,
    proposed_at TEXT NOT NULL,
    PRIMARY KEY (kind, line_key)
);
"""

SELECT_PROCESSED_SQL = "SELECT 1 FROM processed_feedback WHERE feedback_key = :feedback_key"
INSERT_PROCESSED_SQL = """
INSERT OR IGNORE INTO processed_feedback (feedback_key, task_id, line, processed_at)
VALUES (:feedback_key, :task_id, :line, :processed_at)
"""
SELECT_BLOCKED_SQL = "SELECT 1 FROM blocked_lines WHERE kind = :kind AND line_key = :line_key"
SELECT_BLOCKED_FOR_KIND_SQL = "SELECT line FROM blocked_lines WHERE kind = :kind ORDER BY blocked_at"
INSERT_BLOCKED_SQL = """
INSERT OR REPLACE INTO blocked_lines (kind, line_key, line, blocked_at)
VALUES (:kind, :line_key, :line, :blocked_at)
"""
UPSERT_PROPOSAL_SQL = """
INSERT OR REPLACE INTO checklist_proposals (kind, line_key, line, task_ids, proposed_at)
VALUES (:kind, :line_key, :line, :task_ids, :proposed_at)
"""
SELECT_PROPOSALS_SQL = """
SELECT kind, line, task_ids FROM checklist_proposals ORDER BY proposed_at, kind, line
"""
TASK_IDS_SEPARATOR = ","


def tasklearn_db_path() -> Path:
    return spine_home() / TASKLEARN_DB_FILE_NAME


class LearnLedger:
    """Processed feedback keys, undone lines and held-back promotions."""

    def __init__(self, *, db_path: Path | None = None) -> None:
        if db_path is None:
            ensure_spine_home()
        self._db_path = db_path if db_path is not None else tasklearn_db_path()
        with self._connect() as connection:
            connection.executescript(SCHEMA_SQL)

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._db_path, timeout=TASKLEARN_DB_BUSY_TIMEOUT_SECONDS)

    def is_processed(self, *, feedback_key: str) -> bool:
        with self._connect() as connection:
            row = connection.execute(SELECT_PROCESSED_SQL, {"feedback_key": feedback_key})
            return row.fetchone() is not None

    def mark_processed(self, *, entries: Iterable[tuple[str, str, str]]) -> None:
        """Remember (feedback key, task id, line) triples so they are never filed twice."""
        stamp = now_stamp()
        rows = [
            {"feedback_key": key, "task_id": task_id, "line": line, "processed_at": stamp}
            for key, task_id, line in entries
        ]
        with self._connect() as connection:
            connection.executemany(INSERT_PROCESSED_SQL, rows)

    def is_blocked(self, *, kind: str, line: str) -> bool:
        parameters = {"kind": kind, "line_key": normalized_line(text=line)}
        with self._connect() as connection:
            return connection.execute(SELECT_BLOCKED_SQL, parameters).fetchone() is not None

    def blocked_lines(self, *, kind: str) -> tuple[str, ...]:
        """Lines undone for this kind, oldest first."""
        with self._connect() as connection:
            rows = connection.execute(SELECT_BLOCKED_FOR_KIND_SQL, {"kind": kind}).fetchall()
        return tuple(row[0] for row in rows)

    def block(self, *, kind: str, line: str) -> None:
        """Record that this permanent line was undone and must not be promoted again."""
        parameters = {
            "kind": kind,
            "line_key": normalized_line(text=line),
            "line": line,
            "blocked_at": now_stamp(),
        }
        with self._connect() as connection:
            connection.execute(INSERT_BLOCKED_SQL, parameters)

    def propose(self, *, kind: str, line: str, task_ids: tuple[str, ...]) -> None:
        """Hold a promotion that did not fit because the checklist was full."""
        parameters = {
            "kind": kind,
            "line_key": normalized_line(text=line),
            "line": line,
            "task_ids": TASK_IDS_SEPARATOR.join(task_ids),
            "proposed_at": now_stamp(),
        }
        with self._connect() as connection:
            connection.execute(UPSERT_PROPOSAL_SQL, parameters)

    def proposals(self) -> tuple[tuple[str, str, tuple[str, ...]], ...]:
        """Held-back promotions as (kind, line, task ids)."""
        with self._connect() as connection:
            rows = connection.execute(SELECT_PROPOSALS_SQL).fetchall()
        return tuple(
            (kind, line, tuple(ids.split(TASK_IDS_SEPARATOR)) if ids else ())
            for kind, line, ids in rows
        )
