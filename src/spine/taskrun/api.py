"""What the rest of spine may call on the background runner.

Kept small and free of heavy imports so the board and the CLI can call it on every write.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

from ..task.model import Task
from ..task.store import TaskStore

RUN_FIELD = "run"
RUN_BACKGROUND = "background"
RUNNER_STATE_FIELD = "runner_state"
RUNNER_STATE_QUEUED = "queued"
KICK_DISABLED_ENV_VAR = "SPINE_TASKRUN_KICK"
KICK_DISABLED_VALUE = "off"


def kick() -> None:
    """Start one runner pass in the background so a new task or message is seen at once.

    Never raises and never waits: the minute-by-minute pass picks up whatever this misses.
    """
    if os.environ.get(KICK_DISABLED_ENV_VAR) == KICK_DISABLED_VALUE:
        return
    spine = shutil.which("spine") or sys.argv[0]
    try:
        subprocess.Popen(  # noqa: S603 - fixed arguments, our own binary
            [spine, "taskrun", "tick"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return


def request_card(*, task_id: str, store: TaskStore | None = None) -> Task:
    """Hand a task to the runner: it prepares the card in the background."""
    return (store or TaskStore()).edit(
        task_id=task_id,
        message="card requested from the runner",
        change=lambda task: task.with_fields(
            fields={RUN_FIELD: RUN_BACKGROUND, RUNNER_STATE_FIELD: RUNNER_STATE_QUEUED}
        ).with_log_entry(event="card requested from the runner"),
    )
