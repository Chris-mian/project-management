"""One project's tasks under the milestones of its plan."""

from __future__ import annotations

import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from ..constants import (
    TASK_CLOSED_STEPS,
    TASK_MILESTONE_NONE,
    TASK_STEP_DONE,
    TASK_STEP_DROPPED,
)
from ..model import Doc, Project
from ..plan.model import ItemStatus, Milestone, PlanState, WorkItem
from ..plan.tickets import tickets_in
from ..task.model import Task
from ..taskrun.autonomy import Autonomy
from .board import (
    BoardRow,
    ProjectSummary,
    _filed_under_registered_slug,
    _registered_projects,
    build_row,
    local_autonomy,
    summarize_project,
)

PLACED_EXPLICITLY = "explicit"
PLACED_BY_TICKET = "ticket"
KEPT_OUT = "kept_out"
NO_PLAN_PROBLEM = "no document states milestones for this project"
UNPINNED_PLAN_PROBLEM = (
    "the document spine reads the plan from names no milestone; pick one that does below"
)
PINNED_PLAN_MISSING = "the pinned plan document {plan_doc} was not found or names no milestone"
_PIN_LOCK = threading.Lock()


@dataclass(frozen=True, slots=True)
class Placement:
    """Which milestone a task belongs to, how that is known, or why it is not."""

    key: str = ""
    how: str = ""
    problem: str = ""

    def as_dict(self) -> dict[str, object]:
        return {"key": self.key, "how": self.how, "problem": self.problem}


@dataclass(frozen=True, slots=True)
class PlanCandidate:
    """A document that names milestones, which the project could pin as its plan."""

    plan_doc: str
    milestone_count: int
    item_count: int

    def as_dict(self) -> dict[str, object]:
        return {
            "plan_doc": self.plan_doc,
            "milestones": self.milestone_count,
            "items": self.item_count,
        }


@dataclass(frozen=True, slots=True)
class MilestoneGroup:
    """One milestone with the tasks placed under it and the plan items still open."""

    milestone: Milestone
    rows: tuple[BoardRow, ...]
    open_items: tuple[WorkItem, ...]
    is_current: bool = False
    # What the plan document itself records under this milestone: done items, all items.
    plan_done: int = 0
    plan_total: int = 0

    @property
    def done_count(self) -> int:
        return sum(1 for row in self.rows if row.step == TASK_STEP_DONE)

    def as_dict(self) -> dict[str, object]:
        return {
            **self.milestone.as_dict(),
            "is_current": self.is_current,
            "done": self.done_count,
            "total": len(self.rows),
            "plan_done": self.plan_done,
            "plan_total": self.plan_total,
            "tasks": [row.as_dict() for row in self.rows],
            "open_items": [item.as_dict() for item in self.open_items],
        }


@dataclass(frozen=True, slots=True)
class ProjectView:
    """A project page: its summary, its milestones in plan order, and the unplaced tasks."""

    summary: ProjectSummary
    plan_source: str
    milestones: tuple[MilestoneGroup, ...]
    unplaced: tuple[BoardRow, ...]
    placements: Mapping[str, Placement] = field(default_factory=dict)
    problems: tuple[str, ...] = ()
    # The pinned document's path, and the documents that could be pinned instead.
    plan_doc: str = ""
    candidates: tuple[PlanCandidate, ...] = ()

    def as_dict(self) -> dict[str, object]:
        return {
            **self.summary.as_dict(),
            "plan_doc": self.plan_doc,
            "candidates": [candidate.as_dict() for candidate in self.candidates],
            "plan_source": self.plan_source,
            "milestones": [group.as_dict() for group in self.milestones],
            "unplaced": [row.as_dict() for row in self.unplaced],
            "placements": {
                task_id: placement.as_dict() for task_id, placement in self.placements.items()
            },
            "problems": list(self.problems),
        }


def ticket_owners(*, plan: PlanState) -> dict[str, tuple[str, ...]]:
    """Per ticket id, the keys of the milestones whose items name it."""
    owners: dict[str, list[str]] = {}
    for item in plan.items:
        for ticket in item.tickets if item.milestone_key else ():
            keys = owners.setdefault(ticket, [])
            if item.milestone_key not in keys:
                keys.append(item.milestone_key)
    return {ticket: tuple(keys) for ticket, keys in owners.items()}


def place(*, task: Task, plan: PlanState, owners: Mapping[str, tuple[str, ...]]) -> Placement:
    """The task's own milestone field, else the one milestone its ticket sits under.

    A key the plan does not have, or a ticket under two milestones, places nothing and says
    why: a guess here would count the task toward the wrong milestone's progress.
    """
    if task.milestone == TASK_MILESTONE_NONE:
        return Placement(how=KEPT_OUT)
    if task.milestone:
        if any(milestone.key == task.milestone for milestone in plan.milestones):
            return Placement(key=task.milestone, how=PLACED_EXPLICITLY)
        return Placement(problem=f"milestone {task.milestone} is not in the plan")
    found = tuple(
        dict.fromkeys(
            key for ticket in tickets_in(text=task.ticket) for key in owners.get(ticket, ())
        )
    )
    if len(found) == 1:
        return Placement(key=found[0], how=PLACED_BY_TICKET)
    if found:
        return Placement(problem="its ticket is under " + " and ".join(found))
    return Placement()


