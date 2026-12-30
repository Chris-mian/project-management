"""Decision briefs: a question under a task's Needs you, with what Chris needs to answer it once.

A brief stays one `- [ ]` line, so the cross-machine merge still keys it by its text. Its parts
follow the question as ` ¦ key: value` segments, written once when the question is asked:

    - [ ] Which store? ¦ id: b1a2b3c4 ¦ rec: SQLite ¦ options: SQLite | files ¦ required

A line with no `id` segment (asked before briefs, or by an older machine) is still a brief: its
whole text is the question and its id comes from its revision.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass

from ..constants import (
    BRIEF_ID_HEX,
    BRIEF_ID_PREFIX,
    BRIEF_LEGACY_ID_PREFIX,
    BRIEF_LINE_CHARS,
    BRIEF_MAX_LINES,
    BRIEF_MAX_OPTIONS,
    BRIEF_OPTION_SEPARATOR,
    BRIEF_REQUIRED_MARK,
    BRIEF_REVISION_HEX,
    BRIEF_SEPARATOR,
)
from .merge import ANSWER_SEPARATOR
from .model import InvalidTaskValueError, Task

KEY_ID = "id"
KEY_REC = "rec"
KEY_OPTIONS = "options"
KEY_IF_WRONG = "if wrong"
KEY_BLOCKS = "blocks"
KEY_DETAILS = "details"
KEY_SEPARATOR = ": "
# The separator's own mark, and the answer separator, cannot appear inside a part.
SEPARATOR_MARK = BRIEF_SEPARATOR.strip()
SAFE_SEPARATOR_MARK = "|"
SAFE_ANSWER_SEPARATOR = " - answer: "
SAFE_OPTION_SEPARATOR = " / "
REQUIRED_PREFIX = "Required before go and done: "
ANSWER_MESSAGE_TEMPLATE = 'Answer to "{question}": {answer}'
ANSWER_MESSAGE_PATTERN = re.compile(r'^Answer to "(?P<question>[^"]*)": (?P<answer>.*)$')
QUOTE_MARK = '"'
SAFE_QUOTE_MARK = "'"
ELLIPSIS = "…"


@dataclass(frozen=True)
class BriefParts:
    """What the asker says beyond the question; every part may be empty."""

    recommendation: str = ""
    options: tuple[str, ...] = ()
    if_wrong: str = ""
    blocks: str = ""
    details: str = ""
    required: bool = False


@dataclass(frozen=True)
class Brief:
    """One question under Needs you, read back from its line."""

    brief_id: str
    revision: str
    number: int
    question: str
    parts: BriefParts
    answered: bool
    answer: str

    @property
    def required(self) -> bool:
        return self.parts.required

    def lines(self) -> tuple[str, ...]:
        """At most BRIEF_MAX_LINES short lines: the question first, then what is known."""
        parts = self.parts
        first = (REQUIRED_PREFIX if parts.required else "") + self.question
        candidates = (
            first,
            f"Recommended: {parts.recommendation}" if parts.recommendation else "",
            f"Options: {' · '.join(parts.options)}" if parts.options else "",
            f"If wrong: {parts.if_wrong}" if parts.if_wrong else "",
            f"Blocks: {parts.blocks}" if parts.blocks else "",
            f"Details: {parts.details}" if parts.details else "",
        )
        kept = [_clip(text=line) for line in candidates if line]
        return tuple(kept[:BRIEF_MAX_LINES])

    def as_dict(self) -> dict[str, object]:
        return {
            "id": self.brief_id,
            "rev": self.revision,
            "number": self.number,
            "question": self.question,
            "lines": list(self.lines()),
            "recommendation": self.parts.recommendation,
            "options": list(self.parts.options),
            "required": self.parts.required,
        }


def _clip(*, text: str) -> str:
    if len(text) <= BRIEF_LINE_CHARS:
        return text
    return text[: BRIEF_LINE_CHARS - len(ELLIPSIS)].rstrip() + ELLIPSIS


def clean_part(*, text: str) -> str:
    """One line, with nothing that would split the brief or its answer."""
    flat = " ".join(str(text).split())
    flat = flat.replace(ANSWER_SEPARATOR.strip(), SAFE_ANSWER_SEPARATOR.strip())
    return flat.replace(SEPARATOR_MARK, SAFE_SEPARATOR_MARK)


def _clean_option(*, text: str) -> str:
    """Only the spaced separator is replaced, so `a|b` in an option stays as written."""
    return clean_part(text=text).replace(BRIEF_OPTION_SEPARATOR, SAFE_OPTION_SEPARATOR)


def clean_parts(*, parts: BriefParts) -> BriefParts:
    """The parts as they will be written: one line each, at most BRIEF_MAX_OPTIONS options."""
    options = tuple(option for option in (_clean_option(text=o) for o in parts.options) if option)
    return BriefParts(
        recommendation=clean_part(text=parts.recommendation),
        options=options[:BRIEF_MAX_OPTIONS],
        if_wrong=clean_part(text=parts.if_wrong),
        blocks=clean_part(text=parts.blocks),
        details=clean_part(text=parts.details),
        required=parts.required,
    )


def new_brief_id() -> str:
    """A fresh id, given once when the question is asked."""
    return BRIEF_ID_PREFIX + secrets.token_hex(BRIEF_ID_HEX // 2)


def brief_text(*, question: str, parts: BriefParts, brief_id: str) -> str:
    """The text after `- [ ] ` for a new brief."""
    parts = clean_parts(parts=parts)
    segments = [clean_part(text=question), f"{KEY_ID}{KEY_SEPARATOR}{brief_id}"]
    named = (
        (KEY_REC, parts.recommendation),
        (KEY_OPTIONS, BRIEF_OPTION_SEPARATOR.join(parts.options)),
        (KEY_IF_WRONG, parts.if_wrong),
        (KEY_BLOCKS, parts.blocks),
        (KEY_DETAILS, parts.details),
    )
    segments.extend(f"{key}{KEY_SEPARATOR}{value}" for key, value in named if value)
    if parts.required:
        segments.append(BRIEF_REQUIRED_MARK)
    return BRIEF_SEPARATOR.join(segments)


def revision_of(*, text: str) -> str:
    """A short mark of the unanswered line's text, to tell whether it is the one shown."""
    return hashlib.sha256(text.encode()).hexdigest()[:BRIEF_REVISION_HEX]


