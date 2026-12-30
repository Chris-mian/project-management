"""Board buttons: add, go, keep, discard, done, drop, reopen.

Each sets the same fields as the matching `spine task` verb; the log line says "from dashboard".
Go calls the store's own go change, so the two cannot drift.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from ..constants import (
    TASK_FIELD_MILESTONE,
    TASK_MILESTONE_NONE,
    TASK_SECTION_LOG,
    TASK_STEP_DONE,
    TASK_STEP_DROPPED,
    TASK_STEP_SAVED,
    TASK_STEP_SUGGESTED,
)
from ..task import _apply_go as store_apply_go
from ..task import back_to_saved
from ..task.decision_briefs import check_no_required_open
from ..task.messages import AUTHOR_YOU, add_message
from ..task.model import Task
from ..task.store import TaskStore
from ..taskrun.constants import (
    FIELD_CLAIM,
    FIELD_CLAIM_SEEN,
    FIELD_RUN,
    GO_BY_SESSION,
    RUN_BACKGROUND,
)
from .board import logged_done_at, parse_stamp
from .stalled import live_sessions, owner_session

DASHBOARD_GO_BY = "dashboard"
DASHBOARD_SOURCE = "dashboard"


CARD_CHANGED_MESSAGE = "the card changed, reload"


class WrongStepError(ValueError):
    """keep or discard on a task that is not a suggestion."""


class UnknownMilestoneError(ValueError):
    """A milestone key the task's project does not have in its plan."""


class CardChangedError(ValueError):
    """A dashboard Go for a card older than the one on file."""


def _check_unchanged(*, task: Task, seen_updated_at: str, seen_card: str) -> None:
    """Refuse when the file is newer than the row the page showed, or holds another card: a sync
    can bring one in under an older time. A page that sent neither is refused too."""
    seen = parse_stamp(text=seen_updated_at)
    on_file = parse_stamp(text=task.updated_at)
    is_newer = seen is None or on_file is None or on_file > seen
    if is_newer or seen_card != task.card_mark:
        raise CardChangedError(f"{task.task_id}: {CARD_CHANGED_MESSAGE}")


def apply_go(*, task: Task, by: str, seen_updated_at: str, seen_card: str) -> Task:
    """The store's go change, refused when the card changed after the page loaded."""
    _check_unchanged(task=task, seen_updated_at=seen_updated_at, seen_card=seen_card)
    return store_apply_go(task=task, by=by)


def _settler(
    *, step: str, clear_owner: bool, event: str, only_from: str | None = None
) -> Callable[[Task], Task]:
    def apply(task: Task) -> Task:
        if only_from is not None and task.step != only_from:
            raise WrongStepError(f"{task.task_id} is {task.step}, not {only_from}")
        if step == TASK_STEP_DONE:
            check_no_required_open(task=task, action="done")
        fields: dict[str, object] = {"step": step, "owner": ""} if clear_owner else {"step": step}
        fields.update(back_to_saved(step=step))
        return task.with_fields(fields=fields).with_log_entry(event=f"{event} from dashboard")

    return apply


# action name -> (step it moves to, clears owner, log event, only allowed from this step)
STATE_ACTIONS: dict[str, tuple[str, bool, str, str | None]] = {
    "done": (TASK_STEP_DONE, True, "done", None),
    "drop": (TASK_STEP_DROPPED, True, "dropped", None),
    "reopen": (TASK_STEP_SAVED, False, "reopened", None),
    "keep": (TASK_STEP_SAVED, False, "kept", TASK_STEP_SUGGESTED),
    "discard": (TASK_STEP_DROPPED, False, "discarded", TASK_STEP_SUGGESTED),
}


RESUME_TEXT = (
    "Resume: this stopped moving. Pick it up where it stopped, or ask me the one question "
    + "that blocks it."
)
RESUME_EVENT = "handed to the runner to resume, from dashboard"


def apply_resume(*, task: Task, seen_updated_at: str) -> Task:
    """Hand stalled approved work to the runner: release the session's claim, mark it a
    background run, and leave the owner's message the runner resumes on. Refused when the task
    changed since the page showed it (a session may have taken it up) or has no card."""
    if task.updated_at != seen_updated_at:
        raise CardChangedError(f"{task.task_id} changed since the page loaded; look again")
    if not task.is_open or not task.go_by or not task.has_card:
        raise WrongStepError(f"{task.task_id} needs a card and a go before the runner can resume it")
    if owner_session(task=task) in live_sessions(now=datetime.now().astimezone()):
        raise WrongStepError(f"{task.task_id}: its session is live again; leave it to that session")
    if task.go_by.startswith(GO_BY_SESSION):
        raise WrongStepError(f"{task.task_id}: its go was given inside a session; say go again")
    released = task.with_fields(
        fields={"owner": "", FIELD_RUN: RUN_BACKGROUND, FIELD_CLAIM_SEEN: task.field(key=FIELD_CLAIM)}
    )
    return add_message(task=released, author=AUTHOR_YOU, text=RESUME_TEXT).with_log_entry(
        event=RESUME_EVENT
    )


