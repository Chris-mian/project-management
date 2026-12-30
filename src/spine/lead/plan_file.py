"""The plan file: where one milestone's plan is written, and how it reads back."""

from __future__ import annotations

import fcntl
import os
import re
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from ..constants import (
    LEAD_NAME_PATTERN,
    LEAD_PLAN_FILE_SEPARATOR,
    LEAD_PLAN_FILE_SUFFIX,
    LEAD_PLAN_STATUS_DRAFT,
    LEAD_PLANS_DIR_NAME,
)
from ..paths import tasks_dir
from .manifest import MANIFEST_HEADING, manifest_block
from .model import SECTIONS, LeadPlan

SAFE_NAME = re.compile(LEAD_NAME_PATTERN)
FRONT_MATTER_FENCE = "---"
FRONT_MATTER_LINE = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*):[ \t]*(.*)$")
ENTRY_JOINER = " — "
BLOCK_START = re.compile(r"^[#>+*=|\[-]")
# Characters escaped wherever they stand: code, HTML and strike-through or fence runs.
INLINE_ESCAPED = ("`", "<", "~")
ORDERED_MARKER = re.compile(r"^(\d{1,9})([.)])(?=\s|$)")


class UnsafeNameError(ValueError):
    """A project or milestone name that cannot name a plan file or be written in one."""


class PlanLockedError(RuntimeError):
    """The plan on file is past draft, so a new plan may not replace it."""


@dataclass(frozen=True, slots=True)
class PlanFile:
    """A plan file on disk with its front matter read."""

    path: Path
    fields: dict[str, str] | None

    @property
    def status(self) -> str:
        """The plan's status; "" when its front matter cannot be read."""
        return (self.fields or {}).get("status", "")


def plans_dir() -> Path:
    """Plan files sit in their own folder beside the task files."""
    return tasks_dir() / LEAD_PLANS_DIR_NAME


def plan_path(*, project: str, milestone: str) -> Path:
    """The one plan file for a project's milestone; a name outside the safe pattern is refused."""
    for name in (project, milestone):
        if SAFE_NAME.match(name) is None or LEAD_PLAN_FILE_SEPARATOR in name:
            raise UnsafeNameError(f"{name!r} cannot name a plan file")
    return plans_dir() / f"{project}{LEAD_PLAN_FILE_SEPARATOR}{milestone}{LEAD_PLAN_FILE_SUFFIX}"


@contextmanager
def plan_lock(*, path: Path) -> Iterator[None]:
    """An exclusive lock on the plans folder, held by every writer of a plan file and released
    when its process ends; it leaves no file behind."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path.parent, os.O_RDONLY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def front_matter(*, text: str) -> dict[str, str] | None:
    """The `key: value` lines between the opening fences; None when they cannot be trusted.

    Unknown keys are kept. A missing closing fence, a line that is not `key: value`, or a key
    written twice makes the whole block unreadable.
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != FRONT_MATTER_FENCE:
        return None
    fields: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == FRONT_MATTER_FENCE:
            return fields
        match = FRONT_MATTER_LINE.match(line)
        if match is None or match.group(1) in fields:
            return None
        fields[match.group(1)] = match.group(2).strip()
    return None


def read_plan_file(*, path: Path) -> PlanFile | None:
    """The plan file at `path`, or None when there is none."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    return PlanFile(path=path, fields=front_matter(text=text))


def inline_text(*, text: str) -> str:
    """Model text as one Markdown line that cannot open a heading, list, quote, fence or HTML."""
    flat = " ".join(text.split()).replace("\\", "\\\\")
    for mark in INLINE_ESCAPED:
        flat = flat.replace(mark, f"\\{mark}")
    if BLOCK_START.match(flat):
        return f"\\{flat}"
    return ORDERED_MARKER.sub(lambda match: f"{match.group(1)}\\{match.group(2)}", flat, count=1)


def _section_lines(*, plan: LeadPlan) -> list[str]:
    lines: list[str] = []
    for name, heading, _ in SECTIONS:
        lines += ["", f"## {heading}", ""]
        rows = plan.entries(field=name)
        lines += [
            f"- {ENTRY_JOINER.join(inline_text(text=part) for part in row if part)}"
            for row in rows
        ]
        lines += [] if rows else ["- none"]
    return lines


def render_plan_file(*, plan: LeadPlan, made_at: str) -> str:
    """The whole plan file: front matter, the plan's sections, then the manifest block."""
    header = [
        FRONT_MATTER_FENCE,
        f"project: {plan.project}",
        f"milestone: {plan.milestone}",
        f"status: {LEAD_PLAN_STATUS_DRAFT}",
        f"made_at: {made_at}",
        "approved_by:",
        f"manifest_digest: {plan.manifest.digest}",
        FRONT_MATTER_FENCE,
        "",
        f"# Plan — {plan.project} · {plan.milestone}: {inline_text(text=plan.milestone_title)}",
        "",
        inline_text(text=plan.summary) or "(no summary)",
    ]
    manifest = ["", MANIFEST_HEADING, "", manifest_block(manifest=plan.manifest), ""]
    return "\n".join(header + _section_lines(plan=plan) + manifest)


def write_plan_file(*, plan: LeadPlan, made_at: str) -> Path:
    """Write the plan, replacing only a draft; a plan past draft is refused."""
    path = plan_path(project=plan.project, milestone=plan.milestone)
    with plan_lock(path=path):
        existing = read_plan_file(path=path)
        if existing is not None and existing.status != LEAD_PLAN_STATUS_DRAFT:
            raise PlanLockedError(
                f"{path} is {existing.status or 'unreadable'}; a new plan does not replace it"
            )
        _replace_atomically(path=path, text=render_plan_file(plan=plan, made_at=made_at))
    return path


def _replace_atomically(*, path: Path, text: str) -> None:
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
