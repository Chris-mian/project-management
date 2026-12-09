"""The reply check: patterns that make a final reply hard to read.

Conservative on purpose: each check passes when unsure, because a false block costs a
rewrite of a reply that was fine.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path
from typing import NamedTuple

from ..constants import TASK_REPLY_MAX_LINES_WITHOUT_HEADER
from .limits import (
    ASKED_WORD_MAX_CHARS,
    ASKED_WORDS_MAX_FILE_BYTES,
    MIN_UNEXPLAINED_LETTER_LABELS,
    PRIORITY_LETTER,
    PRIORITY_MAX_DIGIT,
    TASK_ID_LETTERS,
    WEEK_LETTER,
    WELL_KNOWN_LABELS,
)

FENCE_PATTERN = re.compile(r"^\s{0,3}(```|~~~)")
HEADER_PATTERN = re.compile(r"^\s{0,3}#{1,6}\s+\S")
INLINE_CODE_PATTERN = re.compile(r"`+[^`\n]*`+")
URL_PATTERN = re.compile(r"(?:https?://|www\.)\S+|\]\([^)\s]*\)")
EMPHASIS_PATTERN = re.compile(r"\*+")
# `card.py:L42`, `reply.py:12-40`: a file and line reference, never a label.
FILE_LINE_PATTERN = re.compile(r"[\w./-]+\.\w+:L?\d+(?:[-–]L?\d+)?(?!\w)")
# `A4`, `U5`, `R2`: one capital letter and one or two digits, standing alone as a word. An
# en-dash range such as `Q1–Q8` is one match, so both ends share one explanation.
LETTER_LABEL_PATTERN = re.compile(
    r"(?<![\w/.#@$%-])([A-Z])(\d{1,2})(?:\s*[–—]\s*([A-Z])(\d{1,2}))?(?!\w)(?![-/.]\w)"
)
# `Plan B`, `Option 4`. `I` is left out so "the plan I proposed" is not a label.
NAMED_LABEL_PATTERN = re.compile(
    r"(?<![\w-])(?:[Pp]lan|[Oo]ption)\s+(?:[A-HJ-Z]|\d{1,2})(?!\w)(?![-/.]\w)"
)
# Text right after a term that explains it: `A4: …`, `A4 (…)`, `A4 — …`, `A4 = …`, a table
# cell, or a defining verb.
EXPLAINED_AFTER_PATTERN = re.compile(
    r"\s*(?::|=|\(|[-–—]+\s*\S|\|\s*[^|\s]|\s+(?:means|stands for|refers to|is short for)\b)"
)
# `the cache fix (A4)`: the term in parentheses right after what it names.
EXPLAINED_IN_PARENS_BEFORE = re.compile(r"\(\s*$")
EXPLAINED_IN_PARENS_AFTER = re.compile(r"^\s*\)")
# `open question Q7`, `week W38`: a noun right before the term says what kind of thing it is.
KIND_NOUN_BEFORE_PATTERN = re.compile(
    r"\b(?:questions?|weeks?|steps?|phases?|rows?|items?|milestones?|sections?|figures?|tables?)"
    + r"\s+$",
    re.IGNORECASE,
)
COMMENT_PREFIX = "#"
# `1. Retry the write` or `- 2) Rebuild`: a list item whose number an `option N` can point at.
NUMBERED_ITEM_PATTERN = re.compile(r"^\s*(?:[-*+]\s+)?(\d{1,2})[.)]\s+\S")
OPTION_NUMBER_PATTERN = re.compile(r"^option\s+(\d{1,2})$", re.IGNORECASE)


class LabelUse(NamedTuple):
    """One label found in a line, where it sits, and whether it is a named label."""

    label: str
    start: int
    end: int
    is_named: bool


def prose_lines(*, text: str) -> list[str]:
    """The reply's lines outside fenced code blocks."""
    lines: list[str] = []
    is_in_fence = False
    for line in text.splitlines():
        if FENCE_PATTERN.match(line):
            is_in_fence = not is_in_fence
            continue
        if not is_in_fence:
            lines.append(line)
    return lines


def _scannable(*, line: str) -> str:
    """A prose line with inline code, links, file:line references and emphasis blanked out."""
    for pattern in (INLINE_CODE_PATTERN, URL_PATTERN, FILE_LINE_PATTERN):
        line = pattern.sub(lambda match: " " * len(match.group(0)), line)
    return EMPHASIS_PATTERN.sub("", line)


def is_long_without_header(*, lines: Sequence[str]) -> bool:
    """More than the line limit of prose and not one markdown header."""
    if len(lines) <= TASK_REPLY_MAX_LINES_WITHOUT_HEADER:
        return False
    return not any(HEADER_PATTERN.match(line) for line in lines)


def _is_explained_at(*, line: str, start: int, end: int) -> bool:
    before, after = line[:start], line[end:]
    if EXPLAINED_AFTER_PATTERN.match(after):
        return True
    if EXPLAINED_IN_PARENS_BEFORE.search(before) and EXPLAINED_IN_PARENS_AFTER.match(after):
        return True
    if KIND_NOUN_BEFORE_PATTERN.search(before):
        return True
    is_header = HEADER_PATTERN.match(line) is not None
    return is_header and not before.lstrip().lstrip("#").strip()


