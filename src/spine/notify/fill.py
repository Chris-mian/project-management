"""Write the notes this machine owes, then close the stopped tasks they prove finished."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime

from ..classify.client import ModelUnavailableError
from ..constants import (
    NOTES_PARALLEL_CALLS,
    NOTES_PER_PASS_MAX,
    NOTIFY_CLOSED_MAX,
    NOTIFY_MOVING_MAX,
    NOTIFY_NEEDS_MAX,
)
from ..task.model import Task, render_task
from ..task.store import TaskStore
from ..taskboard.board import BoardRow
from ..taskboard.stalled import OWNER_SEPARATOR, owner_session
from ..tasksweep.transcripts import SessionTail, has_privilege_stamp, session_tail
from .close import close_finished
from .notes import STATE_FINISHED, Note, all_notes, load_notes, notes_path, save_notes
from .select import MOVING_STEPS, Selection
from .writer import NoteWriter, PlanChoice


@dataclass(frozen=True, slots=True)
class FillReport:
    """Whether this machine's notes file changed, the tasks closed, and what went wrong."""

    is_written: bool = False
    closed: tuple[str, ...] = ()
    problems: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Job:
    """One task whose note is missing or out of date."""

    task: Task
    tail: SessionTail | None


def _wanted(*, selection: Selection) -> tuple[BoardRow, ...]:
    """Every stopped row, since it may be finished, and every one at work that asks something;
    then the rows the message can name."""
    may_have_moved = [
        row for row in selection.needs if row.stalled or row.step in MOVING_STEPS
    ]
    shown = (
        *may_have_moved,
        *selection.needs[:NOTIFY_NEEDS_MAX],
        *selection.moving[:NOTIFY_MOVING_MAX],
        *selection.closed[:NOTIFY_CLOSED_MAX],
    )
    return tuple({row.task_id: row for row in shown}.values())


def _said_at(*, tail: SessionTail | None) -> str:
    return tail.said_at.isoformat() if tail is not None else ""


def _is_owned_here(*, task: Task, machine: str) -> bool:
    return task.owner.partition(OWNER_SEPARATOR)[0].strip() == machine


def _own_tail(*, task: Task, machine: str) -> SessionTail | None:
    """The last words of the task's session, when that session ran on this machine."""
    if not _is_owned_here(task=task, machine=machine):
        return None
    return session_tail(session_id=owner_session(task=task))


def _is_current(*, note: Note | None, task: Task, tail: SessionTail) -> bool:
    """The note was written from this state of the task and these last words, and a finish it
    reports is still the session's last word."""
    return (
        note is not None
        and note.task_updated_at == task.updated_at
        and note.session_said_at == _said_at(tail=tail)
        and (tail.is_last_word or note.state != STATE_FINISHED)
    )


def _without_unheard(*, notes: Mapping[str, Note], unheard: Collection[str]) -> dict[str, Note]:
    """The notes, less those written from a session that may no longer be read."""
    return {
        task_id: note
        for task_id, note in notes.items()
        if not note.session_said_at or task_id not in unheard
    }


def _job(
    *, task: Task, tail: SessionTail | None, is_sender: bool, mine: Note | None, has_note: bool
) -> Job | None:
    """The call this machine owes the task: for its own sessions when the task or the session
    moved; for the rest only on the sender, when no machine's note holds."""
    if has_privilege_stamp(text=render_task(task=task)):
        return None
    if tail is None:
        return Job(task=task, tail=None) if is_sender and not has_note else None
    return None if _is_current(note=mine, task=task, tail=tail) else Job(task=task, tail=tail)


def _jobs(
    *,
    tasks: Mapping[str, Task],
    tails: Mapping[str, SessionTail | None],
    is_sender: bool,
    mine: Mapping[str, Note],
) -> list[Job]:
    """The calls this machine owes, most pressing first."""
    known = all_notes(updated_at={task_id: task.updated_at for task_id, task in tasks.items()})
    owed = (
        _job(
            task=tasks[task_id],
            tail=tail,
            is_sender=is_sender,
            mine=mine.get(task_id),
            has_note=task_id in known,
        )
        for task_id, tail in tails.items()
    )
    return [job for job in owed if job is not None]


def _write_one(
    *, job: Job, writer: NoteWriter, choices: Sequence[PlanChoice], now: datetime
) -> Note | None:
    try:
        note = writer.write(task=job.task, tail=job.tail, choices=choices)
    except ModelUnavailableError:
        return None
    return replace(
        note,
        task_updated_at=job.task.updated_at,
        session_said_at=_said_at(tail=job.tail),
        written_at=now.isoformat(timespec="seconds"),
    )


def _write_all(
    *, jobs: Sequence[Job], writer: NoteWriter, choices: Sequence[PlanChoice], now: datetime
) -> dict[str, Note]:
    with ThreadPoolExecutor(max_workers=NOTES_PARALLEL_CALLS) as pool:
        calls = [
            pool.submit(_write_one, job=job, writer=writer, choices=choices, now=now)
            for job in jobs
        ]
    notes = {job.task.task_id: call.result() for job, call in zip(jobs, calls, strict=True)}
    return {task_id: note for task_id, note in notes.items() if note is not None}


def fill_notes(
    *,
    store: TaskStore,
    selection: Selection,
    machine: str,
    is_sender: bool,
    is_message_near: bool,
    choices: Sequence[PlanChoice],
    writer: NoteWriter,
    now: datetime,
) -> FillReport:
    """Write this machine's notes, NOTES_PER_PASS_MAX at most, and close what they prove
    finished. Until the message is near, only stopped tasks are read: work in progress changes
    every pass."""
    path = notes_path(machine=machine)
    tasks = {task.task_id: task for task in store.all()}
    rows = [row for row in _wanted(selection=selection) if row.task_id in tasks]
    tails = {
        row.task_id: _own_tail(task=tasks[row.task_id], machine=machine)
        for row in rows
        if is_message_near or row.stalled
    }
    unheard = [
        task_id
        for task_id, tail in tails.items()
        if tail is None and _is_owned_here(task=tasks[task_id], machine=machine)
    ]
    mine = _without_unheard(notes=load_notes(path=path), unheard=unheard)
    jobs = _jobs(tasks=tasks, tails=tails, is_sender=is_sender, mine=mine)
    fresh = _write_all(
        jobs=jobs[:NOTES_PER_PASS_MAX], writer=writer, choices=choices, now=now
    )
    # A note whose task or session moved is gone even when its replacement failed.
    outdated = {job.task.task_id for job in jobs}
    listed = (*selection.needs, *selection.moving, *selection.closed)
    held = {row.task_id for row in listed} - outdated
    notes = {task_id: note for task_id, note in mine.items() if task_id in held} | fresh
    closing = close_finished(store=store, rows=rows, tasks=tasks, notes=notes, now=now)
    return FillReport(
        is_written=save_notes(path=path, notes=notes | closing.notes),
        closed=tuple(closing.notes),
        problems=tuple(closing.problems),
    )
