"""The manifest inside a lead plan: the tasks the plan would create, and in what order.

The plan file carries it as one fenced block whose info string is ``spine-manifest`` and
whose body is JSON. Nothing reads it to create tasks until Chris approves the plan; the hand-out
step reads it with ``read_manifest``.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

from ..constants import (
    LEAD_MANIFEST_DIGEST_HEX,
    LEAD_MANIFEST_FENCE_INFO,
    LEAD_MANIFEST_MAX_TASKS,
    LEAD_MANIFEST_VERSION,
    LEAD_TASK_KEY_PATTERN,
    TASK_KINDS,
    TASK_SIZES,
    TASK_UNSET,
)

TASK_KEY = re.compile(LEAD_TASK_KEY_PATTERN)
FENCE_LINE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
# Markdown's own line endings; str.splitlines also splits on U+2028 and others inside JSON text.
LINE_ENDING = re.compile(r"\r\n|\r|\n")
# Raw HTML could hide a fence from a Markdown reader; plan files carry none.
HTML_LINE = re.compile(r"^ {0,3}<")
USABLE_KINDS = tuple(kind for kind in TASK_KINDS if kind != TASK_UNSET)
USABLE_SIZES = tuple(size for size in TASK_SIZES if size != TASK_UNSET)
TASK_FIELDS = frozenset({"key", "title", "kind", "size", "order", "depends_on", "card", "ticket"})
MANIFEST_FIELDS = frozenset({"version", "project", "milestone", "tasks"})
# Closing-fence and info-string blanks as Markdown counts them; str.strip also takes U+00A0.
MARKDOWN_BLANKS = " \t"


class ManifestError(ValueError):
    """The manifest is missing, is not JSON, or breaks one of its rules."""


@dataclass(frozen=True, slots=True)
class ManifestTask:
    """One task the plan would create."""

    key: str
    title: str
    kind: str
    size: str
    order: int
    depends_on: tuple[str, ...] = ()
    card: str = ""
    ticket: str = ""

    def as_dict(self) -> dict[str, object]:
        return {
            "key": self.key,
            "title": self.title,
            "kind": self.kind,
            "size": self.size,
            "order": self.order,
            "depends_on": list(self.depends_on),
            "card": self.card,
            "ticket": self.ticket,
        }


@dataclass(frozen=True, slots=True)
class Manifest:
    """Every task a plan would create, in hand-out order."""

    project: str
    milestone: str
    tasks: tuple[ManifestTask, ...]
    version: int = LEAD_MANIFEST_VERSION

    def as_dict(self) -> dict[str, object]:
        return {
            "version": self.version,
            "project": self.project,
            "milestone": self.milestone,
            "tasks": [task.as_dict() for task in self.tasks],
        }

    @property
    def digest(self) -> str:
        """A short mark of the manifest's content, for telling whether it changed."""
        canonical = json.dumps(self.as_dict(), sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(canonical.encode()).hexdigest()[:LEAD_MANIFEST_DIGEST_HEX]


def _text_field(*, entry: dict[str, object], name: str) -> str:
    value = entry.get(name, "")
    if not isinstance(value, str) or not value.strip():
        raise ManifestError(f"task field {name!r} must be non-empty text")
    return _check_encodable(value=value, name=name).strip()


def _check_fields(*, entry: dict[str, object], expected: frozenset[str], where: str) -> None:
    if set(entry) != expected:
        missing = sorted(expected - set(entry))
        extra = sorted(set(entry) - expected)
        raise ManifestError(f"{where} keys differ: missing {missing}, unexpected {extra}")


def _check_encodable(*, value: str, name: str) -> str:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as cause:
        raise ManifestError(f"task field {name!r} holds text that cannot be written") from cause
    return value


def _optional_text(*, entry: dict[str, object], name: str) -> str:
    value = entry.get(name, "")
    if not isinstance(value, str):
        raise ManifestError(f"task field {name!r} must be text")
    return _check_encodable(value=value, name=name).strip()


def _choice(*, entry: dict[str, object], name: str, allowed: tuple[str, ...]) -> str:
    value = _text_field(entry=entry, name=name)
    if value not in allowed:
        raise ManifestError(f"task field {name}={value!r} is not one of {', '.join(allowed)}")
    return value


def _depends_on(*, entry: dict[str, object]) -> tuple[str, ...]:
    value = entry.get("depends_on", [])
    if not isinstance(value, list) or not all(isinstance(key, str) for key in value):
        raise ManifestError("task field 'depends_on' must be a list of task keys")
    return tuple(dict.fromkeys(key.strip() for key in value))


def _order(*, entry: dict[str, object]) -> int:
    value = entry.get("order")
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ManifestError("task field 'order' must be a whole number from 1")
    return value


def task_from_dict(*, entry: object) -> ManifestTask:
    """One manifest task, with each field checked."""
    if not isinstance(entry, dict):
        raise ManifestError("each task must be an object")
    _check_fields(entry=entry, expected=TASK_FIELDS, where="a task's")
    key = _text_field(entry=entry, name="key")
    if TASK_KEY.match(key) is None:
        raise ManifestError(f"task key {key!r} must be lower-case words joined by '-'")
    return ManifestTask(
        key=key,
        title=" ".join(_text_field(entry=entry, name="title").split()),
        kind=_choice(entry=entry, name="kind", allowed=USABLE_KINDS),
        size=_choice(entry=entry, name="size", allowed=USABLE_SIZES),
        order=_order(entry=entry),
        depends_on=_depends_on(entry=entry),
        card=_optional_text(entry=entry, name="card"),
        ticket=" ".join(_optional_text(entry=entry, name="ticket").split()),
    )


def _check_keys(*, tasks: tuple[ManifestTask, ...]) -> None:
    keys = [task.key for task in tasks]
    repeated = sorted({key for key in keys if keys.count(key) > 1})
    if repeated:
        raise ManifestError(f"task keys repeat: {', '.join(repeated)}")
    known = set(keys)
    for task in tasks:
        unknown = [key for key in task.depends_on if key not in known]
        if unknown:
            raise ManifestError(f"{task.key} depends on unknown {', '.join(unknown)}")
        if task.key in task.depends_on:
            raise ManifestError(f"{task.key} depends on itself")


def _check_order(*, tasks: tuple[ManifestTask, ...]) -> None:
    """Every dependency comes strictly earlier in order, which also rules out a cycle."""
    order_of = {task.key: task.order for task in tasks}
    for task in tasks:
        late = [key for key in task.depends_on if order_of[key] >= task.order]
        if late:
            raise ManifestError(
                f"{task.key} (order {task.order}) depends on {', '.join(late)}, "
                "which must come earlier"
            )


def manifest_from_dict(*, payload: object) -> Manifest:
    """A checked manifest from its decoded JSON."""
    if not isinstance(payload, dict):
        raise ManifestError("the manifest must be a JSON object")
    _check_fields(entry=payload, expected=MANIFEST_FIELDS, where="the manifest's")
    version = payload.get("version")
    if type(version) is not int or version != LEAD_MANIFEST_VERSION:
        raise ManifestError(f"manifest version must be {LEAD_MANIFEST_VERSION}")
    entries = payload.get("tasks")
    if not isinstance(entries, list) or not entries:
        raise ManifestError("the manifest must list at least one task")
    if len(entries) > LEAD_MANIFEST_MAX_TASKS:
        raise ManifestError(f"the manifest lists more than {LEAD_MANIFEST_MAX_TASKS} tasks")
    tasks = tuple(task_from_dict(entry=entry) for entry in entries)
    _check_keys(tasks=tasks)
    _check_order(tasks=tasks)
    return Manifest(
        project=_text_field(entry=payload, name="project"),
        milestone=_text_field(entry=payload, name="milestone"),
        tasks=tuple(sorted(tasks, key=lambda task: (task.order, task.key))),
    )


def _closes(*, line: str, opener: str) -> bool:
    match = FENCE_LINE.match(line)
    return (
        match is not None
        and match.group(1)[0] == opener[0]
        and len(match.group(1)) >= len(opener)
        and not match.group(2).strip(MARKDOWN_BLANKS)
    )


def manifest_bodies(*, text: str) -> list[str]:
    """The body of every fenced block whose info string is the manifest's, as Markdown reads them."""
    bodies: list[str] = []
    opener = ""
    body: list[str] | None = None
    for line in LINE_ENDING.split(text):
        if opener:
            if _closes(line=line, opener=opener):
                if body is not None:
                    bodies.append("\n".join(body))
                opener, body = "", None
            elif body is not None:
                body.append(line)
            continue
        if HTML_LINE.match(line):
            raise ManifestError("the plan holds raw HTML, which could hide its manifest")
        match = FENCE_LINE.match(line)
        if match is None or (match.group(1)[0] == "`" and "`" in match.group(2)):
            continue
        opener = match.group(1)
        is_manifest = match.group(2).strip(MARKDOWN_BLANKS) == LEAD_MANIFEST_FENCE_INFO
        body = [] if is_manifest else None
    if body is not None:
        bodies.append("\n".join(body))
    return bodies


def read_manifest(*, text: str) -> Manifest:
    """The one manifest block in a plan file, checked."""
    blocks = manifest_bodies(text=text)
    # Every spelling of the opener anywhere, nested in a list or quote included, must be the block.
    openers = sum(text.count(f"{mark}{LEAD_MANIFEST_FENCE_INFO}") for mark in ("```", "~~~"))
    if openers != len(blocks):
        raise ManifestError(
            f"the plan names {LEAD_MANIFEST_FENCE_INFO} {openers} times, outside one top-level block"
        )
    if len(blocks) != 1:
        raise ManifestError(
            f"expected one ```{LEAD_MANIFEST_FENCE_INFO} block, found {len(blocks)}"
        )
    try:
        payload = json.loads(blocks[0])
    except ValueError as cause:
        raise ManifestError(f"the manifest is not JSON: {cause}") from cause
    return manifest_from_dict(payload=payload)


def manifest_block(*, manifest: Manifest) -> str:
    """The fenced block that carries the manifest in a plan file."""
    # Backticks and tildes only occur inside JSON strings; escaped, no card can spell a fence.
    body = (
        json.dumps(manifest.as_dict(), indent=2, ensure_ascii=False)
        .replace("`", "\\u0060")
        .replace("~", "\\u007e")
    )
    return f"```{LEAD_MANIFEST_FENCE_INFO}\n{body}\n```"
