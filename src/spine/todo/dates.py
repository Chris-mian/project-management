"""Turning what a human types into an ISO due date, and back into a label."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from ..constants import (
    DAYS_PER_WEEK,
    TODO_DATE_FORMAT,
    TODO_DAY_LABEL_FORMAT,
    TODO_RELATIVE_DAY_WORDS,
    TODO_SHORT_DATE_SEPARATOR,
    TODO_UNDATED_WORDS,
    TODO_WEEKDAY_PREFIX_LENGTH,
    TODO_WEEKDAY_WORDS,
)


class UnparseableDueDateError(ValueError):
    """The due date a human typed is not a date this module recognises."""

    def __init__(self, *, text: str) -> None:
        self.text = text
        super().__init__(f"cannot read {text!r} as a due date")


def today_iso() -> str:
    """Today in the local timezone, which is the day a human means by "today"."""
    return date.today().isoformat()


def now_iso() -> str:
    return datetime.now(tz=UTC).isoformat()


def local_day_of(*, timestamp: str) -> str:
    """The local calendar day a stored UTC timestamp fell on."""
    return datetime.fromisoformat(timestamp).astimezone().date().isoformat()


def days_between(*, start: str, end: str) -> int:
    return (date.fromisoformat(end) - date.fromisoformat(start)).days


def shift_days(*, start: str, days: int) -> str:
    return (date.fromisoformat(start) + timedelta(days=days)).isoformat()


def day_label(*, due: str, today: str) -> str:
    """A day-group heading: Today, Tomorrow, or a spelled-out date like Fri 19 Sep."""
    offset = days_between(start=today, end=due)
    for word, word_offset in TODO_RELATIVE_DAY_WORDS.items():
        if offset == word_offset:
            return word.capitalize()
    return date.fromisoformat(due).strftime(TODO_DAY_LABEL_FORMAT)


def _from_relative_word(*, text: str, today: str) -> str | None:
    offset = TODO_RELATIVE_DAY_WORDS.get(text)
    return None if offset is None else shift_days(start=today, days=offset)


def _from_weekday_word(*, text: str, today: str) -> str | None:
    """The next occurrence of a named weekday, never today itself."""
    prefix = text[:TODO_WEEKDAY_PREFIX_LENGTH]
    target = TODO_WEEKDAY_WORDS.get(prefix)
    if target is None or not text.startswith(prefix):
        return None
    ahead = (target - date.fromisoformat(today).weekday()) % DAYS_PER_WEEK
    return shift_days(start=today, days=ahead or DAYS_PER_WEEK)


def _from_short_date(*, text: str, today: str) -> str | None:
    """`9/25` — this year, or next year when that month and day have passed."""
    month_text, separator, day_text = text.partition(TODO_SHORT_DATE_SEPARATOR)
    if not separator or not month_text.isdigit() or not day_text.isdigit():
        return None
    reference = date.fromisoformat(today)
    try:
        candidate = date(reference.year, int(month_text), int(day_text))
    except ValueError:
        return None
    if candidate < reference:
        candidate = candidate.replace(year=reference.year + 1)
    return candidate.isoformat()


def _from_iso(*, text: str, today: str) -> str | None:
    del today
    try:
        return datetime.strptime(text, TODO_DATE_FORMAT).date().isoformat()
    except ValueError:
        return None


DUE_DATE_READERS = (_from_iso, _from_relative_word, _from_weekday_word, _from_short_date)


def parse_due(*, text: str, today: str | None = None) -> str | None:
    """An ISO due date from ISO, `M/D`, "today", "tomorrow", or a weekday name.

    None means deliberately undated. An unreadable string raises rather than
    landing in the undated bucket, where a real deadline would never resurface.
    """
    cleaned = text.strip().lower()
    if not cleaned or cleaned in TODO_UNDATED_WORDS:
        return None
    reference = today if today is not None else today_iso()
    for read_due_date in DUE_DATE_READERS:
        found = read_due_date(text=cleaned, today=reference)
        if found is not None:
            return found
    raise UnparseableDueDateError(text=text)
