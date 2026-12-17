"""Persistence for review rows, draft comments and which requests are live."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ..paths import ensure_spine_home, spine_home
from ..todo.dates import now_iso
from .constants import (
    DB_BUSY_TIMEOUT_SECONDS,
    DB_FILE_NAME,
    DECISION_PENDING,
    DISMISSABLE_STATES,
    NO_REVIEW_FOUND_MESSAGE,
    OUTDATABLE_STATES,
    POSTABLE_STATES,
    POSTING_STALE_MINUTES,
    RETRYABLE_STATES,
    SECONDS_PER_MINUTE,
    STALE_RUN_ERROR,
    STATE_DISMISSED,
    STATE_ERROR,
    STATE_POST_UNKNOWN,
    STATE_POSTED,
    STATE_POSTING,
    STATE_QUEUED,
    STATE_READY,
    STATE_RUNNING,
)
from .model import AgentResult, DraftComment, PullRequest, PullRequestKey, Review

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS reviews (
    review_id INTEGER PRIMARY KEY AUTOINCREMENT,
    repo TEXT NOT NULL,
    number INTEGER NOT NULL,
    head_sha TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    title TEXT NOT NULL,
    author TEXT NOT NULL,
    url TEXT NOT NULL,
    state TEXT NOT NULL,
    created_at TEXT NOT NULL,
    base_sha TEXT NOT NULL DEFAULT '',
    outdated_reason TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    cost_usd REAL NOT NULL DEFAULT 0,
    started_at TEXT NOT NULL DEFAULT '',
    finished_at TEXT NOT NULL DEFAULT '',
    description_summary TEXT NOT NULL DEFAULT '',
    risks_json TEXT NOT NULL DEFAULT '[]',
    summary_body TEXT NOT NULL DEFAULT '',
    posted_url TEXT NOT NULL DEFAULT '',
    posted_event TEXT NOT NULL DEFAULT '',
    posted_at TEXT NOT NULL DEFAULT '',
    UNIQUE (repo, number, head_sha, attempt)
);
CREATE TABLE IF NOT EXISTS comments (
    comment_id INTEGER PRIMARY KEY AUTOINCREMENT,
    review_id INTEGER NOT NULL REFERENCES reviews (review_id),
    path TEXT NOT NULL,
    line INTEGER,
    body TEXT NOT NULL,
    is_in_diff INTEGER NOT NULL,
    decision TEXT NOT NULL,
    risk_id TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS requests (
    repo TEXT NOT NULL,
    number INTEGER NOT NULL,
    is_requested INTEGER NOT NULL,
    changed_at TEXT NOT NULL,
    PRIMARY KEY (repo, number)
);
"""
REVIEW_COLUMNS = (
    "review_id, repo, number, head_sha, attempt, title, author, url, state, created_at, "
    + "base_sha, outdated_reason, error, cost_usd, started_at, finished_at, "
    + "description_summary, risks_json, summary_body, posted_url, posted_event, posted_at"
)


def reviews_db_path() -> Path:
    return spine_home() / DB_FILE_NAME


def _placeholders(*, values: Iterable[object]) -> str:
    return ", ".join("?" for _ in values)


def _review_from_row(*, row: sqlite3.Row, comments: tuple[DraftComment, ...]) -> Review:
    return Review(**dict(row), comments=comments)


def _comment_from_row(*, row: sqlite3.Row) -> DraftComment:
    return DraftComment(
        comment_id=row["comment_id"],
        review_id=row["review_id"],
        path=row["path"],
        line=row["line"],
        body=row["body"],
        is_in_diff=bool(row["is_in_diff"]),
        decision=row["decision"],
        risk_id=row["risk_id"],
    )


