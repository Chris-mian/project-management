"""The morning briefing: per project, what stalled, what waits on Chris, what moved, what is next.

One message a morning. Other modules add lines through ``BRIEFING_EXTRA_SOURCES``; the sender
calls ``morning_briefing`` and sends nothing when it returns "".
"""

from __future__ import annotations

import importlib
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from ..constants import (
    BRIEFING_EXTRA_SOURCES,
    BRIEFING_LINE_CHARS,
    BRIEFING_NO_PROJECT,
    BRIEFING_PROBLEMS_TITLE,
    BRIEFING_SECTION_CAPS,
    BRIEFING_SECTION_LABELS,
    BRIEFING_SECTION_MOVED,
    BRIEFING_SECTION_NEXT,
    BRIEFING_SECTION_STALLED,
    BRIEFING_SECTION_WAITS,
    BRIEFING_SECTIONS,
    BRIEFING_WINDOW_HOURS,
    TASK_CLOSED_STEPS,
    TASK_SECTION_LOG,
    TASK_STEP_DONE,
)
from ..model import Project
from ..plan.model import PlanState
from ..task.decision_briefs import open_briefs
from ..task.model import Task
from ..taskboard.board import finished_at, parse_stamp, waits_on_you
from ..taskboard.project import project_view

# A step change as the task writers log it: `step X` alone or as the last clause of an event
# ("taskfresh: ...; step in_review"), a drop ("dropped", "dropped from dashboard"), or a go.
LOG_STEP = re.compile(
    r"^- (\S+) (?:(?:.*; )?step (?P<step>[a-z_]+)|(?P<dropped>dropped)(?: from \S+)?"
    r"|(?P<go>go) from \S+)\s*$"
)
ELLIPSIS = "…"
# What a `go from <who>` entry reads as; distinct from a logged `step go`.
GO_EVENT = "<go given>"


@dataclass(frozen=True, slots=True)
class BriefingLine:
    """One line of the briefing, filed under a project and a section."""

    project_slug: str
    section: str
    text: str


ExtraSource = Callable[..., Sequence[object]]


def _clip(*, text: str) -> str:
    flat = " ".join(text.split())
    if len(flat) <= BRIEFING_LINE_CHARS:
        return flat
    return flat[: BRIEFING_LINE_CHARS - 1].rstrip() + ELLIPSIS


def _within(*, stamp: datetime | None, since: datetime, now: datetime) -> bool:
    return stamp is not None and since <= stamp <= now


def _last_step_since(*, task: Task, since: datetime, now: datetime) -> str:
    """The last `step <name>` the task's log records, when it falls in the window; else ""."""
    for line in reversed(task.section(name=TASK_SECTION_LOG).splitlines()):
        match = LOG_STEP.match(line.strip())
        stamp = parse_stamp(text=match.group(1)) if match is not None else None
        if stamp is not None:
            step = match.group("step") or match.group("dropped") or (GO_EVENT if match.group("go") else "")
            return step if _within(stamp=stamp, since=since, now=now) else ""
    return ""


def moved_line(*, task: Task, since: datetime, now: datetime) -> str:
    """What the task did between `since` and `now`, in a few words; "" when nothing."""
    if task.step == TASK_STEP_DONE:
        is_recent = _within(stamp=finished_at(task=task), since=since, now=now)
        return f"{task.task_id} finished: {task.title}" if is_recent else ""
    step = _last_step_since(task=task, since=since, now=now)
    if step == GO_EVENT:
        return f"{task.task_id} go given: {task.title}"
    return f"{task.task_id} now {step.replace('_', ' ')}: {task.title}" if step else ""


def waits_line(*, task: Task) -> str:
    """The task's first open question as the board shows it, else its title."""
    question = next((brief.question for brief in open_briefs(task=task)), "")
    return f"{task.task_id}: {question or task.title}"


def next_lines(*, project: Project, tasks: Sequence[Task], plan: PlanState, now: datetime):
    """The current milestone's open tasks, then its open plan items; the renderer caps them."""
    view = project_view(project=project, tasks=tasks, plan=plan, now=now)
    current = next((group for group in view.milestones if group.is_current), None)
    if current is None:
        return ()
    label = current.milestone.key
    rows = [row for row in current.rows if row.step not in TASK_CLOSED_STEPS]
    texts = [f"{label} · {row.task_id} {row.title}" for row in rows]
    texts += [f"{label} · {item.title}" for item in current.open_items]
    return tuple(texts)


