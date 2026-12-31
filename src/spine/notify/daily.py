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
from .fill import fill_notes
from .message import daily_message
from .notes import all_notes, notes_path
from .places import Atlas
from .select import Selection, select


@dataclass(frozen=True, slots=True)
class Desk:
    """One reading of the board, its tasks and the projects they belong to."""

    board: Board
    selection: Selection
    tasks: Mapping[str, Task]
    atlas: Atlas


def read_desk(*, now: datetime) -> Desk:
    board = load_board(now=now)
    projects, _ = _registry_projects()
    tasks, _ = _tasks_of(projects=projects)
    plans, _ = _plans_of(projects=projects)
    known = {task.task_id: task for task in tasks}
    rows = [row for group in board.groups for row in group.rows if row.task_id in known]
    return Desk(
        board=board,
        selection=select(rows=rows, now=now),
        tasks=known,
        atlas=Atlas(projects=projects, plans=plans, tasks=tasks),
    )


def refresh_notes(
    *, now: datetime, is_sender: bool, is_message_near: bool
) -> tuple[str, ...]:
    """Write the notes this machine owes and share them; the ids of the tasks it closed."""
    from ..task.sync import sync

    desk = read_desk(now=now)
    machine = machine_name()
    is_written, closed = fill_notes(
        store=TaskStore(),
        selection=desk.selection,
        machine=machine,
        is_sender=is_sender,
        is_message_near=is_message_near,
        choices=desk.atlas.choices(),
        writer=writer.default_writer(),
        now=now,
    )
    if is_written:
        sync(paths=(notes_path(machine=machine),), message="notify: notes", wait_seconds=0)
    return closed


def compose_message(*, now: datetime) -> str:
    """The message as the board and the notes on file stand now."""
    desk = read_desk(now=now)
    updated_at = {task_id: task.updated_at for task_id, task in desk.tasks.items()}
    return daily_message(
        selection=desk.selection,
        tasks=desk.tasks,
        notes=all_notes(updated_at=updated_at),
        atlas=desk.atlas,
        problem_count=len(desk.board.problems),
    )
