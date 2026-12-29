"""The lines of a plan document that state something: every line outside a fenced block."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass

# A fence opens with three or more backticks or tildes. Any indentation counts, so a fence
# inside a list item is still one; a backtick fence's info string has no backtick in it.
FENCE_PATTERN = re.compile(r"^(\s*)(`{3,}(?=[^`]*$)|~{3,})")
LIST_ITEM_PATTERN = re.compile(r"^(\s*)(?:[-*+]|\d+[.)])\s")
# How far past its opener a closing fence may be indented and still close it.
CLOSER_MAX_EXTRA_INDENT = 3
TAB_WIDTH = 4


@dataclass(frozen=True, slots=True)
class _Fence:
    """An open fence: its marker, how far its opener was indented, and, when it sits in a list
    item, how far that item's marker was indented."""

    marker: str
    indent: int
    item_indent: int | None = None


def _indent_of(*, line: str) -> int:
    return len(line.expandtabs(TAB_WIDTH)) - len(line.expandtabs(TAB_WIDTH).lstrip())


def _fence_at(*, line: str, item_indent: int | None = None) -> _Fence | None:
    matched = FENCE_PATTERN.match(line)
    if matched is None:
        return None
    indent = _indent_of(line=line)
    is_in_item = item_indent is not None and indent > item_indent
    return _Fence(
        marker=matched.group(2), indent=indent, item_indent=item_indent if is_in_item else None
    )


def _closes(*, line: str, fence: _Fence) -> bool:
    """Whether a line ends the open fence: the same character, at least as many, nothing else,
    and not indented so far past the opener that it is the example's own content."""
    found = _fence_at(line=line)
    return (
        found is not None
        and found.marker.startswith(fence.marker)
        and not line.strip().strip(fence.marker[0])
        and found.indent <= fence.indent + CLOSER_MAX_EXTRA_INDENT
    )


def _leaves_item(*, line: str, fence: _Fence) -> bool:
    """Whether a line ends the list item the fence sat in, and so the fence with it."""
    return (
        fence.item_indent is not None
        and bool(line.strip())
        and _indent_of(line=line) <= fence.item_indent
    )


def _item_indent_after(*, line: str, item_indent: int | None) -> int | None:
    """The indent of the list item a line leaves open: its own marker's, the one before when it
    continues that item, or None once a line at or left of that marker ends the list."""
    matched = LIST_ITEM_PATTERN.match(line)
    if matched is not None:
        return _indent_of(line=line)
    if not line.strip() or (item_indent is not None and _indent_of(line=line) > item_indent):
        return item_indent
    return None


def plan_lines(*, body: str) -> Iterator[tuple[int, str]]:
    """Each line outside fenced blocks, with its line number.

    A fenced block reads as one blank line: the headings, tables and boxes of an example state
    nothing about the plan, and the blank ends a table above it.
    """
    fence: _Fence | None = None
    item_indent: int | None = None
    for number, line in enumerate(body.splitlines(), start=1):
        if fence is not None:
            if _closes(line=line, fence=fence):
                fence = None
                continue
            if not _leaves_item(line=line, fence=fence):
                continue
            fence = None
        fence = _fence_at(line=line, item_indent=item_indent)
        if fence is None:
            item_indent = _item_indent_after(line=line, item_indent=item_indent)
        yield number, "" if fence else line
