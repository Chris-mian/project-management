"""Merge two edits of one task file against their common ancestor.

The laptop and the devbox both write task files in the same docs repository. When both change
one task between syncs, a plain line merge conflicts on `updated_at` and on the lists every
writer appends to, and the sync gives up. Git calls `spine task merge-file` as the merge driver
for task files instead (see `merge_task_texts`).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime

from ..constants import TASK_SECTION_FEEDBACK, TASK_SECTION_LOG, TASK_SECTION_NEEDS_YOU
from .messages import MESSAGES_SECTION
from .model import QUESTION_PATTERN, UNANSWERED_MARK, Task, TaskParseError, parse_task, render_task

# Lists every writer appends to: both sides' lines are kept, in time order.
STAMPED_SECTIONS = frozenset({TASK_SECTION_LOG, MESSAGES_SECTION})
# Lists kept from both sides in the order written, with no time on each line.
APPENDED_SECTIONS = frozenset({TASK_SECTION_FEEDBACK})
ANSWERED_PREFIX = "- [x] "
UNANSWERED_PREFIX = "- [ ] "
ANSWER_SEPARATOR = " — answer: "
UPDATED_AT_KEY = "updated_at"


def merge_task_texts(*, base: str, ours: str, theirs: str) -> str | None:
    """The merged file text, or None when either side does not parse as a task.

    Per front matter key and per section, a value only one side changed is taken from that
    side. When both changed it: Log and Messages keep every line from both, in time order;
    Feedback keeps both sides' lines; Needs you keeps each question once, answered if either
    side answered it, and drops a question either side removed; anything else comes from the
    side whose `updated_at` is later.
    """
    try:
        mine = parse_task(text=ours, source="ours")
        other = parse_task(text=theirs, source="theirs")
    except TaskParseError:
        return None
    try:
        ancestor: Task | None = parse_task(text=base, source="base") if base.strip() else None
    except TaskParseError:
        ancestor = None
    newer, older = (other, mine) if _is_later(first=other, second=mine) else (mine, other)
    merged = newer.with_fields(fields=_merged_fields(ancestor=ancestor, newer=newer, older=older))
    merged = _without_removed_keys(ancestor=ancestor, merged=merged, newer=newer, older=older)
    merged = _with_one_receipt(merged=merged, newer=newer, older=older, ancestor=ancestor)
    for name in _section_order(newer=newer, older=older):
        text = _merged_section(
            name=name,
            base=ancestor.section(name=name) if ancestor is not None else "",
            mine=mine.section(name=name),
            other=other.section(name=name),
            newer=newer.section(name=name),
        )
        if text != merged.section(name=name) or name not in merged.section_names:
            merged = merged.with_section(name=name, text=text)
    return render_task(task=merged)


def _stamp(*, text: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(text.strip())
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _is_later(*, first: Task, second: Task) -> bool:
    first_at, second_at = _stamp(text=first.updated_at), _stamp(text=second.updated_at)
    if first_at is None or second_at is None:
        return False
    return first_at > second_at


def _merged_fields(*, ancestor: Task | None, newer: Task, older: Task) -> dict[str, str]:
    """Keys only the older side changed; every other key already stands in `newer`."""
    base = ancestor.fields if ancestor is not None else {}
    newer_fields = newer.fields
    changed: dict[str, str] = {}
    for key, value in older.fields.items():
        if key == UPDATED_AT_KEY:
            continue
        if value != base.get(key) and newer_fields.get(key) == base.get(key):
            changed[key] = value
    return changed


def _with_one_receipt(
    *, merged: Task, newer: Task, older: Task, ancestor: Task | None
) -> Task:
    """The runner's start receipt whole from one side, never mixed: the side whose receipt
    names the merged go, else a side that has any receipt, else the newer side. When both name
    it, the side that changed the receipt since the common ancestor."""
    from ..taskrun.constants import FIELD_SEEN_GO, RECEIPT_FIELDS

    def receipt(task: Task | None) -> tuple[str, ...]:
        return tuple(task.field(key=key) if task else "" for key in RECEIPT_FIELDS)

    sides = (newer, older)
    naming = [side for side in sides if side.field(key=FIELD_SEEN_GO) == merged.go_by]
    changed = [side for side in naming if receipt(side) != receipt(ancestor)]
    # With no receipt for the merged go, an older one is kept whole: the go it names shows the
    # merged go as not seen, where an empty receipt would show nothing at all.
    held = [side for side in sides if side.field(key=FIELD_SEEN_GO)]
    source = (changed or naming or held or [newer])[0]
    fields = dict(zip(RECEIPT_FIELDS, receipt(source), strict=True))
    if all(merged.field(key=key) == value for key, value in fields.items()):
        return merged
    return merged.with_fields(fields=fields)


def _without_removed_keys(*, ancestor: Task | None, merged: Task, newer: Task, older: Task) -> Task:
    """`merged` less the lines only the older side deleted. The line goes, not just its value:
    a key such as `size` may not be blank."""
    base = ancestor.fields if ancestor is not None else {}
    removed = {
        key
        for key, value in base.items()
        if key not in older.fields and newer.fields.get(key) == value
    }
    kept = tuple(line for line in merged.front_matter if line.key not in removed)
    return replace(merged, front_matter=kept)


def _section_order(*, newer: Task, older: Task) -> list[str]:
    names = list(newer.section_names)
    names.extend(name for name in older.section_names if name not in names)
    return names


def _merged_section(*, name: str, base: str, mine: str, other: str, newer: str) -> str:
    if mine == other or other == base:
        return mine
    if mine == base:
        return other
    if name in STAMPED_SECTIONS:
        return "\n".join(_by_time(lines=_line_union(base=base, sides=(mine, other))))
    if name in APPENDED_SECTIONS:
        return "\n".join(_line_union(base=base, sides=(mine, other)))
    if name == TASK_SECTION_NEEDS_YOU:
        return _merged_questions(base=base, newer=newer, sides=(mine, other))
    return newer


def _lines(*, text: str) -> list[str]:
    return [line for line in text.splitlines() if line.strip()]


def _line_union(*, base: str, sides: Sequence[str]) -> list[str]:
    """Base lines no side removed, then each side's new lines, each line once."""
    side_lines = [_lines(text=side) for side in sides]
    kept = [line for line in _lines(text=base) if all(line in lines for lines in side_lines)]
    seen = set(kept)
    base_lines = set(_lines(text=base))
    for lines in side_lines:
        for line in lines:
            if line not in seen and line not in base_lines:
                kept.append(line)
                seen.add(line)
    return kept


