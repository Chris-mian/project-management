"""What the rest of spine may call on the background runner.

Kept small and free of heavy imports so the board and the CLI can call it on every write.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

from ..paths import spine_home
from ..task.model import Task
from ..task.store import TaskStore

SHORT_HASH_CHARS = 12
RUN_FIELD = "run"
RUN_BACKGROUND = "background"
RUNNER_STATE_FIELD = "runner_state"
RUNNER_STATE_QUEUED = "queued"
OWNER_FIELD = "owner"
KICK_DISABLED_ENV_VAR = "SPINE_TASKRUN_KICK"
KICK_DISABLED_VALUE = "off"


def kick_command() -> list[str]:
    """What a kick runs here: a local pass, or, where the runner is off, the settings'
    `kick_elsewhere` command that wakes it on its own machine. Empty when nothing would run."""
    from .config import RunnerConfigError, load_config

    try:
        config = load_config()
    except (RunnerConfigError, OSError):
        config = None
    if config is not None and not config.is_enabled_here:
        return list(config.kick_elsewhere)
    return [shutil.which("spine") or sys.argv[0], "taskrun", "tick"]


def kick() -> None:
    """Start one runner pass in the background so a new task or message is seen at once.

    Never raises and never waits: the minute-by-minute pass picks up whatever this misses.
    """
    if os.environ.get(KICK_DISABLED_ENV_VAR) == KICK_DISABLED_VALUE:
        return
    command = kick_command()
    if not command:
        return
    try:
        subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return


def held_commit(*, task_id: str) -> str:
    """The commit a finished run left unpushed until Chris says `push`, shortened; or empty."""
    from .constants import HELD_FILE_NAME, HELD_TIP_KEY, STATE_DIR_NAME

    path = spine_home() / STATE_DIR_NAME / task_id / HELD_FILE_NAME
    try:
        held = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    tip = held.get(HELD_TIP_KEY) if isinstance(held, dict) else ""
    return tip[:SHORT_HASH_CHARS] if isinstance(tip, str) else ""


def request_card(*, task_id: str, store: TaskStore | None = None) -> Task:
    """Hand a task to the runner: it prepares the card in the background. A live session's
    claim on the task ends here, or the runner would leave it to that session."""
    return (store or TaskStore()).edit(
        task_id=task_id,
        message="card requested from the runner",
        change=lambda task: task.with_fields(
            fields={
                RUN_FIELD: RUN_BACKGROUND,
                RUNNER_STATE_FIELD: RUNNER_STATE_QUEUED,
                OWNER_FIELD: "",
            }
        ).with_log_entry(event="card requested from the runner"),
    )