def _task_lines(
    *, slug: str, own: Sequence[Task], now: datetime, with_waits: bool
) -> list[BriefingLine]:
    """The waits and moved lines for one project's tasks, or the tasks filed under none."""
    since = now.astimezone(UTC) - timedelta(hours=BRIEFING_WINDOW_HOURS)
    lines: list[BriefingLine] = []
    if with_waits:
        lines += [
            BriefingLine(
                project_slug=slug, section=BRIEFING_SECTION_WAITS, text=waits_line(task=task)
            )
            for task in own
            if task.is_open and waits_on_you(task=task, now=now)
        ]
    moved = (moved_line(task=task, since=since, now=now) for task in own)
    lines += [
        BriefingLine(project_slug=slug, section=BRIEFING_SECTION_MOVED, text=text)
        for text in moved
        if text
    ]
    return lines


def _project_lines(
    *, project: Project, tasks: Sequence[Task], plan: PlanState, now: datetime, with_waits: bool
) -> list[BriefingLine]:
    own = [task for task in tasks if task.goal == project.slug]
    lines = _task_lines(slug=project.slug, own=own, now=now, with_waits=with_waits)
    lines += [
        BriefingLine(project_slug=project.slug, section=BRIEFING_SECTION_NEXT, text=text)
        for text in next_lines(project=project, tasks=tasks, plan=plan, now=now)
    ]
    return lines


def own_lines(
    *,
    projects: Sequence[Project],
    tasks: Sequence[Task],
    plans: Mapping[str, PlanState],
    now: datetime,
    with_waits: bool,
) -> list[BriefingLine]:
    """The briefing's own lines for every registered project, then for tasks filed under none."""
    lines: list[BriefingLine] = []
    for project in projects:
        plan = plans.get(project.slug) or PlanState(project_slug=project.slug)
        lines += _project_lines(
            project=project, tasks=tasks, plan=plan, now=now, with_waits=with_waits
        )
    slugs = {project.slug for project in projects}
    unfiled = [task for task in tasks if task.goal not in slugs]
    return lines + _task_lines(slug="", own=unfiled, now=now, with_waits=with_waits)


def _as_line(*, item: object) -> BriefingLine | None:
    """One source item as a line; a missing attribute raises, so the source is named."""
    section = str(item.section)
    text = str(item.text).strip()
    if section not in BRIEFING_SECTIONS or not text:
        return None
    return BriefingLine(project_slug=str(item.project_slug or ""), section=section, text=text)


def _run_source(*, source: str, now: datetime) -> tuple[object, ...] | None:
    """The source's items; None when its module is not there."""
    module_name, _, function_name = source.partition(":")
    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError as error:
        missing = error.name or ""
        if missing == module_name or module_name.startswith(f"{missing}."):
            return None
        raise
    function: ExtraSource = getattr(module, function_name)
    return tuple(function(now=now))


def extra_lines(*, now: datetime, sources: Sequence[str] = BRIEFING_EXTRA_SOURCES):
    """Lines from other modules, and whether any ran; a failing one is named, not fatal."""
    lines: list[BriefingLine] = []
    has_run = False
    for source in sources:
        try:
            items = _run_source(source=source, now=now)
            read = [] if items is None else [_as_line(item=item) for item in items]
        except Exception as error:  # noqa: BLE001 - one broken source must not cost the briefing
            text = f"{source} could not be read: {error}"
            lines.append(BriefingLine(project_slug="", section=BRIEFING_SECTION_STALLED, text=text))
            continue
        if items is None:
            continue
        has_run = True
        lines += [line for line in read if line is not None]
    return lines, has_run


def _section_lines(*, section: str, lines: Sequence[BriefingLine]) -> list[str]:
    texts = [line.text for line in lines if line.section == section]
    cap = BRIEFING_SECTION_CAPS[section]
    label = BRIEFING_SECTION_LABELS[section]
    shown = [f"- {label}: {_clip(text=text)}" for text in texts[:cap]]
    hidden = len(texts) - cap
    return shown + ([f"- {label}: {hidden} more on the board"] if hidden > 0 else [])


def _project_block(*, title: str, lines: Sequence[BriefingLine]) -> str:
    body = [
        text
        for section in BRIEFING_SECTIONS
        for text in _section_lines(section=section, lines=lines)
    ]
    return "\n".join((title, *body))