def _is_exempt_letter_label(*, letter: str, digits: str) -> bool:
    if f"{letter}{digits}" in WELL_KNOWN_LABELS or letter in TASK_ID_LETTERS | {WEEK_LETTER}:
        return True
    return letter == PRIORITY_LETTER and len(digits) == 1 and int(digits) <= PRIORITY_MAX_DIGIT


def _label_occurrences(*, line: str) -> list[LabelUse]:
    """Every label in the line, in the order they appear."""
    found: list[LabelUse] = []
    for match in LETTER_LABEL_PATTERN.finditer(line):
        ends = [(match.group(1), match.group(2)), (match.group(3), match.group(4))]
        for letter, digits in ends:
            if letter and not _is_exempt_letter_label(letter=letter, digits=digits):
                found.append(
                    LabelUse(
                        label=f"{letter}{digits}",
                        start=match.start(),
                        end=match.end(),
                        is_named=False,
                    )
                )
    for match in NAMED_LABEL_PATTERN.finditer(line):
        label = " ".join(match.group(0).split())
        found.append(
            LabelUse(
                label=label[0].upper() + label[1:],
                start=match.start(),
                end=match.end(),
                is_named=True,
            )
        )
    return sorted(found, key=lambda use: use.start)


def _numbered_items(*, lines: Sequence[str]) -> frozenset[str]:
    """The numbers of the reply's numbered list items; each explains its `option N`."""
    matches = (NUMBERED_ITEM_PATTERN.match(line) for line in lines)
    return frozenset(match.group(1) for match in matches if match is not None)


def unexplained_labels(*, lines: Sequence[str]) -> tuple[str, ...]:
    """Labels the reply never explains, in first-use order, when there are enough to flag.

    A named label (`option 4`) is flagged on its own; letter labels (`R2`) only when at
    least MIN_UNEXPLAINED_LETTER_LABELS distinct ones go unexplained, since one alone is
    most often a product name.
    """
    explained: dict[str, bool] = {}
    named: set[str] = set()
    listed_numbers = _numbered_items(lines=lines)
    for raw_line in lines:
        line = _scannable(line=raw_line)
        for use in _label_occurrences(line=line):
            is_explained = _is_explained_at(line=line, start=use.start, end=use.end)
            explained[use.label] = explained.get(use.label, False) or is_explained
            if use.is_named:
                named.add(use.label)
                option = OPTION_NUMBER_PATTERN.match(use.label)
                if option is not None and option.group(1) in listed_numbers:
                    explained[use.label] = True
    unexplained = [label for label, is_explained in explained.items() if not is_explained]
    letter_count = sum(1 for label in unexplained if label not in named)
    keeps_letters = letter_count >= MIN_UNEXPLAINED_LETTER_LABELS
    return tuple(label for label in unexplained if label in named or keeps_letters)


def _word_pattern(*, word: str) -> re.Pattern[str]:
    body = r"\s+".join(re.escape(part) for part in word.split())
    return re.compile(rf"(?<![\w-]){body}(?![\w-])", re.IGNORECASE)


def asked_words_used(*, lines: Sequence[str], words: Sequence[str]) -> tuple[str, ...]:
    """Asked-about words that appear in the reply with no explanation next to them."""
    scannable = [_scannable(line=line) for line in lines]
    flagged: list[str] = []
    for word in words:
        pattern = _word_pattern(word=word)
        occurrences = [
            (line, match.start(), match.end())
            for line in scannable
            for match in pattern.finditer(line)
        ]
        if occurrences and not any(
            _is_explained_at(line=line, start=start, end=end) for line, start, end in occurrences
        ):
            flagged.append(word)
    return tuple(flagged)


def load_asked_words(*, path: Path) -> tuple[str, ...]:
    """One word or short phrase per line; blank lines, `#` comments and bullets tolerated."""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            text = handle.read(ASKED_WORDS_MAX_FILE_BYTES)
    except OSError:
        return ()
    words: list[str] = []
    for raw_line in text.splitlines():
        word = " ".join(raw_line.strip().lstrip("-*").split())
        is_usable = bool(word) and not word.startswith(COMMENT_PREFIX)
        is_new = word.lower() not in (known.lower() for known in words)
        if is_usable and is_new and len(word) <= ASKED_WORD_MAX_CHARS:
            words.append(word)
    return tuple(words)


def reply_problems(*, text: str, asked_words: Sequence[str]) -> tuple[str, ...]:
    """One line per failed check, empty when the reply passes."""
    lines = prose_lines(text=text)
    problems: list[str] = []
    if is_long_without_header(lines=lines):
        problems.append(
            f"It runs {len(lines)} lines with no `## ` header. Split it under headers "
            + "(Problem, Overview, Needs you, PRs, Also worth knowing; only the ones that apply)."
        )
    labels = unexplained_labels(lines=lines)
    if labels:
        problems.append(
            f"It uses labels the reply never explains: {', '.join(labels)}. Use the plain name, "
            + "or say what each one is in plain words where it first appears."
        )
    words = asked_words_used(lines=lines, words=asked_words)
    if words:
        problems.append(
            f"It uses words Chris has asked about before: {', '.join(words)}. Use plain words, "
            + "or explain each one where it first appears."
        )
    return tuple(problems)
