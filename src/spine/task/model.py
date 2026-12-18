"""What a task file is: flat front matter, then `## ` sections.

Parsing keeps every byte it does not understand. A task that was parsed and not changed
renders back to the exact text it came from; a change rewrites only the lines it touches.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum

from ..constants import (
    FRONTMATTER_DELIMITER,
    TASK_AREAS,
    TASK_CLOSED_STEPS,
    TASK_FIELD_AREA,
    TASK_FIELD_DUE,
    TASK_FIELD_ID,
    TASK_FIELD_PRIORITY,
    TASK_FIELDS,
    TASK_GO_BY_VALUES,
    TASK_KINDS,
    TASK_LEGACY_PRIORITIES,
    TASK_PRIORITIES,
    TASK_SECTION_CARD,
    TASK_SECTION_LOG,
    TASK_SECTION_NEEDS_YOU,
    TASK_SECTION_REQUEST,
    TASK_SECTIONS,
    TASK_SIZES,
    TASK_SOURCES,
    TASK_STEPS,
    TASK_UNSET,
)
from ..taskrun.constants import FIELD_PREPARED_BY, FIELD_RUN, PREPARED_BY_RUNNER, RUN_BACKGROUND

SECTION_HEADING_PREFIX = "## "
DEMOTED_HEADING_PREFIX = "### "
FENCE_MARKERS = ("```", "~~~")
COMMENT_PREFIX = "#"
DEFAULT_NEWLINE = "\n"
KEY_PATTERN = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*):(.*)$")
ID_PATTERN = re.compile(r"^([A-Za-z]+)(\d+)$")
QUESTION_PATTERN = re.compile(r"^- \[( |x|X)\] (.*)$")
UNANSWERED_MARK = " "


class TaskStep(StrEnum):
    """Where a task is in its life. Values match TASK_STEPS."""

    SUGGESTED = "suggested"
    SAVED = "saved"
    CARD_READY = "card_ready"
    GO = "go"
    WORKING = "working"
    NEEDS_YOU = "needs_you"
    IN_REVIEW = "in_review"
    DONE = "done"
    DROPPED = "dropped"


class TaskSize(StrEnum):
    """How much ceremony a task needs before work starts. Values match TASK_SIZES."""

    TINY = "tiny"
    SMALL = "small"
    BIG = "big"
    UNSET = "unset"


class TaskKind(StrEnum):
    """What sort of work a task is; picks the card template. Values match TASK_KINDS."""

    INVESTIGATION = "investigation"
    CODE = "code"
    REVIEW = "review"
    DESIGN = "design"
    DOC = "doc"
    DATA = "data"
    MESSAGE = "message"
    UNSET = "unset"


class TaskSource(StrEnum):
    """How a task was captured. Values match TASK_SOURCES."""

    LATER = "later"
    T = "t"
    SESSION = "session"
    DASHBOARD = "dashboard"
    SWEEP = "sweep"
    MISSED = "missed"
    IMPORT = "import"
    SLACK = "slack"


# Fields whose values are checked on every write, with the values they accept.
ALLOWED_VALUES: dict[str, tuple[str, ...]] = {
    "step": TASK_STEPS,
    "size": TASK_SIZES,
    "kind": TASK_KINDS,
    "source": TASK_SOURCES,
    # Empty clears the field; the P0-P3 spellings stay valid for imported todos.
    TASK_FIELD_PRIORITY: ("", *TASK_PRIORITIES, *TASK_LEGACY_PRIORITIES),
    TASK_FIELD_AREA: ("", *TASK_AREAS),
}
DUE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class TaskParseError(ValueError):
    """A task file that cannot be read. It is reported, never rewritten."""

    def __init__(self, *, source: str, line_number: int | None, problem: str) -> None:
        self.source = source
        self.line_number = line_number
        self.problem = problem
        where = f"{source}:{line_number}" if line_number is not None else source
        super().__init__(f"cannot read task file {where}: {problem}")


class InvalidTaskValueError(ValueError):
    """A field value outside the allowed set, or a field that may not be changed."""


def now_stamp() -> str:
    """Local time with its offset, to the second. Readable in the file and sortable."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def clean_value(*, value: object) -> str:
    """One line of text for a front matter value: whitespace runs collapse to one space."""
    if value is None:
        return ""
    return " ".join(str(value).split())


