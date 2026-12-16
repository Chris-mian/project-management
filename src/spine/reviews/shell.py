"""Running git, gh and the agent as child processes, behind one replaceable function."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from .constants import ERROR_SNIPPET_CHARS


class CommandError(RuntimeError):
    """A child process failed, timed out or could not start."""


class CommandRunner(Protocol):
    def __call__(
        self,
        arguments: Sequence[str],
        *,
        timeout_seconds: int,
        cwd: Path | None = None,
        stdin_text: str | None = None,
    ) -> str: ...


def _tail(*, text: str) -> str:
    return text.strip()[-ERROR_SNIPPET_CHARS:]


def run_command(
    arguments: Sequence[str],
    *,
    timeout_seconds: int,
    cwd: Path | None = None,
    stdin_text: str | None = None,
) -> str:
    """Standard output of the command; raises CommandError with its last error lines."""
    try:
        completed = subprocess.run(
            list(arguments),
            cwd=cwd,
            input=stdin_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as cause:
        raise CommandError(f"`{arguments[0]}` ran past {timeout_seconds}s") from cause
    except OSError as cause:
        raise CommandError(f"cannot start `{arguments[0]}`: {cause}") from cause
    if completed.returncode != 0:
        detail = _tail(text=completed.stderr) or _tail(text=completed.stdout)
        raise CommandError(f"`{' '.join(arguments[:3])}` exited {completed.returncode}: {detail}")
    return completed.stdout
