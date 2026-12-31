"""Stalled work: a task with a go that stopped moving, and the lines that tell Chris about it.

A task is stalled when it is open, has a go on file or sits at working / in review, its next
move is not Chris's, and either nothing has changed on it for `TASK_STALE_AFTER_HOURS` or the
session that claimed it has ended with text left under Missing. This is the board's `stale`
flag narrowed to work that was approved; there is no second clock.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from ..constants import (
    NOTIFY_NO_PROJECT,
    TASK_CLOSED_STEPS,
    TASK_SECTION_LOG,
    TASK_SECTION_MISSING,
    TASK_SECTION_RESULT,
    TASK_STALE_AFTER_HOURS,
    TASK_STALL_LAST_LINE_MAX_CHARS,
    TASK_STALL_QUIET,
    TASK_STALL_SESSION_ENDED,
    TASK_STALL_SESSION_GONE_HOURS,
    TASK_STALL_STEPS,
    TASK_STALL_UNTIMED,
)
from ..task.model import Task
from ..taskrun.constants import GO_BY_SESSION

if TYPE_CHECKING:
    from .board import BoardRow

SECTION_STALLED = "stalled"
SECTION_WAITS = "waits"
LOG_LINE_PREFIX = "- "
AGE_SUFFIX = " ago"
OWNER_SEPARATOR = ":"
# Log events that say a session opened the task and nothing about the work.
BOOKKEEPING_EVENT = re.compile(r"^- \S+ (?:created from|started by session|card written)\b")


@dataclass(frozen=True, slots=True)
class BriefingLine:
    """One line of the morning message, filed under a project and a section."""

    project_slug: str
    section: str
    text: str


def _is_approved(*, task: Task) -> bool:
    return task.is_open and (bool(task.go_by) or task.step in TASK_STALL_STEPS)


def can_resume(*, task: Task) -> bool:
    """Whether Home's Resume can hand the task to the runner: a card and a go given outside a
    session. Work the autonomy rule started has no go, and is left to the task panel."""
    return (
        task.is_open
        and task.has_card
        and bool(task.go_by)
        and not task.go_by.startswith(GO_BY_SESSION)
    )


def owner_session(*, task: Task) -> str:
    """The session id in the task's owner (`<machine>:<session id>`), or ""."""
    return task.owner.partition(OWNER_SEPARATOR)[2].strip()


def _session_ended(*, task: Task, ended_sessions: Collection[str]) -> bool:
    session = owner_session(task=task)
    has_work_left = bool(task.section(name=TASK_SECTION_MISSING).strip())
    return bool(session) and has_work_left and session in ended_sessions


def stall_reason(
    *,
    task: Task,
    updated: datetime | None,
    now: datetime,
    waits_on_chris: bool,
    ended_sessions: Collection[str] = (),
) -> str:
    """Why the task is stalled: quiet, session_ended, untimed (no readable time), or ""."""
    if not _is_approved(task=task) or waits_on_chris:
        return ""
    if updated is None:
        return TASK_STALL_UNTIMED
    is_left_quiet = now - updated >= timedelta(hours=TASK_STALL_SESSION_GONE_HOURS)
    if is_left_quiet and _session_ended(task=task, ended_sessions=ended_sessions):
        return TASK_STALL_SESSION_ENDED
    if now - updated >= timedelta(hours=TASK_STALE_AFTER_HOURS):
        return TASK_STALL_QUIET
    return ""


def _short(*, text: str) -> str:
    text = " ".join(text.split())
    limit = TASK_STALL_LAST_LINE_MAX_CHARS
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def last_line(*, task: Task) -> str:
    """What the task was doing last: the last line of its Result, else its last Log event that
    is about the work."""
    for name in (TASK_SECTION_RESULT, TASK_SECTION_LOG):
        lines = [
            line.strip()
            for line in task.section(name=name).splitlines()
            if line.strip() and not BOOKKEEPING_EVENT.match(line.strip())
        ]
        if not lines:
            continue
        line = lines[-1]
        if name == TASK_SECTION_LOG and line.startswith(LOG_LINE_PREFIX):
            line = line[len(LOG_LINE_PREFIX) :].partition(" ")[2] or line
        return _short(text=line.removeprefix(LOG_LINE_PREFIX))
    return ""


