"""Board buttons: add, go, keep, discard, done, drop, reopen.

Each sets the same fields as the matching `spine task` verb; the log line says "from dashboard".
"""

from __future__ import annotations

from collections.abc import Callable

from ..constants import (
    TASK_PRE_GO_STEPS,
    TASK_STEP_DONE,
    TASK_STEP_DROPPED,
    TASK_STEP_GO,
    TASK_STEP_SAVED,
    TASK_STEP_SUGGESTED,
)
from ..task.model import Task, now_stamp
from ..task.store import TaskStore

DASHBOARD_GO_BY = "dashboard"
DASHBOARD_SOURCE = "dashboard"


class WrongStepError(ValueError):
    """keep or discard on a task that is not a suggestion."""


def apply_go(*, task: Task, by: str) -> Task:
    """Record the go; a task not yet started moves to the go step."""
    task = task.with_fields(fields={"go_by": f"{by} {now_stamp()}"})
    if task.step in TASK_PRE_GO_STEPS:
        task = task.with_fields(fields={"step": TASK_STEP_GO})
    return task.with_log_entry(event=f"go from {by}")


def _settler(
    *, step: str, clear_owner: bool, event: str, only_from: str | None = None
) -> Callable[[Task], Task]:
    def apply(task: Task) -> Task:
        if only_from is not None and task.step != only_from:
            raise WrongStepError(f"{task.task_id} is {task.step}, not {only_from}")
        fields: dict[str, object] = {"step": step, "owner": ""} if clear_owner else {"step": step}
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


def add_task(*, title: str, store: TaskStore | None = None) -> Task:
    """Capture a task typed into the board's add box; the push runs in the background."""
    return (store or TaskStore()).add(title=title, request=title, source=DASHBOARD_SOURCE)


def go_task(*, task_id: str, store: TaskStore | None = None) -> Task:
    """Record a go given on the dashboard."""
    return (store or TaskStore()).edit(
        task_id=task_id,
        message=f"go from {DASHBOARD_GO_BY}",
        change=lambda task: apply_go(task=task, by=DASHBOARD_GO_BY),
    )


def change_state(*, task_id: str, action: str, store: TaskStore | None = None) -> Task:
    """Apply one of STATE_ACTIONS. Raises KeyError for an unknown action."""
    step, clear_owner, event, only_from = STATE_ACTIONS[action]
    return (store or TaskStore()).edit(
        task_id=task_id,
        message=f"{event} from dashboard",
        change=_settler(step=step, clear_owner=clear_owner, event=event, only_from=only_from),
    )
