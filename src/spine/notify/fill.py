"""Write the notes this machine owes, and close stopped tasks whose session says they are done."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from ..classify.client import ModelUnavailableError
from ..constants import (
    NOTES_PARALLEL_CALLS,
    NOTES_PER_PASS_MAX,
    NOTIFY_CLOSED_MAX,
    NOTIFY_MOVING_MAX,
    NOTIFY_NEEDS_MAX,
    TASK_SECTION_RESULT,
    TASK_STALL_SESSION_GONE_HOURS,
    TASK_STEP_DONE,
)
from ..task.decision_briefs import check_no_required_open
from ..task.model import InvalidTaskValueError, Task, render_task
from ..task.store import TaskStore
from ..taskboard.board import BoardRow, parse_stamp
from ..taskboard.stalled import OWNER_SEPARATOR, owner_session
from ..tasksweep.transcripts import SessionTail, has_privilege_stamp, session_tail
from .notes import STATE_FINISHED, Note, all_notes, load_notes, notes_path, save_notes
from .select import Selection
from .writer import NoteWriter, PlanChoice

# The first word is what marks the finish time in the log.
CLOSED_EVENT = "done"
CLOSED_WHY_EVENT = "closed by spine: its session reported it finished"


@dataclass(frozen=True, slots=True)
class Job:
    """One task whose note is missing or out of date."""

    task: Task
    tail: SessionTail | None


def _wanted(*, selection: Selection) -> tuple[BoardRow, ...]:
    """Every stopped row, since it may be finished, then the rows the message can name."""
    stopped = [row for row in selection.needs if row.stalled]
    shown = (
        *stopped,
        *selection.needs[:NOTIFY_NEEDS_MAX],
        *selection.moving[:NOTIFY_MOVING_MAX],
        *selection.closed[:NOTIFY_CLOSED_MAX],
    )
    return tuple({row.task_id: row for row in shown}.values())


def _said_at(*, tail: SessionTail | None) -> str:
    return tail.said_at.isoformat() if tail is not None else ""


def _job(
    *, task: Task, machine: str, is_sender: bool, mine: Note | None, anyone: Note | None
) -> Job | None:
    """The call this machine owes the task: for its own sessions when the task or the session
    moved; for the rest only on the sender, when no machine's note holds."""
    if has_privilege_stamp(text=render_task(task=task)):
        return None
    is_mine = task.owner.partition(OWNER_SEPARATOR)[0].strip() == machine
    tail = session_tail(session_id=owner_session(task=task)) if is_mine else None
    if tail is None:
        return Job(task=task, tail=None) if is_sender and anyone is None else None
    is_current = (
        mine is not None
        and mine.task_updated_at == task.updated_at
        and mine.session_said_at == _said_at(tail=tail)
    )
    return None if is_current else Job(task=task, tail=tail)


def _jobs(
    *,
    rows: Sequence[BoardRow],
    tasks: Mapping[str, Task],
    machine: str,
    is_sender: bool,
    mine: Mapping[str, Note],
) -> list[Job]:
    """The calls this pass makes, at most NOTES_PER_PASS_MAX; the rest wait for the next."""
    anyone = all_notes(updated_at={task_id: task.updated_at for task_id, task in tasks.items()})
    jobs: list[Job] = []
    for row in rows:
        if row.task_id not in tasks or len(jobs) == NOTES_PER_PASS_MAX:
            continue
        job = _job(
            task=tasks[row.task_id],
            machine=machine,
            is_sender=is_sender,
            mine=mine.get(row.task_id),
            anyone=anyone.get(row.task_id),
        )
        if job is not None:
            jobs.append(job)
    return jobs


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


def _can_close(*, row: BoardRow, note: Note, now: datetime) -> bool:
    """Only a stopped task, with no pull request on file, whose session has gone quiet."""
    said_at = parse_stamp(text=note.session_said_at)
    return (
        note.state == STATE_FINISHED
        and row.stalled
        and not row.pr
        and said_at is not None
        and now - said_at >= timedelta(hours=TASK_STALL_SESSION_GONE_HOURS)
    )


def _closed(*, task: Task, note: Note) -> Task:
    """The task marked done, unless it changed since the note or a required question is open."""
    if task.updated_at != note.task_updated_at:
        raise InvalidTaskValueError(f"{task.task_id} changed since it was read")
    check_no_required_open(task=task, action="done")
    done = (
        task.with_fields(fields={"step": TASK_STEP_DONE, "owner": ""})
        .with_log_entry(event=CLOSED_WHY_EVENT)
        .with_log_entry(event=CLOSED_EVENT)
    )
    if task.section(name=TASK_SECTION_RESULT).strip():
        return done
    return done.with_section(name=TASK_SECTION_RESULT, text=note.where)


def close_finished(
    *, store: TaskStore, rows: Sequence[BoardRow], notes: Mapping[str, Note], now: datetime
) -> dict[str, Note]:
    """Close what the notes prove finished; the closed tasks' notes, still holding for them."""
    closed: dict[str, Note] = {}
    for row in rows:
        note = notes.get(row.task_id)
        if note is None or not _can_close(row=row, note=note, now=now):
            continue
        try:
            task = store.edit(
                task_id=row.task_id,
                message="closed by spine, its session finished it",
                change=lambda task, note=note: _closed(task=task, note=note),
            )
        except (InvalidTaskValueError, KeyError):
            continue
        closed[row.task_id] = replace(note, task_updated_at=task.updated_at)
    return closed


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
) -> tuple[bool, tuple[str, ...]]:
    """Whether this machine's notes file changed, and the ids of the tasks it closed. Until the
    message is near, only stopped tasks are read: work in progress changes every pass."""
    path = notes_path(machine=machine)
    mine = load_notes(path=path)
    tasks = {task.task_id: task for task in store.all()}
    rows = _wanted(selection=selection)
    due = rows if is_message_near else [row for row in rows if row.stalled]
    jobs = _jobs(rows=due, tasks=tasks, machine=machine, is_sender=is_sender, mine=mine)
    fresh = _write_all(jobs=jobs, writer=writer, choices=choices, now=now)
    # A task the message can no longer name needs no note.
    notes = {row.task_id: mine[row.task_id] for row in rows if row.task_id in mine} | fresh
    closed = close_finished(store=store, rows=rows, notes=notes, now=now)
    return save_notes(path=path, notes=notes | closed), tuple(closed)