def split_task_id(*, task_id: str) -> tuple[str, int] | None:
    """`T42` -> ("T", 42); None for anything that is not `<letters><digits>`."""
    match = ID_PATTERN.match(task_id)
    if match is None:
        return None
    return match.group(1), int(match.group(2))


def validate_field(*, key: str, value: str) -> None:
    """Raise InvalidTaskValueError when `value` is not allowed for `key`."""
    allowed = ALLOWED_VALUES.get(key)
    if allowed is not None and value not in allowed:
        raise InvalidTaskValueError(f"{key} must be one of {', '.join(allowed)}, not {value!r}")
    if key == "go_by" and value and value.split(" ", 1)[0] not in TASK_GO_BY_VALUES:
        raise InvalidTaskValueError(
            f"go_by must start with one of {', '.join(TASK_GO_BY_VALUES)}, not {value!r}"
        )
    if key == TASK_FIELD_DUE and value and not DUE_PATTERN.match(value):
        raise InvalidTaskValueError(f"due must be a YYYY-MM-DD date, not {value!r}")
    if not KEY_PATTERN.match(f"{key}:"):
        raise InvalidTaskValueError(f"{key!r} is not a valid front matter key")


@dataclass(frozen=True, slots=True)
class FrontMatterLine:
    """One line between the `---` fences. `key` is None for blank and comment lines."""

    key: str | None
    value: str
    text: str


@dataclass(frozen=True, slots=True)
class Section:
    """A `## heading` and everything up to the next one, kept exactly as written."""

    heading: str
    heading_line: str
    body: str

    @property
    def text(self) -> str:
        """The body without the blank lines around it."""
        return self.body.strip("\r\n")


