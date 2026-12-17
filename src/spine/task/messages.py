"""The message thread on a task: what the owner sent after creating it, and the runner's replies.

Each message is one line under `## Messages`: `- <stamp> you: <text>` or
`- <stamp> worker: <text>`. The front matter field `messages_read` counts how many `you`
lines the worker has already been given, so the rest are unread.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from ..constants import TASK_SECTION_LOG
from .model import SECTION_HEADING_PREFIX, InvalidTaskValueError, Section, Task, now_stamp

MESSAGES_SECTION = "Messages"
MESSAGES_READ_FIELD = "messages_read"
AUTHOR_YOU = "you"
AUTHOR_WORKER = "worker"
AUTHORS = (AUTHOR_YOU, AUTHOR_WORKER)
MESSAGE_LINE_PATTERN = re.compile(r"^- (\S+) (you|worker): (.*)$")


@dataclass(frozen=True, slots=True)
class Message:
    """One line of the thread."""

    stamp: str
    author: str
    text: str


def _with_messages_section(*, task: Task) -> Task:
    """The task with an empty Messages section placed just before Log, if it has none.

    `with_section` puts a section it does not know at the end of the file, after Log; the
    thread reads better above the log, so it is placed here instead.
    """
    if MESSAGES_SECTION in task.section_names or TASK_SECTION_LOG not in task.section_names:
        return task
    sections = list(task.sections)
    position = task.section_names.index(TASK_SECTION_LOG)
    sections.insert(
        position,
        Section(
            heading=MESSAGES_SECTION,
            heading_line=f"{SECTION_HEADING_PREFIX}{MESSAGES_SECTION}{task.newline}",
            body=task.newline,
        ),
    )
    return replace(task, sections=tuple(sections))


def add_message(*, task: Task, author: str, text: str) -> Task:
    """A copy with one message appended. Raises InvalidTaskValueError for empty text or an
    author other than `you` or `worker`."""
    if author not in AUTHORS:
        raise InvalidTaskValueError(f"a message is from {' or '.join(AUTHORS)}, not {author!r}")
    if not text.strip():
        raise InvalidTaskValueError("a message needs some text")
    return _with_messages_section(task=task).with_line_appended(
        name=MESSAGES_SECTION, line=f"- {now_stamp()} {author}: {text}"
    )


def messages(*, task: Task) -> tuple[Message, ...]:
    """Every message in file order. Lines that are not messages are skipped."""
    found: list[Message] = []
    for line in task.section(name=MESSAGES_SECTION).splitlines():
        match = MESSAGE_LINE_PATTERN.match(line.strip())
        if match is not None:
            found.append(Message(stamp=match.group(1), author=match.group(2), text=match.group(3)))
    return tuple(found)


def _read_count(*, task: Task) -> int:
    """`messages_read` as a number; missing, empty, negative or not a number counts as 0."""
    try:
        return max(0, int(task.field(key=MESSAGES_READ_FIELD)))
    except ValueError:
        return 0


def _from_you(*, task: Task) -> tuple[Message, ...]:
    return tuple(message for message in messages(task=task) if message.author == AUTHOR_YOU)


def unread(*, task: Task) -> tuple[Message, ...]:
    """The owner's messages the worker has not been given yet."""
    return _from_you(task=task)[_read_count(task=task) :]


def owner_message_count(*, task: Task) -> int:
    """How many messages the owner has sent on the task."""
    return len(_from_you(task=task))


def mark_read(*, task: Task) -> Task:
    """A copy whose `messages_read` covers every message from the owner so far."""
    return task.with_fields(fields={MESSAGES_READ_FIELD: str(len(_from_you(task=task)))})