def project_tasks(*, project: Project, tasks: Sequence[Task]) -> tuple[Task, ...]:
    """Every task filed under the project that was not dropped, whenever it finished."""
    return tuple(
        task for task in tasks if task.goal == project.slug and task.step != TASK_STEP_DROPPED
    )


def placements_for(*, tasks: Sequence[Task], plan: PlanState) -> dict[str, Placement]:
    """Where each of one project's tasks goes in its plan."""
    owners = ticket_owners(plan=plan)
    return {task.task_id: place(task=task, plan=plan, owners=owners) for task in tasks}


def _ordered(*, rows: Sequence[BoardRow]) -> tuple[BoardRow, ...]:
    """Waiting on Chris first, then open, then done; newest change first within each."""
    newest_first = sorted(rows, key=lambda row: row.updated_at, reverse=True)
    return tuple(
        sorted(newest_first, key=lambda row: (not row.waiting_on_you, row.step == TASK_STEP_DONE))
    )


def _open_items(*, plan: PlanState, key: str, tasks: Sequence[Task]) -> tuple[WorkItem, ...]:
    """The milestone's plan items not yet settled and not carried by any task's ticket."""
    carried = {ticket for task in tasks for ticket in tickets_in(text=task.ticket)}
    return tuple(
        item
        for item in plan.items
        if item.milestone_key == key
        and not item.status.is_settled
        and not carried.intersection(item.tickets)
    )


def _plan_counts(*, plan: PlanState, key: str) -> dict[str, int]:
    """How many items the plan document lists under a milestone, and how many are done."""
    listed = [item for item in plan.items if item.milestone_key == key]
    return {
        "plan_done": sum(1 for item in listed if item.status is ItemStatus.DONE),
        "plan_total": len(listed),
    }


def _current_key(*, plan: PlanState, rows_by_key: Mapping[str, Sequence[BoardRow]]) -> str:
    """The first milestone with a task still open, else the plan's own current milestone."""
    for milestone in plan.milestones:
        if any(row.step != TASK_STEP_DONE for row in rows_by_key.get(milestone.key, ())):
            return milestone.key
    current = plan.current_milestone
    return current.key if current is not None else ""


def _problems(
    *, project: Project, plan: PlanState, candidates: Sequence[PlanCandidate]
) -> tuple[str, ...]:
    if plan.milestones:
        return ()
    if project.plan_doc:
        return (PINNED_PLAN_MISSING.format(plan_doc=project.plan_doc),)
    return (UNPINNED_PLAN_PROBLEM if candidates else NO_PLAN_PROBLEM,)


def project_view(
    *,
    project: Project,
    tasks: Sequence[Task],
    plan: PlanState,
    now: datetime,
    candidates: Sequence[PlanCandidate] = (),
    autonomy: Autonomy | None = None,
) -> ProjectView:
    """The project page over `tasks`, the same set its done and open counts are taken from."""
    own = project_tasks(project=project, tasks=tasks)
    placed = placements_for(tasks=own, plan=plan)
    rows_by_key: dict[str, list[BoardRow]] = {}
    for task in own:
        row = build_row(
            task=task, now=now, project_area=project.area or "", autonomy=autonomy
        )
        rows_by_key.setdefault(placed[task.task_id].key, []).append(row)
    current = _current_key(plan=plan, rows_by_key=rows_by_key)
    groups = tuple(
        MilestoneGroup(
            milestone=milestone,
            rows=_ordered(rows=rows_by_key.get(milestone.key, ())),
            open_items=_open_items(plan=plan, key=milestone.key, tasks=own),
            is_current=milestone.key == current,
            **_plan_counts(plan=plan, key=milestone.key),
        )
        for milestone in plan.milestones
    )
    return ProjectView(
        summary=summarize_project(project=project, tasks=tasks, now=now),
        plan_source=plan.milestones[0].doc_id if plan.milestones else "",
        milestones=groups,
        unplaced=_ordered(rows=rows_by_key.get("", ())),
        placements=placed,
        problems=_problems(project=project, plan=plan, candidates=candidates),
        plan_doc=project.plan_doc or "",
        candidates=tuple(candidates),
    )


def _docs_of(*, project: Project) -> tuple[Doc, ...]:
    from ..index import load_corpus

    if not project.docs_dir.is_dir():
        return ()
    return tuple(load_corpus(docs_dir=project.docs_dir, project_slug=project.slug))


def _plan_in(*, project: Project, docs: tuple[Doc, ...]) -> PlanState:
    from ..plan import primary_plan

    return primary_plan(docs=docs, project_slug=project.slug, plan_path=project.plan_path)


def plan_of(*, project: Project) -> PlanState:
    """The project's plan as its documents state it now; empty when it has no documents."""
    return _plan_in(project=project, docs=_docs_of(project=project))


