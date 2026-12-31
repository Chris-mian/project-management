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
from .notes import STATE_NEEDS_ANSWER, Note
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

EntryText = Callable[[BoardRow], str]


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
    if note is not None and note.state == STATE_NEEDS_ANSWER:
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


def _closed_part(
    *, rows: Sequence[BoardRow], places: Mapping[str, Place], entry: EntryText
) -> str:
    """The closed tasks, one line each with the project in front."""
    if not rows:
        return ""
    lines = [f"{CLOSED_TITLE} ({len(rows)})", ""]
    lines += [
        entry(row).replace(BULLET, f"{BULLET}{places[row.task_id].project}: ", 1)
        for row in rows[:NOTIFY_CLOSED_MAX]
    ]
    if len(rows) > NOTIFY_CLOSED_MAX:
        lines.append(MORE_NOTE.format(count=len(rows) - NOTIFY_CLOSED_MAX))
    return "\n".join([*lines, "", REOPEN_HINT])


def daily_message(
    *,
    selection: Selection,
    tasks: Mapping[str, Task],
    notes: Mapping[str, Note],
    atlas: Atlas,
    problem_count: int = 0,
) -> str:
    """The three parts, each left out when empty; "" when there is nothing to say."""
    rows = (*selection.needs, *selection.moving, *selection.closed)
    places = {
        row.task_id: atlas.place(task=tasks[row.task_id], note=notes.get(row.task_id))
        for row in rows
    }

    def plain(row: BoardRow) -> str:
        where = _where(task=tasks[row.task_id], note=notes.get(row.task_id))
        return f"{BULLET}{where} ({row.task_id})"

    def asking(row: BoardRow) -> str:
        question, suggestion = question_for(
            row=row, task=tasks[row.task_id], note=notes.get(row.task_id)
        )
        advice = f" Suggested: {suggestion}" if suggestion else ""
        return f"{plain(row)}\n   → {question}{advice}"

    parts = (
        _part(
            title=NEEDS_TITLE,
            rows=selection.needs,
            limit=NOTIFY_NEEDS_MAX,
            places=places,
            entry=asking,
        ),
        _part(
            title=MOVING_TITLE,
            rows=selection.moving,
            limit=NOTIFY_MOVING_MAX,
            places=places,
            entry=plain,
        ),
        _closed_part(rows=selection.closed, places=places, entry=plain),
        UNREAD_NOTE.format(count=problem_count) if problem_count else "",
    )
    return "\n\n".join(part for part in parts if part)