def _read_segments(*, segments: list[str]) -> tuple[str, BriefParts]:
    """The id and parts named by the segments after the question; unknown ones go to details."""
    values: dict[str, str] = {}
    extra: list[str] = []
    required = False
    for segment in segments:
        key, _, value = segment.partition(KEY_SEPARATOR)
        if segment.strip() == BRIEF_REQUIRED_MARK:
            required = True
        elif value and key in (KEY_ID, KEY_REC, KEY_OPTIONS, KEY_IF_WRONG, KEY_BLOCKS, KEY_DETAILS):
            values[key] = value.strip()
        else:
            extra.append(segment.strip())
    details = " ".join([values.get(KEY_DETAILS, ""), *extra]).strip()
    options = values.get(KEY_OPTIONS, "")
    return values.get(KEY_ID, ""), BriefParts(
        recommendation=values.get(KEY_REC, ""),
        options=tuple(o.strip() for o in options.split(BRIEF_OPTION_SEPARATOR) if o.strip()),
        if_wrong=values.get(KEY_IF_WRONG, ""),
        blocks=values.get(KEY_BLOCKS, ""),
        details=details,
        required=required,
    )


def parse_brief(*, text: str, answered: bool, number: int) -> Brief:
    """The brief on one question line; `text` is what follows `- [ ] ` or `- [x] `."""
    body, answer = text, ""
    if answered and ANSWER_SEPARATOR in text:
        body, answer = text.split(ANSWER_SEPARATOR, 1)
    revision = revision_of(text=body)
    question, *segments = body.split(BRIEF_SEPARATOR)
    brief_id, parts = _read_segments(segments=segments)
    return Brief(
        brief_id=brief_id or BRIEF_LEGACY_ID_PREFIX + revision,
        revision=revision,
        number=number,
        question=question.strip(),
        parts=parts,
        answered=answered,
        answer=answer.strip(),
    )


def briefs_of(*, task: Task) -> tuple[Brief, ...]:
    """Every question under Needs you as a brief, numbered as `spine task answer --n` counts."""
    return tuple(
        parse_brief(text=text, answered=answered, number=number)
        for number, (answered, text) in enumerate(task.questions(), start=1)
    )


def open_briefs(*, task: Task) -> tuple[Brief, ...]:
    return tuple(brief for brief in briefs_of(task=task) if not brief.answered)


def open_required(*, task: Task) -> tuple[Brief, ...]:
    return tuple(brief for brief in open_briefs(task=task) if brief.required)


def check_no_required_open(*, task: Task, action: str) -> None:
    """Refuse `action` (go or done) while a required brief is unanswered."""
    waiting = open_required(task=task)
    if waiting:
        raise InvalidTaskValueError(
            f"{task.task_id} cannot {action} yet: question {waiting[0].number} must be "
            + f"answered first ({waiting[0].question})"
        )


def find_open_brief(*, task: Task, brief_id: str, revision: str) -> Brief:
    """The one open brief with this id, still at this revision; refused otherwise."""
    if not brief_id or not revision:
        raise InvalidTaskValueError("an answer names its question and the version shown")
    matches = [brief for brief in open_briefs(task=task) if brief.brief_id == brief_id]
    if not matches:
        raise InvalidTaskValueError(f"{task.task_id} has no open question {brief_id}")
    if len(matches) > 1:
        raise InvalidTaskValueError(f"{task.task_id} has two open questions {brief_id}")
    if matches[0].revision != revision:
        raise InvalidTaskValueError(
            f"question {brief_id} on {task.task_id} changed after the page loaded; reload it"
        )
    return matches[0]


def answer_message(*, brief: Brief, answer: str) -> str:
    """What the runner is sent: the whole question, so answers that differ late stay apart."""
    question = brief.question.replace(QUOTE_MARK, SAFE_QUOTE_MARK)
    return ANSWER_MESSAGE_TEMPLATE.format(question=question, answer=answer)


def owner_words(*, text: str) -> str:
    """Only what Chris wrote: an answer message without the question it quotes."""
    match = ANSWER_MESSAGE_PATTERN.match(text)
    return match.group("answer") if match else text
