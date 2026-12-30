"""The morning briefing: per project, what stalled, what waits on Chris, what moved, what is next.

One message a morning. Other modules add lines through ``BRIEFING_EXTRA_SOURCES``; the sender
calls ``morning_briefing`` and sends nothing when it returns "".
"""

from __future__ import annotations

import importlib
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from ..constants import (
    BRIEFING_EXTRA_SOURCES,
    BRIEFING_LINE_CHARS,
    BRIEFING_NO_PROJECT,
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
from ..task.model import Task
from ..taskboard.board import finished_at, parse_stamp, waits_on_you
from ..taskboard.project import project_view

LOG_STEP = re.compile(r"^- (\S+) step ([a-z_]+)\s*$")
ELLIPSIS = "…"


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


def _last_step_since(*, task: Task, since: datetime) -> str:
    """The last `step <name>` the task's log records after `since`; "" when none."""
    for line in reversed(task.section(name=TASK_SECTION_LOG).splitlines()):
        match = LOG_STEP.match(line.strip())
        stamp = parse_stamp(text=match.group(1)) if match is not None else None
        if stamp is not None:
            return match.group(2) if stamp >= since else ""
    return ""


def moved_line(*, task: Task, since: datetime) -> str:
    """What the task did since `since`, in a few words; "" when it did nothing to report."""
    if task.step == TASK_STEP_DONE:
        done = finished_at(task=task)
        return f"{task.task_id} finished: {task.title}" if done and done >= since else ""
    if task.step in TASK_CLOSED_STEPS:
        return ""
    step = _last_step_since(task=task, since=since)
    return f"{task.task_id} now {step.replace('_', ' ')}: {task.title}" if step else ""


def waits_line(*, task: Task) -> str:
    """The task's first open question, else its title, as one line."""
    question = next((text for answered, text in task.questions() if not answered), "")
    return f"{task.task_id}: {question or task.title}"


def next_lines(*, project: Project, tasks: Sequence[Task], plan: PlanState, now: datetime):
    """The current milestone's next open tasks, else its next open plan items."""
    view = project_view(project=project, tasks=tasks, plan=plan, now=now)
    current = next((group for group in view.milestones if group.is_current), None)
    if current is None:
        return ()
    label = current.milestone.key
    rows = [row for row in current.rows if row.step not in TASK_CLOSED_STEPS]
    texts = [f"{label} · {row.task_id} {row.title}" for row in rows]
    texts += [f"{label} · {item.title}" for item in current.open_items]
    return tuple(texts[: BRIEFING_SECTION_CAPS[BRIEFING_SECTION_NEXT]])


def _project_lines(
    *, project: Project, tasks: Sequence[Task], plan: PlanState, now: datetime, with_waits: bool
) -> list[BriefingLine]:
    since = now - timedelta(hours=BRIEFING_WINDOW_HOURS)
    own = [task for task in tasks if task.goal == project.slug]
    lines: list[BriefingLine] = []
    if with_waits:
        lines += [
            BriefingLine(
                project_slug=project.slug,
                section=BRIEFING_SECTION_WAITS,
                text=waits_line(task=task),
            )
            for task in own
            if task.is_open and waits_on_you(task=task, now=now)
        ]
    moved = (moved_line(task=task, since=since) for task in own)
    lines += [
        BriefingLine(project_slug=project.slug, section=BRIEFING_SECTION_MOVED, text=text)
        for text in moved
        if text
    ]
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
    """The briefing's own lines for every registered project."""
    lines: list[BriefingLine] = []
    for project in projects:
        plan = plans.get(project.slug) or PlanState(project_slug=project.slug)
        lines += _project_lines(
            project=project, tasks=tasks, plan=plan, now=now, with_waits=with_waits
        )
    return lines


def _as_line(*, item: object) -> BriefingLine | None:
    section = str(getattr(item, "section", ""))
    text = str(getattr(item, "text", "")).strip()
    if section not in BRIEFING_SECTIONS or not text:
        return None
    return BriefingLine(
        project_slug=str(getattr(item, "project_slug", "") or ""), section=section, text=text
    )


def _run_source(*, source: str, now: datetime) -> tuple[object, ...] | None:
    """The source's items; None when its module is not there."""
    module_name, _, function_name = source.partition(":")
    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError as error:
        if error.name and module_name.startswith(error.name):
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
        except Exception as error:  # noqa: BLE001 - one broken source must not cost the briefing
            text = f"{source} could not be read: {error}"
            lines.append(BriefingLine(project_slug="", section=BRIEFING_SECTION_STALLED, text=text))
            continue
        if items is None:
            continue
        has_run = True
        lines += [line for line in (_as_line(item=item) for item in items) if line is not None]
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
) -> str:
    """The briefing over these projects and tasks, with other modules' lines added."""
    added, has_run = extra_lines(now=now, sources=sources)
    lines = own_lines(
        projects=projects, tasks=tasks, plans=plans, now=now, with_waits=not has_run
    )
    return render_briefing(lines=[*added, *lines], projects=projects)


def morning_briefing(*, now: datetime) -> str:
    """The morning briefing over the registry and the task files on this machine."""
    from ..taskboard.board import _registered_projects
    from ..taskboard.project import _all_tasks, plan_of

    projects, _ = _registered_projects()
    tasks = _all_tasks(projects=projects)
    plans = {project.slug: plan_of(project=project) for project in projects}
    return build_briefing(projects=projects, tasks=tasks, plans=plans, now=now)
