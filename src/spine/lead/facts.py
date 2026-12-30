"""What the lead knows about one milestone before it plans it, read without changing anything."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from ..constants import LEAD_SECTION_MAX_LINES, TASK_CLOSED_STEPS
from ..model import Doc
from ..plan.extract import open_questions_across
from ..plan.lines import plan_lines
from ..taskboard.project import MilestoneGroup, ProjectView

HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]")


class UnknownMilestoneError(LookupError):
    """The project has no milestone under that key."""


@dataclass(frozen=True, slots=True)
class MilestoneFacts:
    """One milestone as the plan document and the task files state it today."""

    project_slug: str
    project_name: str
    today: str
    key: str
    title: str
    target: str
    other_milestones: tuple[str, ...]
    open_items: tuple[str, ...]
    tasks: tuple[str, ...]
    waiting_on_chris: tuple[str, ...]
    section_text: str
    open_questions: tuple[str, ...] = ()


def find_group(*, view: ProjectView, key: str) -> MilestoneGroup:
    """The milestone filed under `key`, or an error naming the keys the project has."""
    for group in view.milestones:
        if group.milestone.key == key:
            return group
    known = ", ".join(group.milestone.key for group in view.milestones) or "none"
    raise UnknownMilestoneError(f"no milestone {key!r}; this project has: {known}")


def _target_of(*, group: MilestoneGroup) -> str:
    return group.milestone.target_date or group.milestone.target or "no date"


def _task_line(*, row: object) -> str:
    pr = f" · PR {row.pr}" if getattr(row, "pr", "") else ""
    return f"{row.task_id} [{row.step}, {row.kind}, {row.size}] {row.title}{pr}"


def _waiting_lines(*, group: MilestoneGroup) -> tuple[str, ...]:
    return tuple(
        f"{row.task_id}: {question}"
        for row in group.rows
        if row.step not in TASK_CLOSED_STEPS
        for question in row.questions
    )


def _heading_level(*, line: str) -> int:
    match = HEADING.match(line)
    return len(match.group(1)) if match is not None else 0


def _section_end(*, body: str, start: int, later_milestones: tuple[int, ...]) -> int:
    """The 1-based line that ends the section: the next milestone, else the next heading at the
    milestone's level or above outside a fenced block, else the end of the document."""
    stated = dict(plan_lines(body=body))
    last = len(body.splitlines())
    level = _heading_level(line=stated.get(start, ""))
    for number in range(start + 1, last + 1):
        if number in later_milestones:
            return number
        found = _heading_level(line=stated.get(number, ""))
        if found and (not level or found <= level):
            return number
    return last + 1


def section_text(*, docs: tuple[Doc, ...], group: MilestoneGroup, view: ProjectView) -> str:
    """The plan document's own lines for this milestone, up to where the next part begins."""
    doc = next((doc for doc in docs if doc.doc_id == group.milestone.doc_id), None)
    if doc is None:
        return ""
    start = group.milestone.line
    later = tuple(
        other.milestone.line
        for other in view.milestones
        if other.milestone.doc_id == doc.doc_id and other.milestone.line > start
    )
    end = min(_section_end(body=doc.body, start=start, later_milestones=later),
              start + LEAD_SECTION_MAX_LINES)
    return "\n".join(doc.body.splitlines()[start - 1 : end - 1]).strip()


def milestone_facts(
    *, view: ProjectView, key: str, docs: tuple[Doc, ...], now: datetime
) -> MilestoneFacts:
    """Everything the prompt states about the milestone, gathered from the project page."""
    group = find_group(view=view, key=key)
    return MilestoneFacts(
        project_slug=view.summary.slug,
        project_name=view.summary.name,
        today=now.date().isoformat(),
        key=key,
        title=group.milestone.title,
        target=_target_of(group=group),
        other_milestones=tuple(
            f"{other.milestone.key}: {other.milestone.title} (target {_target_of(group=other)})"
            for other in view.milestones
            if other.milestone.key != key
        ),
        open_items=tuple(
            f"{item.title} [{item.status}]" for item in group.open_items
        ),
        tasks=tuple(_task_line(row=row) for row in group.rows),
        waiting_on_chris=_waiting_lines(group=group),
        section_text=section_text(docs=docs, group=group, view=view),
        open_questions=open_questions_across(docs=docs),
    )