def ended_sessions(*, now: datetime) -> frozenset[str]:
    """Session ids this machine saw report and that have been silent for
    TASK_STALL_SESSION_GONE_HOURS. Another machine's sessions are not known here, so their
    tasks stall only by the clock."""
    try:
        from ..live.store import LiveStore

        everyone = LiveStore().live_sessions(include_stale=True)
    except Exception:  # noqa: BLE001 - a broken session store must not break the board.
        return frozenset()
    cutoff = now - timedelta(hours=TASK_STALL_SESSION_GONE_HOURS)
    return frozenset(
        session.session_id
        for session in everyone
        if (seen := _aware(text=session.updated_at)) is not None and seen < cutoff
    )


def known_live_sessions(*, now: datetime) -> frozenset[str]:
    """Session ids that reported to this machine within TASK_STALL_SESSION_GONE_HOURS, the same
    window that calls a session ended, or at a time that does not read. Raises when the session
    store cannot be read."""
    from ..live.store import LiveStore

    cutoff = now - timedelta(hours=TASK_STALL_SESSION_GONE_HOURS)
    return frozenset(
        session.session_id
        for session in LiveStore().live_sessions(include_stale=True)
        if (seen := _aware(text=session.updated_at)) is None or seen >= cutoff
    )


def live_sessions(*, now: datetime) -> frozenset[str]:
    """`known_live_sessions`, or none when the session store cannot be read."""
    try:
        return known_live_sessions(now=now)
    except Exception:  # noqa: BLE001 - a broken session store must not break a write.
        return frozenset()


def _aware(*, text: str) -> datetime | None:
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return None
    return stamp if stamp.tzinfo is not None else stamp.astimezone()


def stall_line(*, row: BoardRow) -> str:
    """One line on a stalled board row: id, title, how long quiet, what it did last."""
    parts = [f"{row.task_id} {row.title}"]
    if row.age:
        parts.append(f"quiet {row.age.removesuffix(AGE_SUFFIX)}")
    if row.stall_reason == TASK_STALL_SESSION_ENDED:
        parts.append("its session ended with work left")
    if row.last_line:
        parts.append(f"last: {row.last_line}")
    return _short(text=" · ".join(parts))


def waits_line(*, row: BoardRow) -> str:
    """One line on a row that waits on Chris: id, title and its first open question."""
    question = next(iter(row.questions), "") or row.status
    return _short(text=f"{row.task_id} {row.title} · {question}")


def lines_from_rows(*, rows: Sequence[BoardRow]) -> tuple[BriefingLine, ...]:
    """Stalled rows first, then rows waiting on Chris, each filed under its project."""
    stalled = [
        BriefingLine(
            project_slug=row.goal or NOTIFY_NO_PROJECT,
            section=SECTION_STALLED,
            text=stall_line(row=row),
        )
        for row in rows
        if row.stalled
    ]
    waits = [
        BriefingLine(
            project_slug=row.goal or NOTIFY_NO_PROJECT,
            section=SECTION_WAITS,
            text=waits_line(row=row),
        )
        for row in rows
        if row.waiting_on_you and row.step not in TASK_CLOSED_STEPS
    ]
    return (*stalled, *waits)


def briefing_lines(*, now: datetime) -> tuple[BriefingLine, ...]:
    """The stalled and waiting lines for the morning message, read from the board now."""
    from .board import load_board

    board = load_board(now=now)
    rows = [row for group in board.groups for row in group.rows]
    return lines_from_rows(rows=rows)


__all__ = [
    "SECTION_STALLED",
    "SECTION_WAITS",
    "BriefingLine",
    "briefing_lines",
    "can_resume",
    "ended_sessions",
    "known_live_sessions",
    "last_line",
    "lines_from_rows",
    "live_sessions",
    "owner_session",
    "stall_line",
    "stall_reason",
    "waits_line",
]