class ReviewStore:
    """Review rows keyed by (repo, number, head sha, attempt), with their draft comments."""

    def __init__(self, *, db_path: Path | None = None) -> None:
        ensure_spine_home()
        self._db_path = db_path if db_path is not None else reviews_db_path()
        with self._connect() as connection:
            connection.executescript(SCHEMA_SQL)

    def _connect(self) -> sqlite3.Connection:
        """Waits rather than failing when the dashboard and a pass write at once."""
        connection = sqlite3.connect(self._db_path, timeout=DB_BUSY_TIMEOUT_SECONDS)
        connection.row_factory = sqlite3.Row
        return connection

    def _change(self, *, sql: str, parameters: tuple[object, ...]) -> int:
        with self._connect() as connection:
            return connection.execute(sql, parameters).rowcount

    def _comments_of(
        self, *, connection: sqlite3.Connection, review_id: int
    ) -> tuple[DraftComment, ...]:
        rows = connection.execute(
            "SELECT * FROM comments WHERE review_id = ? ORDER BY comment_id", (review_id,)
        ).fetchall()
        return tuple(_comment_from_row(row=row) for row in rows)

    def get(self, *, review_id: int) -> Review | None:
        with self._connect() as connection:
            row = connection.execute(
                f"SELECT {REVIEW_COLUMNS} FROM reviews WHERE review_id = ?", (review_id,)
            ).fetchone()
            if row is None:
                return None
            return _review_from_row(
                row=row, comments=self._comments_of(connection=connection, review_id=review_id)
            )

    def recent(self, *, limit: int) -> list[Review]:
        """Open rows first, then the newest settled ones, up to `limit` in all."""
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT {REVIEW_COLUMNS} FROM reviews ORDER BY "
                + f"state IN ({_placeholders(values=OPEN_ORDER)}) DESC, review_id DESC LIMIT ?",
                (*OPEN_ORDER, limit),
            ).fetchall()
            return [
                _review_from_row(
                    row=row,
                    comments=self._comments_of(connection=connection, review_id=row["review_id"]),
                )
                for row in rows
            ]

    def has_run_on(self, *, pull_request: PullRequest) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT 1 FROM reviews WHERE repo = ? AND number = ? AND head_sha = ? LIMIT 1",
                (pull_request.repo, pull_request.number, pull_request.head_sha),
            ).fetchone()
        return row is not None

    def queue(self, *, pull_request: PullRequest) -> int:
        """Add the next attempt on this commit as queued; returns its id."""
        with self._connect() as connection:
            attempt = connection.execute(
                "SELECT COALESCE(MAX(attempt), 0) + 1 FROM reviews "
                + "WHERE repo = ? AND number = ? AND head_sha = ?",
                (pull_request.repo, pull_request.number, pull_request.head_sha),
            ).fetchone()[0]
            cursor = connection.execute(
                "INSERT INTO reviews (repo, number, head_sha, attempt, title, author, url, "
                + "state, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    pull_request.repo,
                    pull_request.number,
                    pull_request.head_sha,
                    attempt,
                    pull_request.title,
                    pull_request.author,
                    pull_request.url,
                    STATE_QUEUED,
                    now_iso(),
                ),
            )
            return int(cursor.lastrowid or 0)

    def claim_next(self) -> Review | None:
        """Move the oldest queued row to running and return it, or None when none wait."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT review_id FROM reviews WHERE state = ? ORDER BY review_id LIMIT 1",
                (STATE_QUEUED,),
            ).fetchone()
            if row is None:
                return None
            claimed = connection.execute(
                "UPDATE reviews SET state = ?, started_at = ? WHERE review_id = ? AND state = ?",
                (STATE_RUNNING, now_iso(), row["review_id"], STATE_QUEUED),
            ).rowcount
        return self.get(review_id=row["review_id"]) if claimed else None

    def has_queued(self) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT 1 FROM reviews WHERE state = ? LIMIT 1", (STATE_QUEUED,)
            ).fetchone()
        return row is not None

    def finish_ready(self, *, review_id: int, base_sha: str, result: AgentResult) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE reviews SET state = ?, base_sha = ?, cost_usd = ?, finished_at = ?, "
                + "description_summary = ?, risks_json = ?, summary_body = ? "
                + "WHERE review_id = ? AND state = ?",
                (
                    STATE_READY,
                    base_sha,
                    result.cost_usd,
                    now_iso(),
                    result.description_summary,
                    json.dumps(result.risks),
                    result.summary_body,
                    review_id,
                    STATE_RUNNING,
                ),
            )
            connection.executemany(
                "INSERT INTO comments (review_id, path, line, body, is_in_diff, decision, "
                + "risk_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        review_id,
                        comment.path,
                        comment.line,
                        comment.body,
                        int(comment.is_in_diff),
                        DECISION_PENDING,
                        comment.risk_id,
                    )
                    for comment in result.comments
                ],
            )

    def finish_error(self, *, review_id: int, error: str, cost_usd: float = 0.0) -> None:
        self._change(
            sql="UPDATE reviews SET state = ?, error = ?, cost_usd = ?, finished_at = ? "
            + "WHERE review_id = ?",
            parameters=(STATE_ERROR, error, cost_usd, now_iso(), review_id),
        )

    def fail_abandoned_runs(self, *, cost_usd: float) -> int:
        """Running rows left by a pass that died, charged `cost_usd` since their spend is
        unknown. Call only while holding the pass lock."""
        return self._change(
            sql="UPDATE reviews SET state = ?, error = ?, finished_at = ?, cost_usd = ? "
            + "WHERE state = ?",
            parameters=(STATE_ERROR, STALE_RUN_ERROR, now_iso(), cost_usd, STATE_RUNNING),
        )

    def spent_since(self, *, since_iso: str) -> float:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT COALESCE(SUM(cost_usd), 0) FROM reviews WHERE started_at >= ?",
                (since_iso,),
            ).fetchone()
        return float(row[0])

    def outdate_other_commits(self, *, pull_request: PullRequest, reason: str) -> None:
        self._outdate(
            where="repo = ? AND number = ? AND head_sha != ?",
            parameters=(pull_request.repo, pull_request.number, pull_request.head_sha),
            reason=reason,
        )

    def outdate_pull_request(self, *, key: PullRequestKey, reason: str) -> None:
        self._outdate(where="repo = ? AND number = ?", parameters=key, reason=reason)

    def _outdate(self, *, where: str, parameters: tuple[object, ...], reason: str) -> None:
        """Label open rows as outdated; queued ones will never be worth running, so drop them."""
        states = tuple(OUTDATABLE_STATES)
        with self._connect() as connection:
            connection.execute(
                f"UPDATE reviews SET outdated_reason = ? WHERE {where} AND outdated_reason = '' "
                + f"AND state IN ({_placeholders(values=states)})",
                (reason, *parameters, *states),
            )
            connection.execute(
                f"UPDATE reviews SET state = ? WHERE {where} AND state = ?",
                (STATE_DISMISSED, *parameters, STATE_QUEUED),
            )

    def requested_keys(self) -> set[PullRequestKey]:
        """Requests the last pass saw live."""
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT repo, number FROM requests WHERE is_requested = 1"
            ).fetchall()
        return {(row["repo"], row["number"]) for row in rows}

    def was_requested(self, *, key: PullRequestKey) -> bool | None:
        """Whether the last pass saw this request live; None when never seen."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT is_requested FROM requests WHERE repo = ? AND number = ?", key
            ).fetchone()
        return None if row is None else bool(row["is_requested"])

    def record_requests(self, *, live: set[PullRequestKey]) -> None:
        """Mark `live` as requested and every other known request as cleared."""
        now = now_iso()
        cleared = self.requested_keys() - live
        with self._connect() as connection:
            connection.executemany(
                "INSERT INTO requests (repo, number, is_requested, changed_at) "
                + "VALUES (?, ?, 1, ?) ON CONFLICT (repo, number) DO UPDATE SET "
                + "changed_at = CASE WHEN requests.is_requested = 1 "
                + "THEN requests.changed_at ELSE excluded.changed_at END, is_requested = 1",
                [(repo, number, now) for repo, number in live],
            )
            connection.executemany(
                "UPDATE requests SET is_requested = 0, changed_at = ? WHERE repo = ? AND number = ?",
                [(now, repo, number) for repo, number in cleared],
            )

    def set_comment(self, *, comment_id: int, decision: str | None, body: str | None) -> bool:
        """Change one draft comment while its review is still waiting on the reviewer."""
        postable = tuple(POSTABLE_STATES)
        assignments = []
        values: list[object] = []
        if decision is not None:
            assignments.append("decision = ?")
            values.append(decision)
        if body is not None:
            assignments.append("body = ?")
            values.append(body)
        if not assignments:
            return False
        return bool(
            self._change(
                sql=f"UPDATE comments SET {', '.join(assignments)} WHERE comment_id = ? AND "
                + "review_id IN (SELECT review_id FROM reviews WHERE state IN "
                + f"({_placeholders(values=postable)}))",
                parameters=(*values, comment_id, *postable),
            )
        )

    def set_summary(self, *, review_id: int, body: str) -> bool:
        return self._move(
            review_id=review_id, sources=POSTABLE_STATES, assignments={"summary_body": body}
        )

    def _move(
        self, *, review_id: int, sources: frozenset[str], assignments: dict[str, object]
    ) -> bool:
        """Apply `assignments` only if the row is in one of `sources`; True when it was."""
        columns = ", ".join(f"{column} = ?" for column in assignments)
        states = tuple(sources)
        return bool(
            self._change(
                sql=f"UPDATE reviews SET {columns} WHERE review_id = ? "
                + f"AND state IN ({_placeholders(values=states)})",
                parameters=(*assignments.values(), review_id, *states),
            )
        )

    def begin_post(self, *, review_id: int) -> bool:
        """Claim a ready row for posting, so a second click cannot post it twice."""
        return self._move(
            review_id=review_id,
            sources=POSTABLE_STATES,
            assignments={"state": STATE_POSTING, "error": "", "posted_at": now_iso()},
        )

    def mark_post_unknown(self, *, review_id: int, error: str) -> None:
        self._move(
            review_id=review_id,
            sources=frozenset({STATE_POSTING}),
            assignments={"state": STATE_POST_UNKNOWN, "error": error},
        )

    def unknown_posts(self) -> list[Review]:
        """Posts whose outcome is unknown, counting posts interrupted long ago."""
        cutoff = (
            datetime.now(tz=UTC) - timedelta(seconds=POSTING_STALE_MINUTES * SECONDS_PER_MINUTE)
        ).isoformat()
        with self._connect() as connection:
            connection.execute(
                "UPDATE reviews SET state = ? WHERE state = ? AND posted_at < ?",
                (STATE_POST_UNKNOWN, STATE_POSTING, cutoff),
            )
            ids = connection.execute(
                "SELECT review_id FROM reviews WHERE state = ?", (STATE_POST_UNKNOWN,)
            ).fetchall()
        return [review for row in ids if (review := self.get(review_id=row["review_id"]))]

    def settle_unknown_post(self, *, review_id: int, url: str | None) -> None:
        """Record what GitHub shows: posted at `url`, or nothing posted (None)."""
        unknown = frozenset({STATE_POST_UNKNOWN})
        if url is None:
            self._move(
                review_id=review_id,
                sources=unknown,
                assignments={"state": STATE_READY, "error": NO_REVIEW_FOUND_MESSAGE},
            )
            return
        self._move(
            review_id=review_id,
            sources=unknown,
            assignments={"state": STATE_POSTED, "posted_url": url, "error": ""},
        )

    def finish_post(self, *, review_id: int, url: str, event: str) -> None:
        self._move(
            review_id=review_id,
            sources=frozenset({STATE_POSTING}),
            assignments={
                "state": STATE_POSTED,
                "posted_url": url,
                "posted_event": event,
                "posted_at": now_iso(),
            },
        )

    def fail_post(self, *, review_id: int, error: str) -> None:
        self._move(
            review_id=review_id,
            sources=frozenset({STATE_POSTING}),
            assignments={"state": STATE_READY, "error": error},
        )

    def dismiss(self, *, review_id: int) -> bool:
        return self._move(
            review_id=review_id, sources=DISMISSABLE_STATES, assignments={"state": STATE_DISMISSED}
        )

    def retry(self, *, review_id: int) -> int | None:
        """Queue a new attempt on the same commit as an errored or dismissed row."""
        review = self.get(review_id=review_id)
        if review is None or review.state not in RETRYABLE_STATES:
            return None
        return self.queue(
            pull_request=PullRequest(
                repo=review.repo,
                number=review.number,
                head_sha=review.head_sha,
                title=review.title,
                author=review.author,
                url=review.url,
            )
        )


OPEN_ORDER = (
    STATE_QUEUED,
    STATE_RUNNING,
    STATE_READY,
    STATE_ERROR,
    STATE_POSTING,
    STATE_POST_UNKNOWN,
)
