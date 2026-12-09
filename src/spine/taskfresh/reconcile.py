"""Decide, for one task, which empty fields to fill, which step to move to, and what disagrees.

Pure: given a task and what the registry and GitHub said, it returns a plan. It never
overwrites a non-empty field; a different value elsewhere becomes a Mismatch instead.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from ..constants import TASK_STEP_DONE, TASK_STEP_IN_REVIEW, TASK_STEP_WORKING
from ..task.model import Task
from .sources import (
    PullRequest,
    WorktreeEntry,
    normalize_path,
    parse_stamp,
    pr_number_from_value,
    ticket_from_branch,
    ticket_from_title,
)

SOURCE_REGISTRY = "worktree registry"
SOURCE_GITHUB = "GitHub"
SOURCE_BRANCH = "branch name"
SOURCE_PR_TITLE = "pull request title"
FIELD_PR = "pr"
FIELD_BRANCH = "branch"
FIELD_WORKTREE = "worktree"
FIELD_TICKET = "ticket"
FIELD_STEP = "step"
MERGED_BEFORE_CREATED = "merged before the task was created"


@dataclass(frozen=True, slots=True)
class Mismatch:
    """A task field that disagrees with the registry or GitHub, left as it was."""

    task_id: str
    field_name: str
    task_value: str
    other_value: str
    source: str

    def render(self) -> str:
        return (
            f"{self.task_id} {self.field_name}: task has `{self.task_value}`, "
            + f"{self.source} has `{self.other_value}`"
        )


@dataclass(frozen=True, slots=True)
class Observed:
    """What the sources said about one task. `pull_requests` is empty when GitHub was not
    asked or listed nothing."""

    registry_entry: WorktreeEntry | None = None
    pull_requests: tuple[PullRequest, ...] = ()


@dataclass(frozen=True, slots=True)
class TaskPlan:
    """Field changes and log events for one task, plus the disagreements found."""

    task_id: str
    fields: dict[str, str] = field(default_factory=dict)
    events: tuple[str, ...] = ()
    mismatches: tuple[Mismatch, ...] = ()

    @property
    def has_changes(self) -> bool:
        return bool(self.fields)


def match_registry(*, task: Task, entries: Sequence[WorktreeEntry]) -> WorktreeEntry | None:
    """The registry row for the task's worktree, else the first row on the task's branch."""
    worktree = normalize_path(value=task.worktree)
    if worktree:
        for entry in entries:
            if entry.path == worktree:
                return entry
    if task.branch:
        for entry in entries:
            if entry.branch == task.branch:
                return entry
    return None


def _merged_order(pull_request: PullRequest) -> str:
    return pull_request.merged_at


def choose_pull_request(
    *, candidates: Sequence[PullRequest], wanted_number: int | None
) -> PullRequest | None:
    """The wanted number when given; otherwise the open one, else the latest merged one."""
    if wanted_number is not None:
        return next((pr for pr in candidates if pr.number == wanted_number), None)
    open_ones = [pr for pr in candidates if pr.is_open]
    if open_ones:
        return open_ones[0]
    merged = sorted((pr for pr in candidates if pr.is_merged), key=_merged_order, reverse=True)
    if merged:
        return merged[0]
    return candidates[0] if candidates else None


def _is_same(*, field_name: str, current: str, proposed: str) -> bool:
    if field_name == FIELD_PR:
        current_number = pr_number_from_value(value=current)
        if current_number is not None:
            return current_number == pr_number_from_value(value=proposed)
    if field_name == FIELD_WORKTREE:
        return normalize_path(value=current) == normalize_path(value=proposed)
    return current == proposed


@dataclass
class _Draft:
    task: Task
    fields: dict[str, str] = field(default_factory=dict)
    events: list[str] = field(default_factory=list)
    mismatches: list[Mismatch] = field(default_factory=list)

    def value(self, *, field_name: str) -> str:
        return self.fields.get(field_name) or self.task.field(key=field_name)

    def propose(self, *, field_name: str, proposed: str, source: str) -> None:
        if not proposed:
            return
        current = self.value(field_name=field_name)
        if not current:
            self.fields[field_name] = proposed
            self.events.append(f"filled {field_name} from {source}")
        elif not _is_same(field_name=field_name, current=current, proposed=proposed):
            self.mismatch(field_name=field_name, current=current, other=proposed, source=source)

    def mismatch(self, *, field_name: str, current: str, other: str, source: str) -> None:
        self.mismatches.append(
            Mismatch(
                task_id=self.task.task_id,
                field_name=field_name,
                task_value=current,
                other_value=other,
                source=source,
            )
        )


def merged_before_created(*, task: Task, pull_request: PullRequest) -> bool:
    """True when the pull request merged before the task existed, so it is not the task's."""
    merged_at = parse_stamp(value=pull_request.merged_at)
    created_at = parse_stamp(value=task.created_at)
    if merged_at is None or created_at is None:
        return False
    return merged_at < created_at