@dataclass(frozen=True, slots=True)
class Task:
    """One task file: its front matter in order, then its sections in order.

    Known fields read as properties (`task.step`); unknown keys and unknown sections are
    kept and written back untouched.
    """

    opening_line: str
    front_matter: tuple[FrontMatterLine, ...]
    closing_line: str
    preamble: str
    sections: tuple[Section, ...]
    newline: str = DEFAULT_NEWLINE

    # ---- reading ---------------------------------------------------------------------------

    def field(self, *, key: str) -> str:
        """A front matter value, or "" when the key is absent."""
        for line in self.front_matter:
            if line.key == key:
                return line.value
        return ""

    @property
    def fields(self) -> dict[str, str]:
        """Every front matter key and value, in file order."""
        return {line.key: line.value for line in self.front_matter if line.key is not None}

    @property
    def extra_fields(self) -> dict[str, str]:
        """Front matter keys this module does not know, kept for whoever wrote them."""
        return {key: value for key, value in self.fields.items() if key not in TASK_FIELDS}

    @property
    def task_id(self) -> str:
        return self.field(key=TASK_FIELD_ID)

    @property
    def title(self) -> str:
        return self.field(key="title")

    @property
    def kind(self) -> str:
        return self.field(key="kind") or TASK_UNSET

    @property
    def size(self) -> str:
        return self.field(key="size") or TASK_UNSET

    @property
    def step(self) -> str:
        return self.field(key="step")

    @property
    def goal(self) -> str:
        return self.field(key="goal")

    @property
    def priority(self) -> str:
        """urgent, high, normal or low; "" when unset. P0-P3 read as those words."""
        written = self.field(key=TASK_FIELD_PRIORITY)
        return TASK_LEGACY_PRIORITIES.get(written, written)

    @property
    def due(self) -> str:
        """The due date as YYYY-MM-DD, or ""."""
        return self.field(key=TASK_FIELD_DUE)

    @property
    def area(self) -> str:
        """platform, workflow or personal; "" when the task does not say."""
        return self.field(key=TASK_FIELD_AREA)

    @property
    def ticket(self) -> str:
        return self.field(key="ticket")

    @property
    def pr(self) -> str:
        return self.field(key="pr")

    @property
    def branch(self) -> str:
        return self.field(key="branch")

    @property
    def worktree(self) -> str:
        return self.field(key="worktree")

    @property
    def owner(self) -> str:
        return self.field(key="owner")

    @property
    def go_by(self) -> str:
        return self.field(key="go_by")

    @property
    def waived(self) -> str:
        return self.field(key="waived")

    @property
    def source(self) -> str:
        return self.field(key="source")

    @property
    def created_at(self) -> str:
        return self.field(key="created_at")

    @property
    def updated_at(self) -> str:
        return self.field(key="updated_at")

    @property
    def section_names(self) -> tuple[str, ...]:
        return tuple(section.heading for section in self.sections)

    def section(self, *, name: str) -> str:
        """A section's text without surrounding blank lines; "" when absent or empty."""
        for section in self.sections:
            if section.heading == name:
                return section.text
        return ""

    @property
    def request(self) -> str:
        return self.section(name=TASK_SECTION_REQUEST)

    @property
    def card(self) -> str:
        return self.section(name=TASK_SECTION_CARD)

    @property
    def has_card(self) -> bool:
        return bool(self.card.strip())

    @property
    def is_runner_carried(self) -> bool:
        """Whether the background runner, not a live session, carries this task."""
        return (
            self.field(key=FIELD_RUN) == RUN_BACKGROUND
            or self.field(key=FIELD_PREPARED_BY) == PREPARED_BY_RUNNER
        )

    def is_live_carried(self, *, bound_sessions: Sequence[str], machine: str) -> bool:
        """Whether a live session has taken this task over, whatever runner fields remain.

        `owner` names the session that started it; here it holds while that session is still
        bound, and an owner on another machine holds as written, since its bindings are not here.
        """
        owner_machine, _, session = self.owner.rpartition(":")
        if not session:
            return False
        if owner_machine != machine:
            return True
        return session in bound_sessions

    @property
    def is_open(self) -> bool:
        return self.step not in TASK_CLOSED_STEPS

    @property
    def is_waived(self) -> bool:
        return bool(self.waived)

    def questions(self) -> tuple[tuple[bool, str], ...]:
        """`- [ ]` / `- [x]` lines under Needs you, as (answered, text), in order."""
        found: list[tuple[bool, str]] = []
        for line in self.section(name=TASK_SECTION_NEEDS_YOU).splitlines():
            match = QUESTION_PATTERN.match(line.strip())
            if match is not None:
                found.append((match.group(1) != UNANSWERED_MARK, match.group(2)))
        return tuple(found)

    @property
    def open_question_count(self) -> int:
        return sum(1 for answered, _ in self.questions() if not answered)

    # ---- changing --------------------------------------------------------------------------

    def with_fields(self, *, fields: dict[str, object]) -> Task:
        """A copy with these front matter values; unchanged values keep their exact line."""
        updated = list(self.front_matter)
        for key, raw_value in fields.items():
            value = clean_value(value=raw_value)
            validate_field(key=key, value=value)
            rendered = f"{key}: {value}{self.newline}" if value else f"{key}:{self.newline}"
            for index, line in enumerate(updated):
                if line.key == key:
                    if line.value != value:
                        updated[index] = FrontMatterLine(key=key, value=value, text=rendered)
                    break
            else:
                updated.append(FrontMatterLine(key=key, value=value, text=rendered))
        return replace(self, front_matter=tuple(updated))

    def with_section(self, *, name: str, text: str) -> Task:
        """A copy whose section `name` holds `text`, adding the section if missing.

        A line in `text` that starts with `## ` would split the file into a new section, so
        it is demoted to `### `.
        """
        body = _section_body(text=_demote_headings(text=text), newline=self.newline)
        return self._replace_section(name=name, body=body)

    def with_line_appended(self, *, name: str, line: str) -> Task:
        """A copy with one line added at the end of section `name`."""
        existing = self.section(name=name)
        single_line = clean_value(value=line)
        combined = f"{existing}\n{single_line}" if existing else single_line
        return self.with_section(name=name, text=combined)

    def with_log_entry(self, *, event: str) -> Task:
        """A copy with `- <timestamp> <event>` added to the Log section."""
        return self.with_line_appended(name=TASK_SECTION_LOG, line=f"- {now_stamp()} {event}")

    def _replace_section(self, *, name: str, body: str) -> Task:
        sections = list(self.sections)
        for index, section in enumerate(sections):
            if section.heading == name:
                sections[index] = replace(section, body=body)
                return replace(self, sections=tuple(sections))
        new_section = Section(
            heading=name, heading_line=f"{SECTION_HEADING_PREFIX}{name}{self.newline}", body=body
        )
        position = _insert_position(sections=sections, name=name)
        if (
            position == len(sections)
            and sections
            and not sections[-1].body.endswith(self.newline * 2)
        ):
            last = sections[-1]
            sections[-1] = replace(last, body=last.body.rstrip("\r\n") + self.newline * 2)
        sections.insert(position, new_section)
        return replace(self, sections=tuple(sections))


