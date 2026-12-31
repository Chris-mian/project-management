"""The daily message over the task files, registry and plans on this machine."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from ..lead.briefing import _plans_of, _registry_projects, _tasks_of
from ..task.model import Task
from ..task.store import TaskStore, machine_name
from ..taskboard.board import Board, load_board
from . import writer
from .fill import FillReport, fill_notes
from .message import daily_message
from .notes import Note, all_notes, is_asking, notes_path
from .places import Atlas
from .select import Selection, select


@dataclass(frozen=True, slots=True)
class Desk:
    """One reading of the board, its tasks and the projects they belong to."""

    board: Board
    selection: Selection
    tasks: Mapping[str, Task]
    notes: Mapping[str, Note]
    atlas: Atlas


def read_desk(*, now: datetime) -> Desk:
    board = load_board(now=now)
    projects, _ = _registry_projects()
    tasks, _ = _tasks_of(projects=projects)
    plans, _ = _plans_of(projects=projects)
    known = {task.task_id: task for task in tasks}
    rows = [row for group in board.groups for row in group.rows if row.task_id in known]
    notes = all_notes(updated_at={task_id: task.updated_at for task_id, task in known.items()})
    asking = {
        task_id
        for task_id, task in known.items()
        if is_asking(note=notes.get(task_id), task=task)
    }
    return Desk(
        board=board,
        selection=select(rows=rows, now=now, asking=asking),
        tasks=known,
        notes=notes,
        atlas=Atlas(projects=projects, plans=plans, tasks=tasks),
    )


def refresh_notes(*, now: datetime, is_sender: bool, is_message_near: bool) -> FillReport:
    """Write the notes this machine owes, close what they prove finished, and share both."""
    from ..task.sync import sync

    desk = read_desk(now=now)
    machine = machine_name()
    report = fill_notes(
        store=TaskStore(),
        selection=desk.selection,
        machine=machine,
        is_sender=is_sender,
        is_message_near=is_message_near,
        choices=desk.atlas.choices(),
        writer=writer.default_writer(),
        now=now,
    )
    if report.is_written:
        sync(paths=(notes_path(machine=machine),), message="notify: notes", wait_seconds=0)
    return report


def compose_message(*, now: datetime) -> str:
    """The message as the board and the notes on file stand now."""
    desk = read_desk(now=now)
    return daily_message(
        selection=desk.selection,
        tasks=desk.tasks,
        notes=desk.notes,
        atlas=desk.atlas,
        problem_count=len(desk.board.problems),
    )