def resume_task(*, task_id: str, seen_updated_at: str, store: TaskStore | None = None) -> Task:
    """Apply `apply_resume` under the store's lock."""
    return (store or TaskStore()).edit(
        task_id=task_id,
        message=RESUME_EVENT,
        change=lambda task: apply_resume(task=task, seen_updated_at=seen_updated_at),
    )


def add_task(*, title: str, store: TaskStore | None = None) -> Task:
    """Capture a task typed into the board's add box; the push runs in the background."""
    return (store or TaskStore()).add(title=title, request=title, source=DASHBOARD_SOURCE)


def go_task(
    *, task_id: str, seen_updated_at: str, seen_card: str, store: TaskStore | None = None
) -> Task:
    """Record a go given on the dashboard for the card the page showed (its `updated_at` and
    `card_mark`).

    The check runs under the store's lock, so a write between the check and the go cannot slip
    in. `updated_at` is stamped to the second; the mark tells a card changed in that second.
    """
    return (store or TaskStore()).edit(
        task_id=task_id,
        message=f"go from {DASHBOARD_GO_BY}",
        change=lambda task: apply_go(
            task=task, by=DASHBOARD_GO_BY, seen_updated_at=seen_updated_at, seen_card=seen_card
        ),
    )


def change_state(*, task_id: str, action: str, store: TaskStore | None = None) -> Task:
    """Apply one of STATE_ACTIONS. Raises KeyError for an unknown action."""
    step, clear_owner, event, only_from = STATE_ACTIONS[action]
    return (store or TaskStore()).edit(
        task_id=task_id,
        message=f"{event} from dashboard",
        change=_settler(step=step, clear_owner=clear_owner, event=event, only_from=only_from),
    )


MilestoneKeys = Callable[[str], "tuple[str, ...] | None"]
NO_MILESTONE_EVENT = "kept out of every milestone"
BY_TICKET_EVENT = "milestone left to its ticket"
DONE_TIME_KEPT_EVENT = "done, time kept from its last change"


def _project_keys(goal: str) -> tuple[str, ...] | None:
    from .project import milestone_keys

    return milestone_keys(goal=goal)


def _check_in_plan(*, task: Task, milestone: str, keys_of: MilestoneKeys) -> None:
    """Refuse a key the plan of the task's project does not have."""
    known = keys_of(task.goal) if task.goal else None
    if known is None:
        raise UnknownMilestoneError(f"{task.task_id} is not filed under a registered project")
    if milestone not in known:
        listed = ", ".join(known) or "none"
        raise UnknownMilestoneError(
            f"{task.goal} has no milestone {milestone!r}; its plan has: {listed}"
        )


def _filing_event(*, milestone: str) -> str:
    if milestone == TASK_MILESTONE_NONE:
        return NO_MILESTONE_EVENT
    return f"filed under {milestone}" if milestone else BY_TICKET_EVENT


def keep_finish_time(*, task: Task) -> Task:
    """A finished task whose log never said when it was done gets that line now, stamped with
    its last change, so the edit that follows does not read as finishing it again."""
    if task.step != TASK_STEP_DONE or not task.updated_at:
        return task
    if logged_done_at(task=task) is not None:
        return task
    # Parsed and written back in one form, so a stamp with a space in it stays one token.
    finished = parse_stamp(text=task.updated_at)
    if finished is None:
        return task
    stamp = finished.isoformat()
    return task.with_line_appended(name=TASK_SECTION_LOG, line=f"- {stamp} {DONE_TIME_KEPT_EVENT}")


def _filer(*, milestone: str, keys_of: MilestoneKeys) -> Callable[[Task], Task]:
    def apply(task: Task) -> Task:
        if milestone not in ("", TASK_MILESTONE_NONE):
            _check_in_plan(task=task, milestone=milestone, keys_of=keys_of)
        kept = keep_finish_time(task=task)
        return kept.with_fields(fields={TASK_FIELD_MILESTONE: milestone}).with_log_entry(
            event=f"{_filing_event(milestone=milestone)} from dashboard"
        )

    return apply


def file_under(
    *,
    task_id: str,
    milestone: str,
    store: TaskStore | None = None,
    keys_of: MilestoneKeys = _project_keys,
) -> Task:
    """File a task under one milestone of its project's plan. `none` keeps it out of every
    milestone; an empty key leaves the choice to its ticket again.

    A key the plan does not have is refused, so a typo cannot hide a task from every milestone.
    """
    return (store or TaskStore()).edit(
        task_id=task_id,
        message=f"milestone {milestone or 'cleared'} from dashboard",
        change=_filer(milestone=milestone, keys_of=keys_of),
    )
