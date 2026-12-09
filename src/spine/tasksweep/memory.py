"""What the sweep already looked at, so a message is sent once and a sentence suggested once,
and when a run last finished.

Holds hashes, session ids and times only; no message text is stored.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

from ..paths import spine_home
from ..task.model import now_stamp
from .constants import SWEEP_DB_BUSY_TIMEOUT_SECONDS, SWEEP_DB_FILE_NAME

FINGERPRINT_ENCODING = "utf-8"
TRAILING_PUNCTUATION = " .!?;:,"

CREATE_SQL = (
    """
    CREATE TABLE IF NOT EXISTS swept_messages (
        message_hash TEXT PRIMARY KEY,
        session_id TEXT NOT NULL,
        swept_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS suggested_sentences (
        sentence_hash TEXT PRIMARY KEY,
        session_id TEXT NOT NULL,
        task_id TEXT NOT NULL,
        suggested_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS sweep_state (
        name TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
)
SELECT_MESSAGE_SQL = "SELECT 1 FROM swept_messages WHERE message_hash = ?"
INSERT_MESSAGE_SQL = "INSERT OR IGNORE INTO swept_messages VALUES (?, ?, ?)"
SELECT_SENTENCE_SQL = "SELECT 1 FROM suggested_sentences WHERE sentence_hash = ?"
INSERT_SENTENCE_SQL = "INSERT OR IGNORE INTO suggested_sentences VALUES (?, ?, ?, ?)"
LAST_SUCCESS_STATE = "last_success"
SELECT_STATE_SQL = "SELECT value FROM sweep_state WHERE name = ?"
UPSERT_STATE_SQL = (
    "INSERT INTO sweep_state (name, value) VALUES (?, ?) "
    + "ON CONFLICT(name) DO UPDATE SET value = excluded.value"
)


def sweep_db_path() -> Path:
    """The sweep's sqlite file in spine's state dir."""
    return spine_home() / SWEEP_DB_FILE_NAME


def _digest(*, text: str) -> str:
    return hashlib.sha256(text.encode(FINGERPRINT_ENCODING)).hexdigest()


def normalized_sentence(*, sentence: str) -> str:
    """Case, spacing and end punctuation removed, so near-identical sentences compare equal."""
    return " ".join(sentence.casefold().split()).strip(TRAILING_PUNCTUATION)


def sentence_fingerprint(*, sentence: str) -> str:
    """Hash of the normalized sentence."""
    return _digest(text=normalized_sentence(sentence=sentence))


class SweptMemory:
    """Sqlite record of swept messages and suggested sentences."""

    def __init__(self, *, db_path: Path | None = None) -> None:
        self._db_path = db_path if db_path is not None else sweep_db_path()
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            for statement in CREATE_SQL:
                connection.execute(statement)

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._db_path, timeout=SWEEP_DB_BUSY_TIMEOUT_SECONDS)

    def _has(self, *, sql: str, key: str) -> bool:
        with self._connect() as connection:
            return connection.execute(sql, (key,)).fetchone() is not None

    def was_swept(self, *, message_id: str) -> bool:
        """True when this message was already sent to the model."""
        return self._has(sql=SELECT_MESSAGE_SQL, key=_digest(text=message_id))

    def mark_swept(self, *, message_ids: Iterable[str], session_id: str) -> None:
        """Record messages the model has answered for."""
        stamp = now_stamp()
        rows = [(_digest(text=message_id), session_id, stamp) for message_id in message_ids]
        with self._connect() as connection:
            connection.executemany(INSERT_MESSAGE_SQL, rows)

    def was_suggested(self, *, sentence: str) -> bool:
        """True when this sentence already became a suggested task."""
        return self._has(sql=SELECT_SENTENCE_SQL, key=sentence_fingerprint(sentence=sentence))

    def mark_suggested(self, *, sentence: str, session_id: str, task_id: str) -> None:
        """Record that this sentence became task `task_id`."""
        row = (sentence_fingerprint(sentence=sentence), session_id, task_id, now_stamp())
        with self._connect() as connection:
            connection.execute(INSERT_SENTENCE_SQL, row)

    def last_success(self) -> datetime | None:
        """When the last run that finished started; None before the first one."""
        with self._connect() as connection:
            row = connection.execute(SELECT_STATE_SQL, (LAST_SUCCESS_STATE,)).fetchone()
        if row is None:
            return None
        try:
            parsed = datetime.fromisoformat(row[0])
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)

    def mark_success(self, *, at: datetime) -> None:
        """Record that a run started at `at` finished."""
        with self._connect() as connection:
            connection.execute(UPSERT_STATE_SQL, (LAST_SUCCESS_STATE, at.isoformat()))