def _demote_headings(*, text: str) -> str:
    lines = []
    in_fence = False
    for line in text.splitlines():
        if line.lstrip().startswith(FENCE_MARKERS):
            in_fence = not in_fence
        if not in_fence and line.startswith(SECTION_HEADING_PREFIX):
            line = f"#{line}"
        lines.append(line)
    return "\n".join(lines)


def _section_body(*, text: str, newline: str) -> str:
    """A blank line after the heading's content, so sections stay visually apart."""
    trimmed = text.strip("\r\n")
    if not trimmed.strip():
        return newline
    return newline.join(trimmed.splitlines()) + newline * 2


def _insert_position(*, sections: list[Section], name: str) -> int:
    """Where a missing known section goes: before the first later known section present."""
    if name not in TASK_SECTIONS:
        return len(sections)
    later = set(TASK_SECTIONS[TASK_SECTIONS.index(name) + 1 :])
    for index, section in enumerate(sections):
        if section.heading in later:
            return index
    return len(sections)


def _strip_newline(*, line: str) -> str:
    return line.rstrip("\r\n")


def _parse_front_matter_line(*, line: str, source: str, line_number: int) -> FrontMatterLine:
    content = _strip_newline(line=line)
    if not content.strip() or content.lstrip().startswith(COMMENT_PREFIX):
        return FrontMatterLine(key=None, value="", text=line)
    if content[:1].isspace():
        raise TaskParseError(
            source=source,
            line_number=line_number,
            problem="front matter must be flat `key: value` lines, not indented ones",
        )
    match = KEY_PATTERN.match(content)
    if match is None:
        raise TaskParseError(
            source=source, line_number=line_number, problem=f"not a `key: value` line: {content!r}"
        )
    return FrontMatterLine(key=match.group(1), value=match.group(2).strip(), text=line)