def render_briefing(*, lines: Sequence[BriefingLine], projects: Sequence[Project]) -> str:
    """The briefing text, one block per project in registry order; "" when there is nothing."""
    names = {project.slug: project.name for project in projects}
    order = [project.slug for project in projects]
    by_slug: dict[str, list[BriefingLine]] = {}
    for line in lines:
        by_slug.setdefault(line.project_slug, []).append(line)
    slugs = [slug for slug in order if slug in by_slug]
    slugs += sorted(slug for slug in by_slug if slug not in order)
    blocks = [
        _project_block(
            title=names.get(slug) or slug or BRIEFING_NO_PROJECT, lines=by_slug[slug]
        )
        for slug in slugs
    ]
    return "\n\n".join(blocks)


def build_briefing(
    *,
    projects: Sequence[Project],
    tasks: Sequence[Task],
    plans: Mapping[str, PlanState],
    now: datetime,
    sources: Sequence[str] = BRIEFING_EXTRA_SOURCES,
    problems: Sequence[str] = (),
) -> str:
    """The briefing over these projects and tasks, with other modules' lines added; what could
    not be read comes first, so a broken read never looks like a quiet morning."""
    added, has_run = extra_lines(now=now, sources=sources)
    slugs = {project.slug for project in projects}
    added = [
        line if line.project_slug in slugs else replace(line, project_slug="") for line in added
    ]
    lines = own_lines(
        projects=projects, tasks=tasks, plans=plans, now=now, with_waits=not has_run
    )
    body = render_briefing(lines=[*added, *lines], projects=projects)
    if not problems:
        return body
    block = "\n".join((BRIEFING_PROBLEMS_TITLE, *(f"- {_clip(text=text)}" for text in problems)))
    return "\n\n".join(part for part in (block, body) if part)


def _plans_of(*, projects: Sequence[Project]) -> tuple[dict[str, PlanState], list[str]]:
    """Each project's plan; a project whose documents do not read is named, not fatal."""
    from ..taskboard.project import plan_of

    plans: dict[str, PlanState] = {}
    problems: list[str] = []
    for project in projects:
        try:
            plans[project.slug] = plan_of(project=project)
        except Exception as error:  # noqa: BLE001 - one project must not cost the briefing
            problems.append(f"{project.name}: its plan could not be read: {error}")
    return plans, problems


def _registry_projects() -> tuple[tuple[Project, ...], list[str]]:
    """The registered projects and what kept the registry from being read."""
    from ..paths import registry_path
    from ..taskboard.board import _registered_projects

    try:
        registry_path().stat()
    except FileNotFoundError:
        pass
    except OSError as error:
        return (), [f"the project registry: {error}"]
    try:
        projects, problems = _registered_projects()
    except Exception as error:  # noqa: BLE001 - a broken registry is reported, not fatal
        return (), [f"the project registry: {error}"]
    return projects, [f"the project registry: {text}" for text in problems]


def _tasks_of(*, projects: Sequence[Project]) -> tuple[tuple[Task, ...], list[str]]:
    """Every task on file, filed under its project's slug, and the files that did not read."""
    from ..task.store import TaskStore
    from ..taskboard.board import _filed_under_registered_slug

    store = TaskStore()
    tasks = tuple(
        _filed_under_registered_slug(task=task, projects=projects) for task in store.all()
    )
    return tasks, [f"task file: {problem}" for problem in store.problems()]


def _pin_problems(*, projects: Sequence[Project], plans: Mapping[str, PlanState]) -> list[str]:
    """Projects whose pinned plan gave no milestones, or whose folder exists but does not read."""
    problems: list[str] = []
    for project in projects:
        try:
            project.docs_dir.stat()
        except FileNotFoundError:
            if project.plan_doc:
                problems.append(f"{project.name}: its pinned plan {project.plan_doc} is missing")
            continue
        except OSError as error:
            problems.append(f"{project.name}: its documents could not be read: {error}")
            continue
        plan = plans.get(project.slug)
        if project.plan_doc and plan is not None and not plan.milestones:
            problems.append(f"{project.name}: its pinned plan {project.plan_doc} names no milestone")
    return problems


def morning_briefing(*, now: datetime) -> str:
    """The morning briefing over the registry and the task files on this machine."""
    projects, problems = _registry_projects()
    tasks, task_problems = _tasks_of(projects=projects)
    plans, plan_problems = _plans_of(projects=projects)
    return build_briefing(
        projects=projects,
        tasks=tasks,
        plans=plans,
        now=now,
        problems=[
            *problems,
            *task_problems,
            *plan_problems,
            *_pin_problems(projects=projects, plans=plans),
        ],
    )
