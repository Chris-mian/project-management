"""Which tasks the daily message names, and in which of its three parts."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from ..constants import (
    NOTIFY_WINDOW_HOURS,
    TASK_CLOSED_STEPS,
    TASK_STEP_DONE,
    TASK_STEP_GO,
    TASK_STEP_WORKING,
)
from ..taskboard.board import BoardRow, parse_stamp

MOVING_STEPS = frozenset({TASK_STEP_GO, TASK_STEP_WORKING})
PRIORITY_RANKS = {"urgent": 0, "high": 1, "low": 3}
PRIORITY_RANK_DEFAULT = 2
NO_DUE_DATE = "9999"


@dataclass(frozen=True, slots=True)
class Selection:
    """The rows of each part, most pressing first; no row is in two parts."""

    needs: tuple[BoardRow, ...]
    moving: tuple[BoardRow, ...]
    closed: tuple[BoardRow, ...]


def _is_recent(*, stamp: str, now: datetime) -> bool:
    at = parse_stamp(text=stamp)
    return at is not None and now - at <= timedelta(hours=NOTIFY_WINDOW_HOURS)


def _pressing(row: BoardRow) -> tuple[str, int, bool]:
    """Due first, then priority, then stopped work; the caller's order breaks ties."""
    rank = PRIORITY_RANKS.get(row.priority, PRIORITY_RANK_DEFAULT)
    return (row.due or NO_DUE_DATE, rank, not row.stalled)


def select(
    *, rows: Sequence[BoardRow], now: datetime, asking: Collection[str] = ()
) -> Selection:
    """Waiting on the reader or stopped; being worked on; finished in the last day. `asking`
    holds the tasks whose note asks a question, whatever step they are at."""

    def is_waiting(row: BoardRow) -> bool:
        return row.waiting_on_you or row.stalled or row.task_id in asking

    newest = sorted(rows, key=lambda row: row.updated_at, reverse=True)
    still_open = [row for row in newest if row.step not in TASK_CLOSED_STEPS]
    needs = [row for row in still_open if is_waiting(row)]
    moving = [
        row
        for row in still_open
        if not is_waiting(row)
        and row.step in MOVING_STEPS
        and _is_recent(stamp=row.updated_at, now=now)
    ]
    closed = [
        row
        for row in newest
        if row.step == TASK_STEP_DONE and _is_recent(stamp=row.finished_at, now=now)
    ]
    return Selection(
        needs=tuple(sorted(needs, key=_pressing)), moving=tuple(moving), closed=tuple(closed)
    )
