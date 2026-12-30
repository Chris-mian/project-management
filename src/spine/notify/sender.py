"""Sending one message: run the configured command with the text on its standard input.

The command is whatever the settings name (a chat bot, a mail script); this module knows
nothing of where the message goes. A non-zero exit, a timeout or a missing program is a
failed send, returned as the reason and never raised.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Sequence

from ..constants import NOTIFY_ERROR_MAX_CHARS, NOTIFY_SEND_TIMEOUT_SECONDS

Sender = Callable[[str], str | None]


def _reason(*, completed: subprocess.CompletedProcess[str]) -> str:
    output = (completed.stderr or completed.stdout or "").strip()
    return f"exit {completed.returncode}: {output}"[:NOTIFY_ERROR_MAX_CHARS]


def command_sender(*, command: Sequence[str]) -> Sender:
    """A sender that runs `command`; it returns None on success, else why it failed."""

    def send(text: str) -> str | None:
        try:
            completed = subprocess.run(
                list(command),
                input=text,
                capture_output=True,
                text=True,
                timeout=NOTIFY_SEND_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as failure:
            return str(failure)[:NOTIFY_ERROR_MAX_CHARS] or type(failure).__name__
        return None if completed.returncode == 0 else _reason(completed=completed)

    return send


__all__ = ["Sender", "command_sender"]
