"""The daily message: what needs an answer, what is moving, what closed."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from ..constants import (
    NOTIFY_CLOSED_MAX,
    NOTIFY_MOVING_MAX,
    NOTIFY_NEEDS_MAX,
    TASK_SECTION_RESULT,
    TASK_STEP_CARD_READY,
    TASK_STEP_IN_REVIEW,
)
from ..task.decision_briefs import open_briefs
from ..task.model import Task
from ..taskboard.board import BoardRow
from .notes import Note, is_asking
from .places import Atlas, Place, heading, progress_bar
from .select import Selection

NEEDS_TITLE = "NEEDS YOUR DECISION"
MOVING_TITLE = "MOVING, NOTHING TO DO"
CLOSED_TITLE = "CLOSED"
REOPEN_HINT = "Closed by mistake? Reopen it on the board."
BULLET = "• "
MORE_NOTE = "{count} more on the board."
UNREAD_NOTE = "{count} task files could not be read; what they hold is missing here (see Home)."
NO_RECORD = "No progress is on record."
STOPPED_QUESTION = "This stopped and nobody is on it. Pick it up again?"
STOPPED_SUGGESTION = "yes"
STEP_QUESTIONS = {
    TASK_STEP_CARD_READY: "The plan is ready. Start it?",
    TASK_STEP_IN_REVIEW: "The result is ready. Is it good to close?",
}
DEFAULT_QUESTION = "It waits for you. What next?"

EntryText = Callable[..., str]


def _where(*, task: Task, note: Note | None) -> str:
    """The note's line, else the task's title and the last line of its own result."""
    if note is not None:
        return note.where
    lines = [
        line.strip("- ").strip() for line in task.section(name=TASK_SECTION_RESULT).splitlines()
    ]
    return f"{task.title}: {next((line for line in reversed(lines) if line), NO_RECORD)}"


def question_for(*, row: BoardRow, task: Task, note: Note | None) -> tuple[str, str]:
    """The one question a row asks and the suggested answer; the suggestion may be ""."""
    if note is not None and is_asking(note=note, task=task):
        return note.question, note.suggestion
    brief = next(iter(open_briefs(task=task)), None)
    if brief is not None:
        return brief.question, brief.parts.recommendation
    if row.stalled:
        return STOPPED_QUESTION, STOPPED_SUGGESTION
    return STEP_QUESTIONS.get(row.step, DEFAULT_QUESTION), ""


def _by_place(
    *, rows: Sequence[BoardRow], places: Mapping[str, Place]
) -> dict[Place, list[BoardRow]]:
    grouped: dict[Place, list[BoardRow]] = {}
    for row in rows:
        grouped.setdefault(places[row.task_id], []).append(row)
    return grouped


def _part(
    *,
    title: str,
    rows: Sequence[BoardRow],
    limit: int,
    places: Mapping[str, Place],
    entry: EntryText,
) -> str:
    """One part: its title and count, then its rows under their project and milestone."""
    if not rows:
        return ""
    lines = [f"{title} ({len(rows)})"]
    for place, own in _by_place(rows=rows[:limit], places=places).items():
        bar = progress_bar(done=place.done, total=place.total)
        lines += ["", heading(place=place), *([bar] if bar else []), *(entry(row) for row in own)]
    if len(rows) > limit:
        lines += ["", MORE_NOTE.format(count=len(rows) - limit)]
    return "\n".join(lines)


def _statement(*, row: BoardRow, task: Task, note: Note | None) -> str:
    return f"{BULLET}{_where(task=task, note=note)} ({row.task_id})"


def _question(*, row: BoardRow, task: Task, note: Note | None) -> str:
    """The row's line with its question and suggested answer under it."""
    question, suggestion = question_for(row=row, task=task, note=note)
    advice = f" Suggested: {suggestion}" if suggestion else ""
    return f"{_statement(row=row, task=task, note=note)}\n   → {question}{advice}"


def daily_message(
    *,
    selection: Selection,
    tasks: Mapping[str, Task],
    notes: Mapping[str, Note],
    atlas: Atlas,
    problem_count: int = 0,
) -> str:
    """The three parts, each left out when empty; "" when there is nothing to say."""

    def part(*, title: str, rows: Sequence[BoardRow], limit: int, line: EntryText) -> str:
        shown = {row.task_id: (tasks[row.task_id], notes.get(row.task_id)) for row in rows}
        return _part(
            title=title,
            rows=rows,
            limit=limit,
            places={key: atlas.place(task=task, note=note) for key, (task, note) in shown.items()},
            entry=lambda row: line(row=row, task=shown[row.task_id][0], note=shown[row.task_id][1]),
        )

    parts = (
        part(title=NEEDS_TITLE, rows=selection.needs, limit=NOTIFY_NEEDS_MAX, line=_question),
        part(title=MOVING_TITLE, rows=selection.moving, limit=NOTIFY_MOVING_MAX, line=_statement),
        part(title=CLOSED_TITLE, rows=selection.closed, limit=NOTIFY_CLOSED_MAX, line=_statement),
        REOPEN_HINT if selection.closed else "",
        UNREAD_NOTE.format(count=problem_count) if problem_count else "",
    )
    return "\n\n".join(text for text in parts if text)
