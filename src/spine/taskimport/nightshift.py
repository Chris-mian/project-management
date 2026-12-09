"""Open lines of the night-shift TASKS.md, as import items.

The file's format is one task per line, `- [status] [worktree] short title`, at the start
of the line, followed by detail lines indented under it. Lines inside top-level code fences
are examples, not tasks. A fence inside a task's details belongs to those details: it never
hides the task lines after it, and one left open is closed so it cannot swallow the rest of
the task file it is written into.
"""

from __future__ import annotations

import hashlib
import re
import textwrap
from dataclasses import dataclass

from .ledger import ImportItem

NIGHTSHIFT_KEY_PREFIX = "nightshift:"
NIGHTSHIFT_KEY_HASH_CHARS = 12
NIGHTSHIFT_IMPORTED_STATUSES = frozenset({"todo", "blocked"})
NIGHTSHIFT_DEFAULT_FILE = "~/nightshift/TASKS.md"
WORKTREE_FIELD = "worktree"
FENCE_MARKERS = ("```", "~~~")
TASK_LINE = re.compile(
    r"^- \[(?P<status>[A-Za-z][A-Za-z-]*)\] \[(?P<worktree>[^\]]+)\] (?P<title>.+)$"
)


@dataclass(frozen=True, slots=True)
class NightshiftEntry:
    """One task line and the detail lines under it, dedented."""

    status: str
    worktree: str
    title: str
    detail: str
    line_number: int

    @property
    def key(self) -> str:
        """Stable for the same worktree and title, whatever the status or details say."""
        digest = hashlib.sha1(f"{self.worktree}\n{self.title}".encode()).hexdigest()
        return f"{NIGHTSHIFT_KEY_PREFIX}{digest[:NIGHTSHIFT_KEY_HASH_CHARS]}"


def _is_detail_line(*, line: str) -> bool:
    return not line.strip() or line[:1].isspace()


def _fence_marker(*, line: str) -> str | None:
    stripped = line.lstrip()
    for marker in FENCE_MARKERS:
        if stripped.startswith(marker):
            return marker
    return None


def _close_open_fence(*, detail: str) -> str:
    """The detail text, with a closing fence added when its last fence is left open."""
    open_marker: str | None = None
    for line in detail.splitlines():
        marker = _fence_marker(line=line)
        if marker is not None:
            open_marker = marker if open_marker is None else None
    return detail if open_marker is None else f"{detail}\n{open_marker}"


def parse_nightshift(*, text: str) -> tuple[NightshiftEntry, ...]:
    """Every task line in the file, in file order, with its indented detail lines."""
    lines = text.splitlines()
    entries: list[NightshiftEntry] = []
    in_fence = False
    index = 0
    while index < len(lines):
        line = lines[index]
        if _fence_marker(line=line) is not None:
            in_fence = not in_fence
            index += 1
            continue
        match = None if in_fence else TASK_LINE.match(line.rstrip())
        if match is None:
            index += 1
            continue
        detail: list[str] = []
        for follower in lines[index + 1 :]:
            if not _is_detail_line(line=follower):
                break
            detail.append(follower)
        entries.append(
            NightshiftEntry(
                status=match.group("status").lower(),
                worktree=match.group("worktree").strip(),
                title=match.group("title").strip(),
                detail=_close_open_fence(detail=textwrap.dedent("\n".join(detail)).strip("\n")),
                line_number=index + 1,
            )
        )
        # The details were read with the task; their fences never toggle the file-level state.
        index += 1 + len(detail)
    return tuple(entries)


def nightshift_items(*, entries: tuple[NightshiftEntry, ...]) -> tuple[ImportItem, ...]:
    """Items for the todo and blocked lines; done and every other status are skipped."""
    return tuple(
        ImportItem(
            key=entry.key,
            title=entry.title,
            request=entry.detail or entry.title,
            fields={WORKTREE_FIELD: entry.worktree},
        )
        for entry in entries
        if entry.status in NIGHTSHIFT_IMPORTED_STATUSES
    )
