"""One notify pass: report newly stalled tasks, and send the morning message once a day."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path

from ..constants import (
    NOTIFY_DIGEST_LINES_PER_PROJECT,
    NOTIFY_NO_PROJECT,
    NOTIFY_STALL_LINES_MAX,
    TASK_STEP_DONE,
)
from ..taskboard.board import Board, BoardRow, parse_stamp
from ..taskboard.stalled import BriefingLine, lines_from_rows, stall_line
from .sender import Sender
from .state import NotifyState, load_state, save_state

STALL_HEADING = "Approved work stopped moving:"
DIGEST_HEADING = "Morning: what stalled, what waits on you, what finished"
SECTION_FINISHED = "finished"
MORE_LINE = "+{count} more on Home"
FINISHED_WINDOW = timedelta(days=1)

Morning = Callable[[datetime], str]


@dataclass(frozen=True, slots=True)
class NotifyReport:
    """What one pass sent, what failed, and whether the state file changed."""

    stall_text: str
    digest_text: str
    failures: tuple[str, ...]
    is_state_written: bool


def board_rows(*, board: Board) -> tuple[BoardRow, ...]:
    return tuple(row for group in board.groups for row in group.rows)


def new_stalls(*, rows: Sequence[BoardRow], state: NotifyState) -> tuple[BoardRow, ...]:
    """Stalled rows not yet reported for this stall; a resumed task's stall has a new key."""
    return tuple(
        row for row in rows if row.stalled and state.reported.get(row.task_id) != row.updated_at
    )


def stall_message(*, rows: Sequence[BoardRow]) -> str:
    """One message for every newly stalled task, the longest lists cut short."""
    shown = [f"- {stall_line(row=row)}" for row in rows[:NOTIFY_STALL_LINES_MAX]]
    if len(rows) > NOTIFY_STALL_LINES_MAX:
        shown.append(MORE_LINE.format(count=len(rows) - NOTIFY_STALL_LINES_MAX))
    return "\n".join([STALL_HEADING, *shown])


def still_reported(*, rows: Sequence[BoardRow], state: NotifyState) -> dict[str, str]:
    """The reported stalls of tasks still stalled; a resumed or closed task is forgotten."""
    stalled = {row.task_id for row in rows if row.stalled}
    return {task_id: key for task_id, key in state.reported.items() if task_id in stalled}


def is_digest_due(*, now: datetime, hour: int, state: NotifyState) -> bool:
    return now.hour >= hour and state.digest_day != now.date().isoformat()


def finished_lines(*, rows: Sequence[BoardRow], now: datetime) -> tuple[BriefingLine, ...]:
    """Tasks marked done in the last day."""
    found = []
    for row in rows:
        stamp = parse_stamp(text=row.updated_at)
        if row.step == TASK_STEP_DONE and stamp is not None and now - stamp <= FINISHED_WINDOW:
            found.append(
                BriefingLine(
                    project_slug=row.goal or NOTIFY_NO_PROJECT,
                    section=SECTION_FINISHED,
                    text=f"{row.task_id} {row.title}",
                )
            )
    return tuple(found)


def digest_message(*, lines: Sequence[BriefingLine]) -> str:
    """The lines by project, at most NOTIFY_DIGEST_LINES_PER_PROJECT each; "" when none."""
    by_project: dict[str, list[BriefingLine]] = {}
    for line in lines:
        by_project.setdefault(line.project_slug, []).append(line)
    if not by_project:
        return ""
    parts = [DIGEST_HEADING]
    for project, entries in by_project.items():
        parts.append(f"{project}:")
        parts += [
            f"- {entry.section}: {entry.text}"
            for entry in entries[:NOTIFY_DIGEST_LINES_PER_PROJECT]
        ]
    return "\n".join(parts)


def own_morning(*, rows: Sequence[BoardRow], now: datetime) -> str:
    """The stalled-work digest, used when no richer morning briefing is installed."""
    return digest_message(lines=(*lines_from_rows(rows=rows), *finished_lines(rows=rows, now=now)))


def _deliver(
    *, text: str, sender: Sender, state: NotifyState, now: datetime
) -> tuple[NotifyState, str | None]:
    failure = sender(text)
    stamp = now.isoformat(timespec="seconds")
    if failure is None:
        return state.sent(at=stamp), None
    return state.failed(at=stamp, error=failure), failure


def _send_stalls(
    *, text: str, fresh: Sequence[BoardRow], sender: Sender, state: NotifyState, now: datetime
) -> tuple[NotifyState, str | None]:
    """Send the stall message; only a delivered message marks its stalls as reported."""
    if not text:
        return state, None
    state, failure = _deliver(text=text, sender=sender, state=state, now=now)
    if failure is None:
        reported = {**state.reported, **{row.task_id: row.updated_at for row in fresh}}
        state = replace(state, reported=reported)
    return state, failure


def _send_digest(
    *, text: str, sender: Sender, state: NotifyState, now: datetime
) -> tuple[NotifyState, str | None]:
    """Send the morning message; a day with nothing to say counts as sent."""
    failure = None
    if text:
        state, failure = _deliver(text=text, sender=sender, state=state, now=now)
    if failure is None:
        state = replace(state, digest_day=now.date().isoformat())
    return state, failure


def run_notify(
    *,
    board: Board,
    now: datetime,
    sender: Sender,
    state_path: Path,
    digest_hour: int,
    morning: Morning | None,
    is_dry_run: bool,
) -> NotifyReport:
    """Send what is due and record it; a failed send is retried on the next pass, not sooner."""
    rows = board_rows(board=board)
    state = load_state(path=state_path)
    state = replace(state, reported=still_reported(rows=rows, state=state))
    fresh = new_stalls(rows=rows, state=state)
    stall_text = stall_message(rows=fresh) if fresh else ""
    is_due = is_digest_due(now=now, hour=digest_hour, state=state)
    digest_text = ""
    if is_due:
        digest_text = morning(now) if morning is not None else own_morning(rows=rows, now=now)
    if is_dry_run:
        return NotifyReport(
            stall_text=stall_text, digest_text=digest_text, failures=(), is_state_written=False
        )
    state, stall_failure = _send_stalls(
        text=stall_text, fresh=fresh, sender=sender, state=state, now=now
    )
    digest_failure = None
    if is_due:
        state, digest_failure = _send_digest(text=digest_text, sender=sender, state=state, now=now)
    return NotifyReport(
        stall_text=stall_text,
        digest_text=digest_text,
        failures=tuple(f for f in (stall_failure, digest_failure) if f),
        is_state_written=save_state(path=state_path, state=state),
    )


__all__ = [
    "NotifyReport",
    "digest_message",
    "finished_lines",
    "is_digest_due",
    "new_stalls",
    "own_morning",
    "run_notify",
    "stall_message",
    "still_reported",
]
