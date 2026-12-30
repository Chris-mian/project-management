"""Sending one message: run the configured command with the text on its standard input.

The command is whatever the settings name; this module knows nothing of where the message goes.
A non-zero exit, a timeout or a missing program is a failed send, returned as the reason.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from ..constants import NOTIFY_ERROR_MAX_CHARS, NOTIFY_SEND_TIMEOUT_SECONDS
from ..reviews.shell import CommandError, CommandRunner, run_command

Sender = Callable[[str], str | None]


def command_sender(*, command: Sequence[str], run: CommandRunner = run_command) -> Sender:
    """A sender that runs `command`; it returns None on success, else why it failed."""

    def send(text: str) -> str | None:
        try:
            run(list(command), timeout_seconds=NOTIFY_SEND_TIMEOUT_SECONDS, stdin_text=text)
        except CommandError as failure:
            return str(failure)[:NOTIFY_ERROR_MAX_CHARS]
        return None

    return send


__all__ = ["Sender", "command_sender"]