def plan_candidates(*, project: Project, docs: tuple[Doc, ...]) -> tuple[PlanCandidate, ...]:
    """Every document that names a milestone, most milestones first, as a path to pin."""
    from ..plan import project_plans

    found = [
        PlanCandidate(
            plan_doc=_under_docs_dir(project=project, doc=doc),
            milestone_count=len(state.milestones),
            item_count=len(state.items),
        )
        for doc, state in project_plans(docs=docs)
        if state.milestones
    ]
    return tuple(sorted(found, key=lambda candidate: -candidate.milestone_count))


def _under_docs_dir(*, project: Project, doc: Doc) -> str:
    """The document's path below the project's docs dir, else its file name."""
    try:
        return doc.path.resolve().relative_to(project.docs_dir.resolve()).as_posix()
    except ValueError:
        return doc.path.name


def _all_tasks(*, projects: Sequence[Project]) -> tuple[Task, ...]:
    """Every task on file, with a goal that names a project by its name read as its slug."""
    from ..task.store import TaskStore

    return tuple(
        _filed_under_registered_slug(task=task, projects=projects) for task in TaskStore().all()
    )


def load_project_view(*, slug: str, now: datetime | None = None) -> ProjectView | None:
    """The page for one registered project, or None when no project has that slug."""
    projects, _ = _registered_projects()
    project = next((known for known in projects if known.slug == slug), None)
    if project is None:
        return None
    docs = _docs_of(project=project)
    return project_view(
        project=project,
        tasks=_all_tasks(projects=projects),
        plan=_plan_in(project=project, docs=docs),
        now=now or datetime.now().astimezone(),
        candidates=plan_candidates(project=project, docs=docs),
        autonomy=local_autonomy(),
    )


def open_task_milestones(
    *, projects: Sequence[Project], tasks: Sequence[Task], plans: Mapping[str, PlanState]
) -> dict[str, dict[str, str]]:
    """Per open task that has a milestone: its key, its title and how it was placed."""
    found: dict[str, dict[str, str]] = {}
    for project in projects:
        plan = plans.get(project.slug)
        own = [
            task
            for task in project_tasks(project=project, tasks=tasks)
            if task.step not in TASK_CLOSED_STEPS
        ]
        if plan is None or not own:
            continue
        titles = {milestone.key: milestone.title for milestone in plan.milestones}
        for task_id, placement in placements_for(tasks=own, plan=plan).items():
            if placement.key:
                found[task_id] = {
                    "key": placement.key,
                    "title": titles[placement.key],
                    "how": placement.how,
                }
    return found


def load_open_task_milestones() -> dict[str, dict[str, str]]:
    """`open_task_milestones` over the registry and the tasks dir, reading each plan once."""
    projects, _ = _registered_projects()
    tasks = _all_tasks(projects=projects)
    with_open = {task.goal for task in tasks if task.step not in TASK_CLOSED_STEPS}
    plans = {
        project.slug: plan_of(project=project) for project in projects if project.slug in with_open
    }
    return open_task_milestones(projects=projects, tasks=tasks, plans=plans)


def _project_named(*, goal: str, projects: Sequence[Project]) -> Project | None:
    """The registered project a task's goal names: by slug, else by name, as the page reads it."""
    wanted = goal.casefold()
    by_slug = next((known for known in projects if known.slug == goal), None)
    return by_slug or next((known for known in projects if known.name.casefold() == wanted), None)


def milestone_keys(*, goal: str) -> tuple[str, ...] | None:
    """The milestone keys in the plan of the project a goal names, or None when it names none."""
    projects, _ = _registered_projects()
    project = _project_named(goal=goal, projects=projects)
    if project is None:
        return None
    return tuple(milestone.key for milestone in plan_of(project=project).milestones)


def pin_plan_doc(*, slug: str, plan_doc: str) -> Project | None:
    """Pin the document a project's milestones come from; "" goes back to the richest one.

    Returns None when the project is not registered. A document that names no milestone is
    refused, so a pin never empties the project page.
    """
    from dataclasses import replace

    from ..registry.store import TomlProjectRegistry

    # The registry file is rewritten whole, so two pins at once must not read the same copy.
    with _PIN_LOCK:
        registry = TomlProjectRegistry()
        project = registry.get(slug)
        if project is None:
            return None
        _check_pin(project=project, plan_doc=plan_doc)

        def pin(current: Project) -> Project:
            # Checked again on the entry as written: its docs may have moved since the read.
            _check_pin(project=current, plan_doc=plan_doc)
            return replace(current, plan_doc=plan_doc or None)

        # Only the pin changes, on the entry as it stands when written: a project removed or
        # edited since it was read is neither brought back nor rolled back.
        return registry.update_project(slug=slug, change=pin)


def _check_pin(*, project: Project, plan_doc: str) -> None:
    """Refuse a document the project's corpus does not offer as a plan."""
    offered = plan_candidates(project=project, docs=_docs_of(project=project))
    if plan_doc and all(candidate.plan_doc != plan_doc for candidate in offered):
        raise UnknownPlanDocError(f"{plan_doc} names no milestone in {project.slug}")


class UnknownPlanDocError(ValueError):
    """A plan document that is not in the project's corpus or names no milestone."""
