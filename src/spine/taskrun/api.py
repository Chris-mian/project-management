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
from .constants import (
    BACKLOG_YES,
    FIELD_BACKLOG,
    FIELD_CLAIM,
    FIELD_CLAIM_SEEN,
    FIELD_PREPARED_BY,
    FIELD_RUN,
    GO_BY_SESSION,
    HANDED_OVER_SOURCES,
    PREPARED_BY_RUNNER,
    RUN_BACKGROUND,
)

SHORT_HASH_CHARS = 12
KICK_DISABLED_ENV_VAR = "SPINE_TASKRUN_KICK"
KICK_DISABLED_VALUE = "off"


def has_new_claim(*, task: Task) -> bool:
    """Whether a session started or carded the task since the runner last started on it."""
    claim = task.field(key=FIELD_CLAIM)
    return bool(claim) and claim != task.field(key=FIELD_CLAIM_SEEN)


def is_session_held(*, task: Task) -> bool:
    """Whether a session has the task. One Chris sent to the runner stays the runner's."""
    return has_new_claim(task=task) and task.source not in HANDED_OVER_SOURCES


def is_backlog_card(*, task: Task) -> bool:
    """Whether the runner's last card run here was one nobody asked for, untouched since."""
    return task.field(key=FIELD_BACKLOG) == BACKLOG_YES and not has_new_claim(task=task)


def is_runner_carried(*, task: Task) -> bool:
    """Whether the runner, not a session, carries this task. One a session took, or was told to
    go on, is that session's whatever runner fields remain, or both would work on it."""
    if task.go_by.startswith(GO_BY_SESSION) or is_session_held(task=task):
        return False
    return (
        task.field(key=FIELD_RUN) == RUN_BACKGROUND
        or task.field(key=FIELD_PREPARED_BY) == PREPARED_BY_RUNNER
    )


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
