"""The lines of a plan document that state something: every line outside a fenced block."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass

# A fence opens with three or more backticks or tildes. Any indentation counts, so a fence
# inside a list item is still one; a backtick fence's info string has no backtick in it.
FENCE_PATTERN = re.compile(r"^(\s*)(`{3,}(?=[^`]*$)|~{3,})")
LIST_ITEM_PATTERN = re.compile(r"^(\s*)(?:[-*+]|\d+[.)])\s")
# A line that starts a block of its own, so it cannot continue the paragraph above it.
BLOCK_START_PATTERN = re.compile(r"^\s*(?:#|>|\||[-*_]{3,}\s*$)")
# How far past its opener a closing fence may be indented and still close it.
CLOSER_MAX_EXTRA_INDENT = 3
TAB_WIDTH = 4
# How far a fence outside any list item may be indented.
TOP_LEVEL_MAX_INDENT = 3


@dataclass(frozen=True, slots=True)
class _Fence:
    """An open fence: its marker, how far its opener was indented, and, when it sits in a list
    item, how far that item's marker was indented."""

    marker: str
    indent: int
    item_indent: int | None = None


def _indent_of(*, line: str) -> int:
    return len(line.expandtabs(TAB_WIDTH)) - len(line.expandtabs(TAB_WIDTH).lstrip())


def _fence_at(*, line: str, items: tuple[int, ...] = ()) -> _Fence | None:
    """The fence a line opens, if any, inside the innermost open list item that holds it."""
    matched = FENCE_PATTERN.match(line)
    if matched is None:
        return None
    indent = _indent_of(line=line)
    holders = [item for item in items if item < indent]
    # Outside a list item, four spaces in make an indented code line, not a fence.
    if not holders and indent > TOP_LEVEL_MAX_INDENT:
        return None
    return _Fence(
        marker=matched.group(2), indent=indent, item_indent=holders[-1] if holders else None
    )


def _closes(*, line: str, fence: _Fence) -> bool:
    """Whether a line ends the open fence: the same character, at least as many, nothing else,
    and not indented so far past the opener that it is the example's own content."""
    # A closer in a list item is judged against its own opener; outside one, the top-level
    # limit holds too, so a deeper line inside the example stays the example's content.
    matched = FENCE_PATTERN.match(line)
    indent = _indent_of(line=line)
    limit = fence.indent + CLOSER_MAX_EXTRA_INDENT
    if fence.item_indent is None:
        limit = min(limit, TOP_LEVEL_MAX_INDENT)
    return (
        matched is not None
        and matched.group(2).startswith(fence.marker)
        and not line.strip().strip(fence.marker[0])
        and indent <= limit
    )


def _leaves_item(*, line: str, fence: _Fence) -> bool:
    """Whether a line ends the list item the fence sat in, and so the fence with it."""
    return (
        fence.item_indent is not None
        and bool(line.strip())
        and _indent_of(line=line) <= fence.item_indent
    )


def _items_after(*, line: str, items: tuple[int, ...], follows_text: bool) -> tuple[int, ...]:
    """The marker indents of the list items still open after a line, outermost first. A line
    at or left of an item's marker ends that item, unless it is plain text straight after
    text, which continues the item's paragraph; a list marker opens one of its own."""
    if not line.strip():
        return items
    is_lazy = follows_text and not LIST_ITEM_PATTERN.match(line)
    if is_lazy and not BLOCK_START_PATTERN.match(line):
        return items
    indent = _indent_of(line=line)
    kept = tuple(item for item in items if item < indent)
    return (*kept, indent) if LIST_ITEM_PATTERN.match(line) else kept


def plan_lines(*, body: str) -> Iterator[tuple[int, str]]:
    """Each line outside fenced blocks, with its line number.

    A fenced block reads as one blank line: the headings, tables and boxes of an example state
    nothing about the plan, and the blank ends a table above it.
    """
    fence: _Fence | None = None
    items: tuple[int, ...] = ()
    follows_text = False
    for number, line in enumerate(body.splitlines(), start=1):
        if fence is not None:
            if _closes(line=line, fence=fence):
                fence = None
                continue
            if not _leaves_item(line=line, fence=fence):
                continue
            fence = None
        fence = _fence_at(line=line, items=items)
        # An opener is a line like any other: it closes the items at or right of its indent.
        items = tuple(item for item in items if fence is None or item < fence.indent)
        if fence is None:
            items = _items_after(line=line, items=items, follows_text=follows_text)
        follows_text = fence is None and bool(line.strip())
        yield number, "" if fence else line
