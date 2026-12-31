"""Close stopped tasks whose own session, read again now, ended by saying they are done."""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from ..constants import (
    NOTIFY_CLOSED_COMMIT,
    NOTIFY_CLOSED_EVENT,
    NOTIFY_CLOSED_WHY_EVENT,
    TASK_SECTION_RESULT,
    TASK_STALL_SESSION_GONE_HOURS,
    TASK_STEP_DONE,
)
from ..task.decision_briefs import check_no_required_open
from ..task.model import InvalidTaskValueError, Task
from ..task.store import TaskStore
from ..taskboard.board import BoardRow
from ..taskboard.stalled import live_sessions, owner_session
from ..tasksweep.transcripts import session_tail
from .notes import STATE_FINISHED, Note


@dataclass(slots=True)
class Closing:
    """The closed tasks' notes, still holding for them, and a line per task that would not close."""

    notes: dict[str, Note] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)


def _single_task_sessions(*, tasks: Iterable[Task]) -> frozenset[str]:
    """Sessions that own one open task: with more, their last words may be about another."""
    owners = Counter(owner_session(task=task) for task in tasks if task.is_open)
    return frozenset(session for session, count in owners.items() if session and count == 1)


def _still_ends_there(*, session: str, note: Note, now: datetime) -> bool:
    """The session's last word is the one the note read, and it has been quiet since."""
    tail = session_tail(session_id=session)
    return (
        tail is not None
        and tail.is_last_word
        and tail.said_at.isoformat() == note.session_said_at
        and now - tail.said_at >= timedelta(hours=TASK_STALL_SESSION_GONE_HOURS)
    )


def _closed(*, task: Task, row: BoardRow, note: Note, session: str) -> Task:
    """The task marked done; refused unless it is the task the board and the note saw, with no
    pull request and no required question open."""
    if not task.updated_at == row.updated_at == note.task_updated_at:
        raise InvalidTaskValueError(f"{task.task_id} changed since it was read")
    if task.pr or not task.is_open or owner_session(task=task) != session:
        raise InvalidTaskValueError(f"{task.task_id} is not its session's to close")
    check_no_required_open(task=task, action="done")
    done = (
        task.with_fields(fields={"step": TASK_STEP_DONE, "owner": ""})
        .with_log_entry(event=NOTIFY_CLOSED_WHY_EVENT)
        .with_log_entry(event=NOTIFY_CLOSED_EVENT)
    )
    if task.section(name=TASK_SECTION_RESULT).strip():
        return done
    return done.with_section(name=TASK_SECTION_RESULT, text=note.where)


def _candidates(
    *,
    rows: Sequence[BoardRow],
    tasks: Mapping[str, Task],
    notes: Mapping[str, Note],
    live: Collection[str],
) -> list[tuple[BoardRow, Note, str]]:
    """Stopped rows with a finished note, each with its session: one nobody is in, that owns no
    other open task."""
    single = _single_task_sessions(tasks=tasks.values()) - frozenset(live)
    found: list[tuple[BoardRow, Note, str]] = []
    for row in rows:
        note, task = notes.get(row.task_id), tasks.get(row.task_id)
        if note is None or task is None or note.state != STATE_FINISHED or not row.stalled:
            continue
        session = owner_session(task=task)
        if session in single:
            found.append((row, note, session))
    return found


def close_finished(
    *,
    store: TaskStore,
    rows: Sequence[BoardRow],
    tasks: Mapping[str, Task],
    notes: Mapping[str, Note],
    now: datetime,
) -> Closing:
    """Close what the notes and the sessions prove finished. A task that cannot be closed is
    left as it is; one that cannot be read or locked is also reported."""
    closing = Closing()
    live = live_sessions(now=now)
    for row, note, session in _candidates(rows=rows, tasks=tasks, notes=notes, live=live):
        if not _still_ends_there(session=session, note=note, now=now):
            continue
        try:
            task = store.edit(
                task_id=row.task_id,
                message=NOTIFY_CLOSED_COMMIT,
                change=lambda task, row=row, note=note, session=session: _closed(
                    task=task, row=row, note=note, session=session
                ),
            )
        except InvalidTaskValueError:
            continue
        except (KeyError, ValueError, OSError) as failure:
            closing.problems.append(f"{row.task_id} not closed: {failure}")
            continue
        closing.notes[row.task_id] = replace(note, task_updated_at=task.updated_at)
    return closing
