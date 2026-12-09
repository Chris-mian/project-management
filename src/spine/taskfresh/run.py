"""One taskfresh pass over every open task, then the audit file."""

from __future__ import annotations

import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ..constants import TASK_AUDIT_FILE_NAME
from ..task.model import InvalidTaskValueError, Task, TaskParseError, now_stamp
from ..task.store import TaskLockTimeoutError, TaskNotFoundError, TaskStore
from ..task.sync import sync
from .audit import (
    AgedTask,
    render_audit,
    stale_tasks,
    unmoved_tasks,
    without_generated_line,
)
from .reconcile import (
    FIELD_WORKTREE,
    SOURCE_REGISTRY,
    Mismatch,
    Observed,
    TaskPlan,
    apply_plan,
    match_registry,
    plan_task,
)
from .sources import (
    GhRunner,
    GitHubLookupError,
    PullRequest,
    WorktreeEntry,
    gh_directory,
    is_pull_request_url,
    load_worktree_registry,
    pull_request_by_url,
    pull_requests_for_branch,
)

LOG_PREFIX = "taskfresh: "
NO_REGISTRY_ENTRY = "no entry"
AUDIT_TEMP_SUFFIX = ".tmp"

LogLine = Callable[[str], None]


@dataclass(frozen=True, slots=True)
class FreshReport:
    """What one pass found and did."""

    plans: tuple[TaskPlan, ...]
    mismatches: tuple[Mismatch, ...]
    stale: tuple[AgedTask, ...]
    unmoved: tuple[AgedTask, ...]
    not_checked: tuple[str, ...]
    audit_text: str
    audit_path: Path
    is_audit_written: bool

    @property
    def changed(self) -> tuple[TaskPlan, ...]:
        return tuple(plan for plan in self.plans if plan.has_changes)


def _ask_github(
    *, task: Task, entry: WorktreeEntry | None, runner: GhRunner
) -> tuple[tuple[PullRequest, ...], str | None]:
    """GitHub's pull requests for the task, and a note when GitHub could not be asked."""
    branch = task.branch or (entry.branch if entry is not None else "")
    worktree = task.worktree or (entry.path if entry is not None else "")
    directory = gh_directory(worktree=worktree)
    if branch and directory is not None:
        return pull_requests_for_branch(branch=branch, cwd=directory, runner=runner), None
    if is_pull_request_url(value=task.pr):
        return (pull_request_by_url(url=task.pr, runner=runner),), None
    if branch:
        return (), f"{task.task_id}: no checkout on disk for branch {branch}; GitHub not asked"
    return (), None


def _registry_gap(*, task: Task, entry: WorktreeEntry | None, has_registry: bool) -> Mismatch | None:
    if entry is not None or not task.worktree or not has_registry:
        return None
    return Mismatch(
        task_id=task.task_id,
        field_name=FIELD_WORKTREE,
        task_value=task.worktree,
        other_value=NO_REGISTRY_ENTRY,
        source=SOURCE_REGISTRY,
    )


def _write_plan(*, store: TaskStore, plan: TaskPlan, observed: Observed, log: LogLine) -> bool:
    """Apply the plan under the store lock, re-planned against the task as it is on disk."""
    try:
        store.edit(
            task_id=plan.task_id,
            message="taskfresh " + ", ".join(sorted(plan.fields)),
            change=lambda current: apply_plan(
                task=current, plan=plan_task(task=current, observed=observed)
            ),
        )
    except (TaskNotFoundError, TaskParseError, TaskLockTimeoutError, InvalidTaskValueError) as failure:
        log(f"{LOG_PREFIX}{plan.task_id}: not written ({failure})")
        return False
    return True


def _write_audit(*, path: Path, text: str) -> bool:
    """Write the audit atomically and commit it; skip when only the timestamp would change."""
    if path.is_file():
        previous = path.read_text(encoding="utf-8")
        if without_generated_line(text=previous) == without_generated_line(text=text):
            return False
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}{AUDIT_TEMP_SUFFIX}")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)
    sync(paths=(path,), message="taskfresh: audit", wait_seconds=0)
    return True


def _check_task(
    *,
    task: Task,
    entries: Sequence[WorktreeEntry],
    has_registry: bool,
    runner: GhRunner,
    log: LogLine,
) -> tuple[TaskPlan, Observed, list[str]]:
    entry = match_registry(task=task, entries=entries)
    notes: list[str] = []
    try:
        pull_requests, note = _ask_github(task=task, entry=entry, runner=runner)
    except GitHubLookupError as failure:
        pull_requests, note = (), f"{task.task_id}: {failure}; GitHub skipped for this task"
        log(f"{LOG_PREFIX}{note}")
    if note is not None:
        notes.append(note)
    observed = Observed(registry_entry=entry, pull_requests=pull_requests)
    plan = plan_task(task=task, observed=observed)
    gap = _registry_gap(task=task, entry=entry, has_registry=has_registry)
    if gap is not None:
        plan = TaskPlan(
            task_id=plan.task_id,
            fields=plan.fields,
            events=plan.events,
            mismatches=(*plan.mismatches, gap),
        )
    return plan, observed, notes


def run_fresh(
    *,
    store: TaskStore,
    registry_path: Path,
    runner: GhRunner,
    now: datetime,
    is_dry_run: bool,
    log: LogLine,
) -> FreshReport:
    """Fill and advance every open task from the registry and GitHub, then write the audit."""
    entries, registry_problem = load_worktree_registry(path=registry_path)
    not_checked: list[str] = [registry_problem] if registry_problem else []
    if registry_problem:
        log(f"{LOG_PREFIX}{registry_problem}")
    not_checked += [str(problem) for problem in store.problems()]
    open_tasks = store.open_tasks()
    plans: list[TaskPlan] = []
    for task in open_tasks:
        plan, observed, notes = _check_task(
            task=task,
            entries=entries,
            has_registry=registry_problem is None,
            runner=runner,
            log=log,
        )
        not_checked += notes
        plans.append(plan)
        if plan.has_changes and not is_dry_run:
            _write_plan(store=store, plan=plan, observed=observed, log=log)
    mismatches = tuple(mismatch for plan in plans for mismatch in plan.mismatches)
    audited_tasks = open_tasks if is_dry_run else store.open_tasks()
    stale = stale_tasks(tasks=audited_tasks, now=now)
    unmoved = unmoved_tasks(tasks=audited_tasks, now=now)
    audit_text = render_audit(
        generated_at=now_stamp(),
        mismatches=mismatches,
        stale=stale,
        unmoved=unmoved,
        not_checked=not_checked,
    )
    audit_path = store.tasks_dir / TASK_AUDIT_FILE_NAME
    is_written = False if is_dry_run else _write_audit(path=audit_path, text=audit_text)
    return FreshReport(
        plans=tuple(plans),
        mismatches=mismatches,
        stale=stale,
        unmoved=unmoved,
        not_checked=tuple(not_checked),
        audit_text=audit_text,
        audit_path=audit_path,
        is_audit_written=is_written,
    )
