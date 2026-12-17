"""Card template files: read and rewrite the Permanent checklist and Recently corrected lists.

Everything outside those two lists is written back exactly as read. Inside them, the lines
that are not bullets (the short explanation under each heading) are kept, in order, above the
bullets.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path

from .constants import (
    CARD_BULLET_PREFIX,
    CARD_HEADING_PREFIX,
    CARD_PERMANENT_HEADING,
    CARD_RECENT_HEADING,
)

CARD_ENCODING = "utf-8"
TEMP_FILE_PREFIX = "."
TEMP_FILE_SUFFIX = ".tmp"
TASK_ID_LIST_SEPARATOR = ", "
RECENT_LINE_PATTERN = re.compile(
    r"^- (\d{4}-\d{2}-\d{2}) (.+?)(?: \(([A-Za-z]+\d+(?:, [A-Za-z]+\d+)*)\))?\s*$"
)


def normalized_line(*, text: str) -> str:
    """Comparison key for a correction: case, spacing and a trailing period ignored."""
    return " ".join(text.split()).casefold().rstrip(".")


@dataclass(frozen=True, slots=True)
class RecentEntry:
    """One line under Recently corrected: its date, its text and the tasks behind it."""

    text: str
    day: date | None
    task_ids: tuple[str, ...]
    raw: str | None = None

    def render(self) -> str:
        """The bullet line. An undated line nobody changed is written back as it was."""
        if self.raw is not None:
            return self.raw
        dated = f"{self.day.isoformat()} " if self.day is not None else ""
        ids = f" ({TASK_ID_LIST_SEPARATOR.join(self.task_ids)})" if self.task_ids else ""
        return f"{CARD_BULLET_PREFIX}{dated}{self.text}{ids}"

    def merged_with(self, *, day: date, task_id: str) -> RecentEntry:
        """This entry seen again: the newer date, and the extra task id."""
        ids = self.task_ids if task_id in self.task_ids else (*self.task_ids, task_id)
        newest = max(day, self.day) if self.day is not None else day
        return replace(self, day=newest, task_ids=ids, raw=None)


def _undated_entry(*, line: str) -> RecentEntry:
    return RecentEntry(
        text=line[len(CARD_BULLET_PREFIX) :].strip(), day=None, task_ids=(), raw=line
    )


def parse_recent_line(*, line: str) -> RecentEntry:
    """A Recently corrected bullet; a line without a leading date keeps its exact text."""
    match = RECENT_LINE_PATTERN.match(line)
    if match is None:
        return _undated_entry(line=line)
    try:
        day = date.fromisoformat(match.group(1))
    except ValueError:
        return _undated_entry(line=line)
    ids = tuple(match.group(3).split(TASK_ID_LIST_SEPARATOR)) if match.group(3) else ()
    return RecentEntry(text=match.group(2).strip(), day=day, task_ids=ids)


@dataclass(frozen=True, slots=True)
class CardBlock:
    """A `## heading` and the lines under it; the first block has no heading."""

    heading: str | None
    lines: tuple[str, ...]

    @property
    def bullets(self) -> tuple[str, ...]:
        return tuple(line for line in self.lines if line.startswith(CARD_BULLET_PREFIX))

    @property
    def description(self) -> tuple[str, ...]:
        return tuple(
            line
            for line in self.lines
            if line.strip() and not line.startswith(CARD_BULLET_PREFIX)
        )


@dataclass(frozen=True, slots=True)
class CardTemplate:
    """One `<kind>.md` card template, with its two learned lists pulled out."""

    blocks: tuple[CardBlock, ...]
    checklist: tuple[str, ...]
    recent: tuple[RecentEntry, ...]

    def with_lists(
        self, *, checklist: tuple[str, ...], recent: tuple[RecentEntry, ...]
    ) -> CardTemplate:
        return replace(self, checklist=checklist, recent=recent)


def _split_blocks(*, text: str) -> list[CardBlock]:
    blocks: list[CardBlock] = []
    heading: str | None = None
    lines: list[str] = []
    for line in text.splitlines():
        if line.startswith(CARD_HEADING_PREFIX):
            blocks.append(CardBlock(heading=heading, lines=tuple(lines)))
            heading, lines = line[len(CARD_HEADING_PREFIX) :].strip(), []
        else:
            lines.append(line)
    blocks.append(CardBlock(heading=heading, lines=tuple(lines)))
    return blocks


def _block_index(*, blocks: list[CardBlock], heading: str) -> int | None:
    for index, block in enumerate(blocks):
        if block.heading == heading:
            return index
    return None


def _with_learned_headings(*, blocks: list[CardBlock]) -> list[CardBlock]:
    """Add whichever of the two headings is missing: checklist before recent, both at the end."""
    if _block_index(blocks=blocks, heading=CARD_RECENT_HEADING) is None:
        blocks.append(CardBlock(heading=CARD_RECENT_HEADING, lines=()))
    if _block_index(blocks=blocks, heading=CARD_PERMANENT_HEADING) is None:
        recent_at = _block_index(blocks=blocks, heading=CARD_RECENT_HEADING)
        blocks.insert(recent_at or len(blocks), CardBlock(heading=CARD_PERMANENT_HEADING, lines=()))
    return blocks


def parse_card(*, text: str) -> CardTemplate:
    """Read a card template; missing learned headings are added on the next write."""
    blocks = _with_learned_headings(blocks=_split_blocks(text=text))
    permanent = blocks[_block_index(blocks=blocks, heading=CARD_PERMANENT_HEADING) or 0]
    recent = blocks[_block_index(blocks=blocks, heading=CARD_RECENT_HEADING) or 0]
    return CardTemplate(
        blocks=tuple(blocks),
        checklist=tuple(line[len(CARD_BULLET_PREFIX) :].strip() for line in permanent.bullets),
        recent=tuple(parse_recent_line(line=line) for line in recent.bullets),
    )


def _block_lines(*, block: CardBlock, card: CardTemplate, is_last: bool) -> list[str]:
    if block.heading == CARD_PERMANENT_HEADING:
        bullets = [f"{CARD_BULLET_PREFIX}{line}" for line in card.checklist]
    elif block.heading == CARD_RECENT_HEADING:
        bullets = [entry.render() for entry in card.recent]
    else:
        return list(block.lines)
    return [*block.description, *bullets, *([] if is_last else [""])]


def render_card(*, card: CardTemplate) -> str:
    """The template text with the current lists; a blank line always precedes a heading."""
    output: list[str] = []
    for index, block in enumerate(card.blocks):
        if block.heading is not None:
            if output and output[-1].strip():
                output.append("")
            output.append(f"{CARD_HEADING_PREFIX}{block.heading}")
        is_last = index == len(card.blocks) - 1
        output.extend(_block_lines(block=block, card=card, is_last=is_last))
    while output and not output[-1].strip():
        output.pop()
    return "\n".join(output) + "\n"


def default_card_text(*, kind: str) -> str:
    """A new template for a kind that has no file yet, with the same headings as the others."""
    return (
        f"# Card template: {kind}\n"
        + "\n"
        + "Lines every card has: Problem · Goal · How · Success criteria · Open questions.\n"
        + "The lists below are checks to run before writing the card. Put one on the card only"
        + " when it changes the plan; never list files, reads or steps on the card.\n"
        + "\n"
        + f"{CARD_HEADING_PREFIX}{CARD_PERMANENT_HEADING}\n"
        + "Lines Chris has corrected before for this kind. Seven at most.\n"
        + "\n"
        + f"{CARD_HEADING_PREFIX}{CARD_RECENT_HEADING}\n"
        + "One line per correction, with its date. A line that does not repeat within 30 days"
        + " is removed.\n"
        + "A line that repeats moves to the permanent checklist.\n"
    )


def write_card_atomically(*, path: Path, card: CardTemplate) -> None:
    """Replace the file in one step, so the prompt hook never reads half a template."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{TEMP_FILE_PREFIX}{path.name}{TEMP_FILE_SUFFIX}")
    temporary.write_text(render_card(card=card), encoding=CARD_ENCODING)
    os.replace(temporary, path)
