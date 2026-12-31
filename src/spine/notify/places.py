"""Where a task belongs: its project, its milestone, and how far that milestone is."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from ..constants import (
    NOTIFY_BAR_CELLS,
    NOTIFY_BAR_DONE,
    NOTIFY_BAR_LEFT,
    NOTIFY_NO_PROJECT,
    TASK_MILESTONE_NONE,
    TASK_STEP_DONE,
)
from ..model import Project
from ..plan.model import ItemStatus, Milestone, PlanState
from ..task.model import Task
from ..taskboard.project import placements_for, project_tasks
from .notes import Note
from .writer import PlanChoice

GUESS_MARK = "probably "
NO_MILESTONE = "no milestone"
# `Milestone 1 — Title` or `M8: Title`, and a bracketed remark at the end of a title.
MILESTONE_HEADING = re.compile(
    r"^(?P<label>(?:Milestone |Phase |M)\d+)\s*(?:[—–:.-]\s*)?(?P<name>.*)$"
)
TRAILING_REMARK = re.compile(r"\s*\([^()]*\)\s*$")


@dataclass(frozen=True, slots=True)
class Place:
    """The heading a task is shown under: a project, a milestone and its progress."""

    project: str
    milestone: str = ""
    done: int = 0
    total: int = 0


NOWHERE = Place(project=NOTIFY_NO_PROJECT)


def progress_bar(*, done: int, total: int) -> str:
    """`▓▓▓░░░░░░░ 1 of 4`; "" when there is nothing to count. Full only when all are done."""
    if total <= 0:
        return ""
    filled = min(done, total) * NOTIFY_BAR_CELLS // total
    bar = NOTIFY_BAR_DONE * filled + NOTIFY_BAR_LEFT * (NOTIFY_BAR_CELLS - filled)
    return f"{bar} {done} of {total}"


def heading(*, place: Place) -> str:
    """The place in one line, without its bar."""
    if place == NOWHERE:
        return place.project
    return f"{place.project} · {place.milestone or NO_MILESTONE}"


def _milestone_title(*, milestone: Milestone) -> str:
    """The milestone's name as the plan states it, without a trailing remark."""
    title = TRAILING_REMARK.sub("", milestone.title)
    match = MILESTONE_HEADING.match(title)
    if match is None or not match["name"]:
        return title
    return f"{match['label']}: {match['name']}"


class Atlas:
    """Every registered project with its plan and tasks, asked once per task for its place."""

    def __init__(
        self,
        *,
        projects: Sequence[Project],
        plans: Mapping[str, PlanState],
        tasks: Sequence[Task],
    ) -> None:
        self._projects = {project.slug: project for project in projects}
        self._plans = plans
        self._tasks = {
            project.slug: project_tasks(project=project, tasks=tasks) for project in projects
        }
        self._placed = {
            slug: placements_for(tasks=own, plan=self._plan(slug=slug))
            for slug, own in self._tasks.items()
        }

    def _plan(self, *, slug: str) -> PlanState:
        return self._plans.get(slug) or PlanState(project_slug=slug)

    def choices(self) -> tuple[PlanChoice, ...]:
        """What a note writer may file a task under."""
        return tuple(
            PlanChoice(
                slug=slug,
                name=project.name,
                milestones=self._unfinished(slug=slug),
            )
            for slug, project in self._projects.items()
        )

    def _unfinished(self, *, slug: str) -> tuple[tuple[str, str], ...]:
        """The milestones with work left, as (key, title): open work belongs to none other."""
        found = []
        for milestone in self._plan(slug=slug).milestones:
            done, total = self._progress(slug=slug, key=milestone.key)
            if not 0 < total <= done:
                found.append((milestone.key, milestone.title))
        return tuple(found)

    def _progress(self, *, slug: str, key: str) -> tuple[int, int]:
        """Done and all: the milestone's plan items, else the tasks filed under it."""
        items = [item for item in self._plan(slug=slug).items if item.milestone_key == key]
        if items:
            return sum(item.status is ItemStatus.DONE for item in items), len(items)
        placed = self._placed[slug]
        own = [task for task in self._tasks[slug] if placed[task.task_id].key == key]
        return sum(task.step == TASK_STEP_DONE for task in own), len(own)

    def place(self, *, task: Task, note: Note | None) -> Place:
        """The task's own filing, else the note's guess, marked as one."""
        is_filed = task.goal in self._projects
        slug = task.goal if is_filed else (note.project if note is not None else "")
        project = self._projects.get(slug)
        if project is None:
            return NOWHERE
        name = project.name if is_filed else GUESS_MARK + project.name
        key = self._placed[slug][task.task_id].key if task.task_id in self._placed[slug] else ""
        is_guess = not key
        if is_guess and note is not None and note.project == slug:
            key = "" if task.milestone == TASK_MILESTONE_NONE else note.milestone
        milestone = next((m for m in self._plan(slug=slug).milestones if m.key == key), None)
        if milestone is None:
            return Place(project=name)
        title = _milestone_title(milestone=milestone)
        done, total = self._progress(slug=slug, key=key)
        if is_guess and 0 < total <= done:
            return Place(project=name)
        mark = GUESS_MARK if is_guess and is_filed else ""
        return Place(project=name, milestone=mark + title, done=done, total=total)
