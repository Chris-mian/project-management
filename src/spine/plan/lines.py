"""The lines of a plan document that state something: every line outside a fenced block."""

from __future__ import annotations

import re
from collections.abc import Iterator

# A fence opens with three or more backticks or tildes. Any indentation counts, so a fence
# inside a list item is still one; a backtick fence's info string has no backtick in it.
FENCE_PATTERN = re.compile(r"^\s*(`{3,}(?=[^`]*$)|~{3,})")


def _fence_marker(*, line: str) -> str:
    matched = FENCE_PATTERN.match(line)
    return matched.group(1) if matched is not None else ""


def _closes(*, line: str, fence: str) -> bool:
    """Whether a line ends the open fence: the same character, at least as many, nothing else."""
    marker = _fence_marker(line=line)
    return marker.startswith(fence) and not line.strip().strip(fence[0])


def plan_lines(*, body: str) -> Iterator[tuple[int, str]]:
    """Each line outside fenced blocks, with its line number.

    A fenced block reads as one blank line: the headings, tables and boxes of an example state
    nothing about the plan, and the blank ends a table above it.
    """
    fence = ""
    for number, line in enumerate(body.splitlines(), start=1):
        if fence:
            if _closes(line=line, fence=fence):
                fence = ""
            continue
        fence = _fence_marker(line=line)
        yield number, "" if fence else line
