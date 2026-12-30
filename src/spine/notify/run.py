"""One notify pass: report newly stalled tasks, and send the morning message once a day."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path

from ..constants import (
    NOTIFY_DIGEST_LINES_PER_PROJECT,
    NOTIFY_DIGEST_WAIT_HOURS,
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
        row for row in rows if row.stalled and state.reported.get(row.task_id) != row.stall_key
    )


def stall_batches(*, rows: Sequence[BoardRow]) -> tuple[tuple[BoardRow, ...], ...]:
    """The new stalls in messages of at most NOTIFY_STALL_LINES_MAX tasks each."""
    size = NOTIFY_STALL_LINES_MAX
    return tuple(tuple(rows[start : start + size]) for start in range(0, len(rows), size))


def stall_message(*, rows: Sequence[BoardRow]) -> str:
    """One message naming each of `rows`."""
    return "\n".join([STALL_HEADING, *(f"- {stall_line(row=row)}" for row in rows)])


def still_reported(*, rows: Sequence[BoardRow], state: NotifyState) -> dict[str, str]:
    """Reported stalls minus tasks the board shows moving again or closed. A task the board
    could not read this pass, or whose session is still gone, keeps its record."""
    moving = {row.task_id for row in rows if not row.stalled and not row.owner_ended}
    return {task_id: key for task_id, key in state.reported.items() if task_id not in moving}


def is_digest_due(*, now: datetime, hour: int, state: NotifyState) -> bool:
    return now.hour >= hour and state.digest_day != now.date().isoformat()


def finished_lines(*, rows: Sequence[BoardRow], now: datetime) -> tuple[BriefingLine, ...]:
    """Tasks marked done in the last day."""
    found = []
    for row in rows:
        stamp = parse_stamp(text=row.finished_at)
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
    if failure is None:
        return state.sent(at=now.isoformat(timespec="seconds")), None
    return state, failure


def _send_stalls(
    *, batches: Sequence[Sequence[BoardRow]], sender: Sender, state: NotifyState, now: datetime
) -> tuple[NotifyState, str | None]:
    """Send each batch; the stalls a delivered batch names count as reported. The first failure
    stops the pass, and the rest wait for the next one."""
    for batch in batches:
        state, failure = _deliver(
            text=stall_message(rows=batch), sender=sender, state=state, now=now
        )
        if failure is not None:
            return state, failure
        reported = {**state.reported, **{row.task_id: row.stall_key for row in batch}}
        state = replace(state, reported=reported)
    return state, None


def _is_digest_ready(*, board: Board, now: datetime, hour: int) -> bool:
    """A complete read, or NOTIFY_DIGEST_WAIT_HOURS past the hour: a file that failed to read
    may hold a question the morning message should carry."""
    return not board.problems or now.hour >= hour + NOTIFY_DIGEST_WAIT_HOURS


def _send_digest(
    *, text: str, sender: Sender, state: NotifyState, now: datetime, is_complete: bool
) -> tuple[NotifyState, str | None]:
    """Send the morning message. A day with nothing to say counts as sent, but only when every
    task file was read: a file that failed to read may hold the question it should carry."""
    failure = None
    if text:
        state, failure = _deliver(text=text, sender=sender, state=state, now=now)
    elif not is_complete:
        return state, None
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
    batches = stall_batches(rows=new_stalls(rows=rows, state=state))
    stall_text = "\n\n".join(stall_message(rows=batch) for batch in batches)
    is_due = is_digest_due(now=now, hour=digest_hour, state=state)
    digest_text = ""
    if is_due:
        digest_text = morning(now) if morning is not None else own_morning(rows=rows, now=now)
    if is_dry_run:
        return NotifyReport(
            stall_text=stall_text, digest_text=digest_text, failures=(), is_state_written=False
        )
    state, stall_failure = _send_stalls(batches=batches, sender=sender, state=state, now=now)
    digest_failure = None
    if is_due and _is_digest_ready(board=board, now=now, hour=digest_hour):
        state, digest_failure = _send_digest(
            text=digest_text, sender=sender, state=state, now=now, is_complete=not board.problems
        )
    failures = tuple(f for f in (stall_failure, digest_failure) if f)
    is_owed = is_digest_due(now=now, hour=digest_hour, state=state)
    has_sent = bool(batches or digest_text) and not is_owed
    state = _with_outcome(state=state, failures=failures, has_sent=has_sent, now=now)
    return NotifyReport(
        stall_text=stall_text,
        digest_text=digest_text,
        failures=failures,
        is_state_written=save_state(path=state_path, state=state),
    )


def _with_outcome(
    *, state: NotifyState, failures: Sequence[str], has_sent: bool, now: datetime
) -> NotifyState:
    """Record this pass's failure, or clear the last one when everything went through."""
    if failures:
        return state.failed(at=now.isoformat(timespec="seconds"), error="; ".join(failures))
    return state.cleared() if has_sent else state


__all__ = [
    "NotifyReport",
    "digest_message",
    "finished_lines",
    "is_digest_due",
    "new_stalls",
    "own_morning",
    "run_notify",
    "stall_batches",
    "stall_message",
    "still_reported",
]
