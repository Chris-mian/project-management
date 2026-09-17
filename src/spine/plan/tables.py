"""Work items read out of a markdown status table."""

from __future__ import annotations

from ..constants import (
    PLAN_EVIDENCE_COLUMN_NAMES,
    PLAN_REFERENCE_COLUMN_NAMES,
    PLAN_STATUS_COLUMN_NAMES,
)
from .status import normalise

ROW_PREFIX = "|"
SEPARATOR_CHARS = set("|-: ")
COLUMN_SEPARATOR = "|"


def is_table_row(*, line: str) -> bool:
    return line.strip().startswith(ROW_PREFIX)


def is_separator_row(*, line: str) -> bool:
    stripped = line.strip()
    return bool(stripped) and set(stripped) <= SEPARATOR_CHARS and "-" in stripped


def cells_in(*, line: str) -> tuple[str, ...]:
    """Cell texts of one row, without the leading and trailing pipes."""
    trimmed = line.strip().strip(COLUMN_SEPARATOR)
    return tuple(cell.strip() for cell in trimmed.split(COLUMN_SEPARATOR))


def _index_of(*, headers: tuple[str, ...], names: frozenset[str]) -> int | None:
    for position, header in enumerate(headers):
        if normalise(text=header) in names:
            return position
    return None


def status_column(*, headers: tuple[str, ...]) -> int | None:
    """Which column states the status, when the table has one."""
    return _index_of(headers=headers, names=PLAN_STATUS_COLUMN_NAMES)


def evidence_column(*, headers: tuple[str, ...]) -> int | None:
    return _index_of(headers=headers, names=PLAN_EVIDENCE_COLUMN_NAMES)


def _describes_work(*, header: str) -> bool:
    cleaned = normalise(text=header)
    return len(cleaned) > 1 and cleaned not in PLAN_REFERENCE_COLUMN_NAMES


def title_column(*, headers: tuple[str, ...], status_at: int) -> int:
    """The first column that names the work, not an index, reference, or status.

    A `PR` or `id` column holds a pointer, so in a `PR | what | state` ledger the
    title belongs to `what`; falling back to a reference column only when the
    table offers nothing more descriptive.
    """
    positions = [position for position in range(len(headers)) if position != status_at]
    described = [position for position in positions if _describes_work(header=headers[position])]
    if described:
        return described[0]
    named = [position for position in positions if len(normalise(text=headers[position])) > 1]
    return named[0] if named else 0