def parse_task(*, text: str, source: str = "<text>") -> Task:
    """Read a task file. Raises TaskParseError, naming the line, when it does not parse."""
    lines = text.splitlines(keepends=True)
    if not lines or _strip_newline(line=lines[0]) != FRONTMATTER_DELIMITER:
        raise TaskParseError(
            source=source, line_number=1, problem="a task file starts with a `---` line"
        )
    newline = DEFAULT_NEWLINE
    if lines[0].endswith("\r\n"):
        newline = "\r\n"
    closing_index = None
    for index in range(1, len(lines)):
        if _strip_newline(line=lines[index]) == FRONTMATTER_DELIMITER:
            closing_index = index
            break
    if closing_index is None:
        raise TaskParseError(
            source=source, line_number=None, problem="the front matter has no closing `---` line"
        )
    front_matter: list[FrontMatterLine] = []
    seen: set[str] = set()
    for index in range(1, closing_index):
        parsed = _parse_front_matter_line(line=lines[index], source=source, line_number=index + 1)
        if parsed.key is not None:
            if parsed.key in seen:
                raise TaskParseError(
                    source=source,
                    line_number=index + 1,
                    problem=f"the key {parsed.key!r} appears twice",
                )
            seen.add(parsed.key)
        front_matter.append(parsed)
    if TASK_FIELD_ID not in seen:
        raise TaskParseError(source=source, line_number=None, problem="the front matter has no id")
    preamble, sections = _parse_sections(lines=lines[closing_index + 1 :])
    return Task(
        opening_line=lines[0],
        front_matter=tuple(front_matter),
        closing_line=lines[closing_index],
        preamble=preamble,
        sections=tuple(sections),
        newline=newline,
    )


def _parse_sections(*, lines: list[str]) -> tuple[str, list[Section]]:
    preamble: list[str] = []
    sections: list[Section] = []
    heading: str | None = None
    heading_line = ""
    body: list[str] = []
    in_fence = False
    for line in lines:
        if line.lstrip().startswith(FENCE_MARKERS):
            in_fence = not in_fence
        if not in_fence and line.startswith(SECTION_HEADING_PREFIX):
            if heading is not None:
                sections.append(
                    Section(heading=heading, heading_line=heading_line, body="".join(body))
                )
            heading = _strip_newline(line=line)[len(SECTION_HEADING_PREFIX) :].strip()
            heading_line = line
            body = []
            continue
        (body if heading is not None else preamble).append(line)
    if heading is not None:
        sections.append(Section(heading=heading, heading_line=heading_line, body="".join(body)))
    return "".join(preamble), sections


def render_task(*, task: Task) -> str:
    """The file text for a task. Byte-for-byte the input of parse_task if nothing changed."""
    parts = [task.opening_line]
    parts.extend(line.text for line in task.front_matter)
    parts.append(task.closing_line)
    parts.append(task.preamble)
    for section in task.sections:
        parts.append(section.heading_line)
        parts.append(section.body)
    return "".join(parts)


def new_task(
    *,
    task_id: str,
    title: str,
    request: str,
    source: str,
    kind: str = TASK_UNSET,
    size: str = TASK_UNSET,
    step: str = TaskStep.SAVED,
    goal: str | None = None,
    created_at: str | None = None,
) -> Task:
    """A fresh task with every known field and every section, ready to write."""
    stamp = created_at or now_stamp()
    values: dict[str, str] = {key: "" for key in TASK_FIELDS}
    values.update(
        {
            TASK_FIELD_ID: task_id,
            "title": clean_value(value=title),
            "kind": kind,
            "size": size,
            "step": str(step),
            "goal": clean_value(value=goal),
            "source": source,
            "created_at": stamp,
            "updated_at": stamp,
        }
    )
    for key, value in values.items():
        validate_field(key=key, value=value)
    front = "".join(f"{key}: {value}\n" if value else f"{key}:\n" for key, value in values.items())
    body_by_section = {
        TASK_SECTION_REQUEST: request.strip(),
        TASK_SECTION_LOG: f"- {stamp} created from {source}",
    }
    sections = []
    for name in TASK_SECTIONS:
        content = body_by_section.get(name, "")
        sections.append(f"{SECTION_HEADING_PREFIX}{name}\n" + (f"{content}\n" if content else ""))
    text = f"{FRONTMATTER_DELIMITER}\n{front}{FRONTMATTER_DELIMITER}\n" + "\n".join(sections)
    return parse_task(text=text, source=task_id)


def task_to_dict(*, task: Task) -> dict[str, object]:
    """A JSON-ready view: every front matter field plus has_card and open questions."""
    view: dict[str, object] = {key: task.field(key=key) for key in TASK_FIELDS}
    view.update(task.extra_fields)
    view["has_card"] = task.has_card
    view["open_questions"] = task.open_question_count
    return view
