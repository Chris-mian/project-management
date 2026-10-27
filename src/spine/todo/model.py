"""What a dated todo is, and which day-bucket it falls in."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from ..constants import TODO_DEFAULT_PRIORITY, TODO_PRIORITIES, TODO_UPCOMING_HORIZON_DAYS
from .dates import days_between


class UnknownPriorityError(ValueError):
    """A priority outside TODO_PRIORITIES."""


def parse_priority(*, text: str | None) -> str:
    """Read P0..P3 (or 0..3), case-insensitive; empty means the default."""
    cleaned = (text or "").strip().upper()
    if not cleaned:
        return TODO_DEFAULT_PRIORITY
    if cleaned.isdigit():
        cleaned = f"P{cleaned}"
    if cleaned not in TODO_PRIORITIES:
        raise UnknownPriorityError(
            f"priority must be one of {', '.join(TODO_PRIORITIES)}, not {text!r}"
        )
    return cleaned


class TodoBucket(StrEnum):
    """Where a todo sits relative to today. The day view renders in this order."""

    OVERDUE = "overdue"
    TODAY = "today"
    UPCOMING = "upcoming"
    LATER = "later"
    SOMEDAY = "someday"
    DONE = "done"
    DROPPED = "dropped"


@dataclass(frozen=True, slots=True)
class Todo:
    """One thing to do, optionally due on a day and optionally tied to a project."""

    todo_id: str
    title: str
    due: str | None
    project_slug: str | None
    created_at: str
    completed_at: str | None = None
    dropped_at: str | None = None
    priority: str = TODO_DEFAULT_PRIORITY

    @property
    def is_done(self) -> bool:
        return self.completed_at is not None

    @property
    def is_dropped(self) -> bool:
        return self.dropped_at is not None

    @property
    def is_open(self) -> bool:
        return not self.is_done and not self.is_dropped

    def days_until_due(self, *, today: str) -> int | None:
        """Negative when overdue, 0 on the due day, None when undated."""
        if self.due is None:
            return None
        return days_between(start=today, end=self.due)

    def bucket(self, *, today: str) -> TodoBucket:
        """Which day-group this todo renders under."""
        if self.is_dropped:
            return TodoBucket.DROPPED
        if self.is_done:
            return TodoBucket.DONE
        offset = self.days_until_due(today=today)
        if offset is None:
            return TodoBucket.SOMEDAY
        if offset < 0:
            return TodoBucket.OVERDUE
        if offset == 0:
            return TodoBucket.TODAY
        if offset <= TODO_UPCOMING_HORIZON_DAYS:
            return TodoBucket.UPCOMING
        return TodoBucket.LATER

    def as_dict(self) -> dict[str, object]:
        return {
            "todo_id": self.todo_id,
            "title": self.title,
            "due": self.due,
            "project_slug": self.project_slug,
            "created_at": self.created_at,
            "completed_at": self.completed_at,
            "dropped_at": self.dropped_at,
            "priority": self.priority,
        }
