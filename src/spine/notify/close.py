"""Close stopped tasks whose own session, read again now, ended by saying they are done.

A finish that does not meet every condition here is left for the message to ask about.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from ..constants import (
    NOTIFY_CLOSED_COMMIT,
    NOTIFY_CLOSED_EVENT,
    NOTIFY_CLOSED_WHY_EVENT,
    TASK_SECTION_MISSING,
    TASK_SECTION_RESULT,
    TASK_STALL_SESSION_GONE_HOURS,
    TASK_STEP_DONE,
)
from ..task.decision_briefs import check_no_required_open
from ..task.model import InvalidTaskValueError, Task
from ..task.store import TaskStore
from ..taskboard.board import BoardRow
from ..taskboard.stalled import known_live_sessions, owner_session
from ..tasksweep.transcripts import session_tail
from .notes import STATE_FINISHED, Note
from .writer import sentences

# A task id stands alone: `T1-backup`, `T1.2` and `T1/T2` do not name T1.
NAME_START = r"(?<![^\s(\[（，、：；])"
NAME_END = r"(?![^\s)\],;:），、：；])"


@dataclass(slots=True)
class Closing:
    """The closed tasks' notes, still holding for them, and a line per task that would not close."""

    notes: dict[str, Note] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)


def _single_task_sessions(*, tasks: Iterable[Task]) -> frozenset[str]:
    """Sessions that own one open task: with more, their last words may be about another."""
    owners = Counter(owner_session(task=task) for task in tasks if task.is_open)
    return frozenset(session for session, count in owners.items() if session and count == 1)


def _is_named(*, task: Task, note: Note) -> bool:
    """Every sentence that proves the finish names this task, so none is about another."""
    name = re.compile(NAME_START + re.escape(task.task_id) + NAME_END, re.IGNORECASE)
    proof = sentences(text=note.evidence)
    return bool(proof) and all(name.search(sentence) for sentence in proof)


def _still_ends_there(*, task: Task, note: Note, now: datetime) -> bool:
    """The session's last word is the one the note read, and it has been quiet since."""
    session = owner_session(task=task)
    tail = session_tail(session_id=session)
    return (
        tail is not None
        and session not in known_live_sessions(now=now)
        and tail.is_last_word
        and tail.said_at.isoformat() == note.session_said_at
        and now - tail.said_at >= timedelta(hours=TASK_STALL_SESSION_GONE_HOURS)
    )


def _closed(*, task: Task, row: BoardRow, note: Note, now: datetime) -> Task:
    """The task marked done; refused unless it is the task the board and the note saw, nothing
    on it is open or missing, and its session still ends on the words that prove it."""
    if not task.updated_at == row.updated_at == note.task_updated_at:
        raise InvalidTaskValueError(f"{task.task_id} changed since it was read")
    if task.pr or not task.is_open or task.section(name=TASK_SECTION_MISSING).strip():
        raise InvalidTaskValueError(f"{task.task_id} has work on file that is not finished")
    check_no_required_open(task=task, action="done")
    if not _is_named(task=task, note=note):
        raise InvalidTaskValueError(f"{task.task_id}: the finish does not name it")
    if not _still_ends_there(task=task, note=note, now=now):
        raise InvalidTaskValueError(f"{task.task_id}: its session does not end on this finish")
    done = (
        task.with_fields(fields={"step": TASK_STEP_DONE, "owner": ""})
        .with_log_entry(event=NOTIFY_CLOSED_WHY_EVENT)
        .with_log_entry(event=NOTIFY_CLOSED_EVENT)
    )
    if task.section(name=TASK_SECTION_RESULT).strip():
        return done
    return done.with_section(name=TASK_SECTION_RESULT, text=note.where)


def _candidates(
    *, rows: Sequence[BoardRow], tasks: Mapping[str, Task], notes: Mapping[str, Note]
) -> list[tuple[BoardRow, Note]]:
    """Stopped rows with a finished note whose session owns no other open task."""
    single = _single_task_sessions(tasks=tasks.values())
    return [
        (row, notes[row.task_id])
        for row in rows
        if row.stalled
        and row.task_id in notes
        and notes[row.task_id].state == STATE_FINISHED
        and owner_session(task=tasks[row.task_id]) in single
    ]


def close_finished(
    *,
    store: TaskStore,
    rows: Sequence[BoardRow],
    tasks: Mapping[str, Task],
    notes: Mapping[str, Note],
    now: datetime,
) -> Closing:
    """Close what the notes and the sessions prove finished. A task that is not proved is left
    as it is; one that cannot be checked, read or locked is also reported."""
    closing = Closing()
    for row, note in _candidates(rows=rows, tasks=tasks, notes=notes):
        try:
            task = store.edit(
                task_id=row.task_id,
                message=NOTIFY_CLOSED_COMMIT,
                change=lambda task, row=row, note=note: _closed(
                    task=task, row=row, note=note, now=now
                ),
            )
        except InvalidTaskValueError:
            continue
        except Exception as failure:  # noqa: BLE001 - one task must not cost the others.
            closing.problems.append(f"{row.task_id} not closed: {failure}")
            continue
        closing.notes[row.task_id] = replace(note, task_updated_at=task.updated_at)
    return closing
