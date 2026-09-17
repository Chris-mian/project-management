"""Open todos arranged into the day-groups the dashboard renders."""

from __future__ import annotations

from dataclasses import dataclass

from ..constants import TODO_CALENDAR_DAYS, TODO_UPCOMING_HORIZON_DAYS
from .dates import day_label, shift_days, today_iso
from .model import Todo, TodoBucket
from .store import TodoStore

OVERDUE_LABEL = "Overdue"
LATER_LABEL = "Later"
SOMEDAY_LABEL = "No date"
DONE_TODAY_LABEL = "Done today"


@dataclass(frozen=True, slots=True)
class DayGroup:
    """One heading in the day view and the todos filed under it.

    `show_when_empty` marks the groups worth a heading even with nothing in them,
    so the next few days read as a calendar while distant empty days stay hidden.
    """

    key: str
    label: str
    day: str | None
    todos: tuple[Todo, ...]
    show_when_empty: bool = False

    def as_dict(self) -> dict[str, object]:
        return {
            "key": self.key,
            "label": self.label,
            "day": self.day,
            "show_when_empty": self.show_when_empty,
            "todos": [todo.as_dict() for todo in self.todos],
        }


@dataclass(frozen=True, slots=True)
class DayView:
    """Every group the dashboard shows, plus the counts a badge needs."""

    today: str
    groups: tuple[DayGroup, ...]
    overdue_count: int
    due_today_count: int

    @property
    def attention_count(self) -> int:
        """What the menu-bar badge shows: anything late or due now."""
        return self.overdue_count + self.due_today_count

    def as_dict(self) -> dict[str, object]:
        return {
            "today": self.today,
            "groups": [group.as_dict() for group in self.groups],
            "overdue_count": self.overdue_count,
            "due_today_count": self.due_today_count,
            "attention_count": self.attention_count,
        }


def _matching(*, todos: tuple[Todo, ...], today: str, bucket: TodoBucket) -> tuple[Todo, ...]:
    return tuple(todo for todo in todos if todo.bucket(today=today) == bucket)


def _upcoming_day_groups(*, todos: tuple[Todo, ...], today: str) -> tuple[DayGroup, ...]:
    """One group per day from today to the horizon, empty days included."""
    groups: list[DayGroup] = []
    for offset in range(TODO_UPCOMING_HORIZON_DAYS + 1):
        day = shift_days(start=today, days=offset)
        groups.append(
            DayGroup(
                key=day,
                label=day_label(due=day, today=today),
                day=day,
                todos=tuple(todo for todo in todos if todo.due == day),
                show_when_empty=offset <= TODO_CALENDAR_DAYS,
            )
        )
    return tuple(groups)


def build_day_view(*, store: TodoStore | None = None, today: str | None = None) -> DayView:
    """Overdue first, then a group per day to the horizon, then undated and done."""
    reading = store if store is not None else TodoStore()
    day = today if today is not None else today_iso()
    open_todos = reading.open_todos()
    overdue = _matching(todos=open_todos, today=day, bucket=TodoBucket.OVERDUE)
    later = _matching(todos=open_todos, today=day, bucket=TodoBucket.LATER)
    someday = _matching(todos=open_todos, today=day, bucket=TodoBucket.SOMEDAY)
    done_today = reading.completed_on(day=day)
    groups = (
        DayGroup(
            key=TodoBucket.OVERDUE,
            label=OVERDUE_LABEL,
            day=None,
            todos=overdue,
            show_when_empty=True,
        ),
        *_upcoming_day_groups(todos=open_todos, today=day),
        DayGroup(key=TodoBucket.LATER, label=LATER_LABEL, day=None, todos=later),
        DayGroup(key=TodoBucket.SOMEDAY, label=SOMEDAY_LABEL, day=None, todos=someday),
        DayGroup(key=TodoBucket.DONE, label=DONE_TODAY_LABEL, day=None, todos=done_today),
    )
    return DayView(
        today=day,
        groups=groups,
        overdue_count=len(overdue),
        due_today_count=len(_matching(todos=open_todos, today=day, bucket=TodoBucket.TODAY)),
    )


def open_counts_by_project(*, store: TodoStore | None = None) -> dict[str, int]:
    """How many open todos each project card should show as its own count."""
    reading = store if store is not None else TodoStore()
    counts: dict[str, int] = {}
    for todo in reading.open_todos():
        if todo.project_slug:
            counts[todo.project_slug] = counts.get(todo.project_slug, 0) + 1
    return counts
