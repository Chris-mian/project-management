"""The `_audit.md` file: mismatches, stale working tasks, open tasks unmoved for a week."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from ..constants import (
    TASK_STALE_AFTER_HOURS,
    TASK_STEP_WORKING,
    TASK_UNMOVED_AFTER_DAYS,
)
from ..task.model import Task
from .reconcile import Mismatch

AUDIT_TITLE = "# Task audit"
GENERATED_LINE_PREFIX = "Written by `spine taskfresh run` at "
NONE_LINE = "None."
SECONDS_PER_HOUR = 3600
HOURS_PER_DAY = 24


@dataclass(frozen=True, slots=True)
class AgedTask:
    """A task and how long ago it last changed."""

    task: Task
    age: timedelta

    def render(self) -> str:
        task = self.task
        return (
            f"{task.task_id} · {task.title} · step {task.step} · "
            + f"updated {task.updated_at} ({_describe_age(age=self.age)} ago)"
        )


def _describe_age(*, age: timedelta) -> str:
    hours = int(age.total_seconds() // SECONDS_PER_HOUR)
    if hours < HOURS_PER_DAY:
        return f"{hours} hours"
    return f"{hours // HOURS_PER_DAY} days"


def parse_stamp(*, value: str) -> datetime | None:
    """A task timestamp as an aware datetime; a naive one is read as local time."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.astimezone()


def _age(*, task: Task, now: datetime) -> timedelta | None:
    stamp = parse_stamp(value=task.updated_at) or parse_stamp(value=task.created_at)
    return now - stamp if stamp is not None else None


def _older_than(*, tasks: Sequence[Task], now: datetime, limit: timedelta) -> tuple[AgedTask, ...]:
    aged = ((task, _age(task=task, now=now)) for task in tasks)
    return tuple(
        AgedTask(task=task, age=age) for task, age in aged if age is not None and age > limit
    )


def stale_tasks(*, tasks: Sequence[Task], now: datetime) -> tuple[AgedTask, ...]:
    """Tasks at step working whose record has not changed for TASK_STALE_AFTER_HOURS."""
    working = [task for task in tasks if task.step == TASK_STEP_WORKING]
    return _older_than(tasks=working, now=now, limit=timedelta(hours=TASK_STALE_AFTER_HOURS))


def unmoved_tasks(*, tasks: Sequence[Task], now: datetime) -> tuple[AgedTask, ...]:
    """Open tasks whose record has not changed for TASK_UNMOVED_AFTER_DAYS."""
    open_ones = [task for task in tasks if task.is_open]
    return _older_than(tasks=open_ones, now=now, limit=timedelta(days=TASK_UNMOVED_AFTER_DAYS))


def _section(*, heading: str, lines: Sequence[str]) -> list[str]:
    body = [f"- {line}" for line in lines] if lines else [NONE_LINE]
    return [f"## {heading} ({len(lines)})", "", *body, ""]


def render_audit(
    *,
    generated_at: str,
    mismatches: Sequence[Mismatch],
    stale: Sequence[AgedTask],
    unmoved: Sequence[AgedTask],
    not_checked: Sequence[str],
) -> str:
    """The whole audit file. The second line is the only one that changes on every run."""
    lines = [AUDIT_TITLE, "", f"{GENERATED_LINE_PREFIX}{generated_at}. Rewritten every run.", ""]
    lines += _section(
        heading="Mismatches with GitHub or the worktree registry",
        lines=[mismatch.render() for mismatch in mismatches],
    )
    lines += _section(
        heading=f"Stale: working, record silent for over {TASK_STALE_AFTER_HOURS} hours",
        lines=[aged.render() for aged in stale],
    )
    lines += _section(
        heading=f"Open, no change for {TASK_UNMOVED_AFTER_DAYS} days",
        lines=[aged.render() for aged in unmoved],
    )
    lines += _section(heading="Not checked", lines=list(not_checked))
    return "\n".join(lines).rstrip("\n") + "\n"


def without_generated_line(*, text: str) -> str:
    """The audit text minus its timestamp line, to tell whether anything really changed."""
    return "\n".join(line for line in text.splitlines() if not line.startswith(GENERATED_LINE_PREFIX))
