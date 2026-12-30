"""Starting the task repo's sync from the dashboard.

Task changes travel between machines by git, and the timed sync is minutes apart. While a go
waits for the runner's receipt the dashboard asks for the sync sooner, so the answer shows up
in seconds. The sync is the one the settings already name for a refused push.
"""

from __future__ import annotations

import subprocess
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from ..constants import RECEIPT_SYNC_SECONDS
from .push import recovery_command


@dataclass
class _Throttle:
    """When this process last started the sync."""

    last_started: float | None = None


_LOCK = threading.Lock()
_THROTTLE = _Throttle()


def _launch(command: Sequence[str]) -> None:
    """Run the sync detached: the dashboard never waits on it."""
    subprocess.Popen(
        list(command),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def start_sync(
    *,
    clock: Callable[[], float] = time.monotonic,
    launch: Callable[[Sequence[str]], None] = _launch,
) -> bool:
    """Start the configured sync in the background. False when there is none to run, when one
    was started in the last RECEIPT_SYNC_SECONDS, or when it could not be started."""
    command = recovery_command()
    if not command:
        return False
    with _LOCK:
        now = clock()
        last = _THROTTLE.last_started
        if last is not None and now - last < RECEIPT_SYNC_SECONDS:
            return False
        try:
            launch(command)
        except (OSError, ValueError):
            return False
        _THROTTLE.last_started = now
        return True


def forget_last_sync() -> None:
    """Let the next call start a sync at once. For tests."""
    with _LOCK:
        _THROTTLE.last_started = None
