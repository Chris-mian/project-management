"""What the rest of spine may call on the background runner.

Kept small and free of heavy imports so the board and the CLI can call it on every write.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ..constants import TASK_STEP_GO, TASK_STEP_WORKING
from ..paths import spine_home
from ..task.model import Task
from .constants import (
    BACKLOG_YES,
    FIELD_BACKLOG,
    FIELD_CLAIM,
    FIELD_CLAIM_SEEN,
    FIELD_MACHINE,
    FIELD_PREPARED_BY,
    FIELD_RUN,
    FIELD_SEEN_AT,
    FIELD_SEEN_GO,
    FIELD_STARTED,
    FIELD_STATE,
    FIELD_WAIT,
    GO_BY_SESSION,
    HANDED_OVER_SOURCES,
    PREPARED_BY_RUNNER,
    RECEIPT_NOT_SEEN,
    RECEIPT_STARTED,
    RECEIPT_WAITING,
    RUN_BACKGROUND,
    STATE_WORKING,
)

SHORT_HASH_CHARS = 12
KICK_DISABLED_ENV_VAR = "SPINE_TASKRUN_KICK"
KICK_DISABLED_VALUE = "off"


def has_new_claim(*, task: Task) -> bool:
    """Whether a session started or carded the task since the runner last started on it."""
    claim = task.field(key=FIELD_CLAIM)
    return bool(claim) and claim != task.field(key=FIELD_CLAIM_SEEN)


def _is_claimed_after_go(*, task: Task) -> bool:
    """Whether the session's claim is newer than the go. A stamp that cannot be read is not."""
    claimed_at = task.field(key=FIELD_CLAIM).partition(" ")[0]
    go_at = task.go_by.partition(" ")[2]
    try:
        return datetime.fromisoformat(claimed_at) > datetime.fromisoformat(go_at)
    except (ValueError, TypeError):
        return False


def _is_handed_back(*, task: Task) -> bool:
    """Whether the owner gave go outside a session on a task they sent, which is for the runner,
    and no session took it after that."""
    is_board_go = bool(task.go_by) and not task.go_by.startswith(GO_BY_SESSION)
    is_sent = task.source in HANDED_OVER_SOURCES
    return is_board_go and is_sent and not _is_claimed_after_go(task=task)


def is_card_run_unwanted(*, task: Task) -> bool:
    """Whether a session took the task while a card run was on it: it started or carded the
    task, or was told to go on with the card there is."""
    return has_new_claim(task=task) or task.go_by.startswith(GO_BY_SESSION)


def is_session_held(*, task: Task) -> bool:
    """Whether a session has the task: it claimed it last, and it was not handed back."""
    return has_new_claim(task=task) and not _is_handed_back(task=task)


def is_backlog_card(*, task: Task) -> bool:
    """Whether the runner's last card run here was one nobody asked for, untouched since."""
    return task.field(key=FIELD_BACKLOG) == BACKLOG_YES and not has_new_claim(task=task)


def is_runner_carried(*, task: Task) -> bool:
    """Whether the runner, not a session, carries this task. One a session has, or was told to
    go on, is that session's whatever runner fields remain, or both would work on it."""
    if task.go_by.startswith(GO_BY_SESSION) or is_session_held(task=task):
        return False
    return (
        _is_handed_back(task=task)
        or task.field(key=FIELD_RUN) == RUN_BACKGROUND
        or task.field(key=FIELD_PREPARED_BY) == PREPARED_BY_RUNNER
    )


def go_stamp(*, task: Task) -> str:
    """When the go on file was given, as it was stamped; empty when there is none."""
    return task.go_by.partition(" ")[2]


@dataclass(frozen=True, slots=True)
class StartReceipt:
    """What the runner did with the go on file: not seen it, seen it and waiting, or started."""

    state: str
    go_at: str
    seen_at: str = ""
    machine: str = ""
    wait: str = ""
    started_at: str = ""

    def as_dict(self) -> dict[str, str]:
        return {
            "state": self.state,
            "go_at": self.go_at,
            "seen_at": self.seen_at,
            "machine": self.machine,
            "wait": self.wait,
            "started_at": self.started_at,
        }


def start_receipt(*, task: Task) -> StartReceipt | None:
    """The receipt for the go on file, or None when the runner owes none: there is no go, a
    session does the work, or the work has stopped.

    It is read from what the runner wrote on the task and from nothing else, so a go it has not
    answered reads as not seen, never as started.
    """
    go_at = go_stamp(task=task)
    if not go_at or not is_runner_carried(task=task):
        return None
    machine = task.field(key=FIELD_MACHINE)
    # The receipt names the whole go it answers, so a later go, even one in the same second,
    # is never answered by an earlier one.
    is_answered = task.field(key=FIELD_SEEN_GO) == task.go_by
    if (
        task.step == TASK_STEP_WORKING
        and task.field(key=FIELD_STATE) == STATE_WORKING
        and is_answered
    ):
        return StartReceipt(
            state=RECEIPT_STARTED,
            go_at=go_at,
            seen_at=task.field(key=FIELD_SEEN_AT),
            machine=machine,
            started_at=task.field(key=FIELD_STARTED),
        )
    # A run that answered an earlier go, and a newer go on file: the newer one is not seen yet.
    # A run from before receipts existed names no go and owes none.
    has_older_answer = bool(task.field(key=FIELD_SEEN_GO)) and not is_answered
    if task.step == TASK_STEP_WORKING and has_older_answer:
        return StartReceipt(state=RECEIPT_NOT_SEEN, go_at=go_at)
    if task.step != TASK_STEP_GO:
        return None
    if not is_answered:
        return StartReceipt(state=RECEIPT_NOT_SEEN, go_at=go_at)
    return StartReceipt(
        state=RECEIPT_WAITING,
        go_at=go_at,
        seen_at=task.field(key=FIELD_SEEN_AT),
        machine=machine,
        wait=task.field(key=FIELD_WAIT),
    )


def _spine_command() -> str:
    """The spine command: on PATH, else beside this Python, where an install puts it. A service
    may run with a PATH that lacks it, and a detached push is not itself the spine command."""
    beside = Path(sys.executable).with_name("spine")
    return shutil.which("spine") or (str(beside) if beside.is_file() else sys.argv[0])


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
    return [_spine_command(), "taskrun", "tick"]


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
    except (OSError, ValueError):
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