def _by_time(*, lines: list[str]) -> list[str]:
    """Lines shaped `- <stamp> …` in time order; a line with no stamp stays after the one
    before it."""
    keyed: list[tuple[datetime | None, int, str]] = []
    last: datetime | None = None
    for index, line in enumerate(lines):
        stamp = _stamp(text=line.removeprefix("- ").split(" ", 1)[0])
        last = stamp or last
        keyed.append((last, index, line))
    floor = min((stamp for stamp, _, _ in keyed if stamp is not None), default=None)
    return [line for _, _, line in sorted(keyed, key=lambda item: (item[0] or floor, item[1]))]


def _question_key(*, line: str) -> tuple[bool, str] | None:
    match = QUESTION_PATTERN.match(line.strip())
    if match is None:
        return None
    answered = match.group(1) != UNANSWERED_MARK
    text = match.group(2)
    return answered, text.split(ANSWER_SEPARATOR, 1)[0] if answered else text


def _merged_questions(*, base: str, newer: str, sides: Sequence[str]) -> str:
    """Each question once, answered if either side answered it; one a side removed is gone."""
    removed: set[str] = set()
    side_texts = [
        {key[1] for line in _lines(text=side) if (key := _question_key(line=line))}
        for side in sides
    ]
    for line in _lines(text=base):
        key = _question_key(line=line)
        if key is not None and not all(key[1] in texts for texts in side_texts):
            removed.add(key[1])
    order: list[str] = []
    chosen: dict[str, str] = {}
    for side in sides:
        for line in _lines(text=side):
            key = _question_key(line=line)
            if key is None or key[1] in removed:
                continue
            answered, text = key
            if text not in chosen:
                order.append(text)
                chosen[text] = line.strip()
            elif answered and not chosen[text].startswith(ANSWERED_PREFIX):
                chosen[text] = line.strip()
    notes = [line for line in _lines(text=newer) if _question_key(line=line) is None]
    return "\n".join([*notes, *(chosen[text] for text in order)])
