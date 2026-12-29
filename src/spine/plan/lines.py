"""The lines of a plan document that state something: every line outside a fenced block."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass

# A fence opens with three or more backticks or tildes. Any indentation counts, so a fence
# inside a list item is still one; a backtick fence's info string has no backtick in it.
FENCE_PATTERN = re.compile(r"^(\s*)(`{3,}(?=[^`]*$)|~{3,})")
# How far past its opener a closing fence may be indented and still close it.
CLOSER_MAX_EXTRA_INDENT = 3
TAB_WIDTH = 4


@dataclass(frozen=True, slots=True)
class _Fence:
    """An open fence: its marker and how far its opener was indented."""

    marker: str
    indent: int


def _indent_of(*, text: str) -> int:
    return len(text.expandtabs(TAB_WIDTH))


def _fence_at(*, line: str) -> _Fence | None:
    matched = FENCE_PATTERN.match(line)
    if matched is None:
        return None
    return _Fence(marker=matched.group(2), indent=_indent_of(text=matched.group(1)))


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


def _leaves_container(*, line: str, fence: _Fence) -> bool:
    """Whether a line ends the list item an indented fence sat in, and so the fence with it."""
    return (
        fence.indent > 0
        and bool(line.strip())
        and _indent_of(text=line[: len(line) - len(line.lstrip())]) < fence.indent
    )


def plan_lines(*, body: str) -> Iterator[tuple[int, str]]:
    """Each line outside fenced blocks, with its line number.

    A fenced block reads as one blank line: the headings, tables and boxes of an example state
    nothing about the plan, and the blank ends a table above it.
    """
    fence: _Fence | None = None
    for number, line in enumerate(body.splitlines(), start=1):
        if fence is not None:
            if _closes(line=line, fence=fence):
                fence = None
                continue
            if not _leaves_container(line=line, fence=fence):
                continue
        fence = _fence_at(line=line)
        yield number, "" if fence else line