def _pick_pull_request(*, draft: _Draft, observed: Observed) -> PullRequest | None:
    """Choose the task's pull request from GitHub's list. Record a mismatch, and choose none,
    when the named one is not listed or the chosen one merged before the task was created."""
    if not observed.pull_requests:
        return None
    entry = observed.registry_entry
    task_number = pr_number_from_value(value=draft.task.pr) if draft.task.pr else None
    registry_number = entry.pr_number if entry is not None else None
    wanted = task_number if task_number is not None else registry_number
    chosen = choose_pull_request(candidates=observed.pull_requests, wanted_number=wanted)
    if chosen is None:
        listed = ", ".join(pr.label for pr in observed.pull_requests)
        named_by = draft.task.pr if task_number is not None else f"#{registry_number}"
        draft.mismatch(field_name=FIELD_PR, current=named_by, other=listed, source=SOURCE_GITHUB)
    elif merged_before_created(task=draft.task, pull_request=chosen):
        draft.mismatch(
            field_name=FIELD_STEP,
            current=draft.task.step,
            other=f"{chosen.label} {MERGED_BEFORE_CREATED}",
            source=SOURCE_GITHUB,
        )
        return None
    return chosen


def _names_an_earlier_merge(*, task: Task, observed: Observed, number: int) -> bool:
    return any(
        pr.number == number and merged_before_created(task=task, pull_request=pr)
        for pr in observed.pull_requests
    )


def _plan_step(*, draft: _Draft, pull_request: PullRequest) -> None:
    step = draft.task.step
    if pull_request.is_merged:
        draft.fields[FIELD_STEP] = TASK_STEP_DONE
        draft.events.append(f"pull request {pull_request.label} merged; step {TASK_STEP_DONE}")
    elif pull_request.is_open and step == TASK_STEP_WORKING:
        draft.fields[FIELD_STEP] = TASK_STEP_IN_REVIEW
        draft.events.append(f"pull request {pull_request.label} open; step {TASK_STEP_IN_REVIEW}")
    elif not pull_request.is_open:
        draft.mismatch(
            field_name=FIELD_STEP,
            current=step,
            other=f"{pull_request.label} closed without merging",
            source=SOURCE_GITHUB,
        )


def plan_task(*, task: Task, observed: Observed) -> TaskPlan:
    """What to fill, what step to move to, and what disagrees, for one open task."""
    draft = _Draft(task=task)
    entry = observed.registry_entry
    if entry is not None:
        draft.propose(field_name=FIELD_WORKTREE, proposed=entry.path, source=SOURCE_REGISTRY)
        draft.propose(field_name=FIELD_BRANCH, proposed=entry.branch, source=SOURCE_REGISTRY)
    pull_request = _pick_pull_request(draft=draft, observed=observed)
    if pull_request is not None:
        draft.propose(
            field_name=FIELD_PR,
            proposed=pull_request.url or pull_request.label,
            source=SOURCE_GITHUB,
        )
    if (
        entry is not None
        and entry.pr_number is not None
        and not _names_an_earlier_merge(task=task, observed=observed, number=entry.pr_number)
    ):
        draft.propose(field_name=FIELD_PR, proposed=f"#{entry.pr_number}", source=SOURCE_REGISTRY)
    draft.propose(
        field_name=FIELD_TICKET,
        proposed=ticket_from_branch(branch=draft.value(field_name=FIELD_BRANCH)),
        source=SOURCE_BRANCH,
    )
    if pull_request is not None:
        draft.propose(
            field_name=FIELD_TICKET,
            proposed=ticket_from_title(title=pull_request.title),
            source=SOURCE_PR_TITLE,
        )
    if pull_request is not None and task.is_open:
        _plan_step(draft=draft, pull_request=pull_request)
    return TaskPlan(
        task_id=task.task_id,
        fields=draft.fields,
        events=tuple(draft.events),
        mismatches=tuple(draft.mismatches),
    )


def apply_plan(*, task: Task, plan: TaskPlan) -> Task:
    """The task with the plan's fields set and one log line naming every change."""
    if not plan.has_changes:
        return task
    changed = task.with_fields(fields=dict(plan.fields))
    return changed.with_log_entry(event="taskfresh: " + "; ".join(plan.events))
