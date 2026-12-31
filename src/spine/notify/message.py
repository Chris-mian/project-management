"""The daily message: what needs an answer, what is moving, what closed."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from ..constants import (
    NOTIFY_BULLET,
    NOTIFY_CARD_QUESTION,
    NOTIFY_CLOSED_MAX,
    NOTIFY_CLOSED_TITLE,
    NOTIFY_DEFAULT_QUESTION,
    NOTIFY_FINISHED_QUESTION,
    NOTIFY_MORE_NOTE,
    NOTIFY_MOVING_MAX,
    NOTIFY_MOVING_TITLE,
    NOTIFY_NEEDS_MAX,
    NOTIFY_NEEDS_TITLE,
    NOTIFY_NO_RECORD,
    NOTIFY_REOPEN_HINT,
    NOTIFY_REVIEW_QUESTION,
    NOTIFY_STOPPED_QUESTION,
    NOTIFY_UNREAD_NOTE,
    TASK_SECTION_RESULT,
    TASK_STEP_CARD_READY,
    TASK_STEP_IN_REVIEW,
)
from ..task.decision_briefs import open_briefs
from ..task.model import Task
from ..taskboard.board import BoardRow
from .notes import STATE_FINISHED, Note, is_asking
from .places import Atlas, Place, heading, progress_bar
from .select import Selection

STEP_QUESTIONS = {
    TASK_STEP_CARD_READY: NOTIFY_CARD_QUESTION,
    TASK_STEP_IN_REVIEW: NOTIFY_REVIEW_QUESTION,
}

EntryText = Callable[..., str]


def _where(*, task: Task, note: Note | None) -> str:
    """The note's line, else the task's title and the last line of its own result."""
    if note is not None:
        return note.where
    lines = [
        line.strip("- ").strip() for line in task.section(name=TASK_SECTION_RESULT).splitlines()
    ]
    return f"{task.title}: {next((line for line in reversed(lines) if line), NOTIFY_NO_RECORD)}"


def question_for(*, row: BoardRow, task: Task, note: Note | None) -> tuple[str, str]:
    """The one question a row asks and the suggested answer; the suggestion may be ""."""
    if note is not None and is_asking(note=note, task=task):
        return note.question, note.suggestion
    brief = next(iter(open_briefs(task=task)), None)
    if brief is not None:
        return brief.question, brief.parts.recommendation
    if row.stalled:
        is_done = note is not None and note.state == STATE_FINISHED
        return NOTIFY_FINISHED_QUESTION if is_done else NOTIFY_STOPPED_QUESTION
    return STEP_QUESTIONS.get(row.step, NOTIFY_DEFAULT_QUESTION)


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
        lines += ["", heading(place=place), *([bar] if bar else []), *(entry(row=row) for row in own)]
    if len(rows) > limit:
        lines += ["", NOTIFY_MORE_NOTE.format(count=len(rows) - limit)]
    return "\n".join(lines)


def _statement(*, row: BoardRow, task: Task, note: Note | None) -> str:
    return f"{NOTIFY_BULLET}{_where(task=task, note=note)} ({row.task_id})"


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
        part(title=NOTIFY_NEEDS_TITLE, rows=selection.needs, limit=NOTIFY_NEEDS_MAX, line=_question),
        part(title=NOTIFY_MOVING_TITLE, rows=selection.moving, limit=NOTIFY_MOVING_MAX, line=_statement),
        part(title=NOTIFY_CLOSED_TITLE, rows=selection.closed, limit=NOTIFY_CLOSED_MAX, line=_statement),
        NOTIFY_REOPEN_HINT if selection.closed else "",
        NOTIFY_UNREAD_NOTE.format(count=problem_count) if problem_count else "",
    )
    return "\n\n".join(text for text in parts if text)
