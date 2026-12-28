"""Push the task repo, and when another machine pushed first, run the repo's sync and retry.

`python -m spine.task.push <repo>` runs detached after each task write (see sync.py). The sync
is `push_rejected_command` in task-runner.json: the command that commits, rebases and pushes the
repo on a timer. Without one, a refused push waits for that timer.
"""

from __future__ import annotations

import subprocess
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from ..constants import TASK_PUSH_RECOVERY_ATTEMPTS, TASK_PUSH_RECOVERY_WAIT_SECONDS
from .sync import GIT, git_env

USAGE = "usage: python -m spine.task.push <repo>"
EXIT_FAILED = 1
EXIT_USAGE = 2
# How git says another machine pushed first, before or during this push. Its messages are
# translated, so the push runs in the C locale.
BEHIND_MARKERS = ("[rejected]", "cannot lock ref")
ENGLISH = ("env", "LC_ALL=C")


@dataclass(frozen=True, slots=True)
class PushOutcome:
    """`behind`: refused because the remote has commits this machine does not.
    `recovered`: refused at first, and a later push landed."""

    pushed: bool
    behind: bool = False
    recovered: bool = False
    reason: str = ""


def _run(*, command: Sequence[str]) -> tuple[int, str]:
    """(exit code, stderr). No timeout: killing the sync could leave a rebase half done and its
    lock held."""
    try:
        finished = subprocess.run(
            list(command),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=git_env(),
            check=False,
        )
    except (OSError, ValueError) as failure:
        return EXIT_FAILED, str(failure)
    return finished.returncode, finished.stderr


def _push_once(*, root: Path) -> PushOutcome:
    code, stderr = _run(command=(*ENGLISH, GIT, "-C", str(root), "push", "--quiet"))
    if code == 0:
        return PushOutcome(pushed=True)
    return PushOutcome(
        pushed=False,
        behind=any(marker in stderr for marker in BEHIND_MARKERS),
        reason=stderr.strip() or f"exited {code}",
    )


def recovery_command() -> tuple[str, ...]:
    """The configured sync with `~` expanded, or empty when there is none to run."""
    from ..taskrun.config import load_config

    try:
        config = load_config()
        if config is None or not config.push_rejected_command:
            return ()
        program, *arguments = config.push_rejected_command
        return (str(Path(program).expanduser()), *arguments)
    except (ValueError, OSError, RuntimeError) as failure:
        print(f"push_rejected_command not read: {failure}", file=sys.stderr)
        return ()


def push(*, root: Path) -> PushOutcome:
    """Push the current branch. Only git's own exit code counts as landed: the sync also exits
    0 when it did nothing, for example while another run of it holds the lock."""
    outcome = _push_once(root=root)
    recover = recovery_command() if outcome.behind else ()
    if not recover:
        return outcome
    for _ in range(TASK_PUSH_RECOVERY_ATTEMPTS):
        _run(command=recover)
        outcome = _push_once(root=root)
        if not outcome.pushed:
            time.sleep(TASK_PUSH_RECOVERY_WAIT_SECONDS)
            outcome = _push_once(root=root)
        if outcome.pushed:
            return replace(outcome, recovered=True)
        if not outcome.behind:
            return outcome
    return outcome


def main(arguments: list[str]) -> int:
    """Push, and wake the runner again after a recovery: the wake-up sent with the write may
    have looked before this landed."""
    if len(arguments) != 1:
        print(USAGE, file=sys.stderr)
        return EXIT_USAGE
    outcome = push(root=Path(arguments[0]))
    if not outcome.pushed:
        print(outcome.reason, file=sys.stderr)
        return EXIT_FAILED
    if outcome.recovered:
        from ..taskrun.api import kick

        kick()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
