"""One notify pass: send the daily message when it is due, and record how that went."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from ..constants import NOTES_LEAD_HOURS
from .sender import Sender
from .state import NotifyState, load_state, save_state

Compose = Callable[[], str]


@dataclass(frozen=True, slots=True)
class NotifyReport:
    """What one pass sent, what failed, and whether the state file changed."""

    text: str = ""
    failure: str = ""
    is_state_written: bool = False


def is_digest_due(*, now: datetime, hour: int, state: NotifyState) -> bool:
    return now.hour >= hour and state.digest_day != now.date().isoformat()


def is_digest_near(*, now: datetime, hour: int, state: NotifyState) -> bool:
    """Today's message is due, or will be within NOTES_LEAD_HOURS."""
    return is_digest_due(now=now, hour=max(hour - NOTES_LEAD_HOURS, 0), state=state)


def _after_attempt(
    *, state: NotifyState, failure: str | None, has_text: bool, now: datetime
) -> NotifyState:
    """The state after one attempt; a day with nothing to say counts as sent."""
    at = now.isoformat(timespec="seconds")
    if failure is not None:
        return state.failed(at=at, error=failure)
    settled = replace(state, digest_day=now.date().isoformat()).cleared()
    return settled.sent(at=at) if has_text else settled


def run_notify(
    *, compose: Compose, now: datetime, sender: Sender, state_path: Path, digest_hour: int
) -> NotifyReport:
    """Send the day's message once; a failed send is tried again on the next pass, not sooner."""
    state = load_state(path=state_path)
    if not is_digest_due(now=now, hour=digest_hour, state=state):
        return NotifyReport()
    text = compose()
    failure = sender(text) if text else None
    after = _after_attempt(state=state, failure=failure, has_text=bool(text), now=now)
    return NotifyReport(
        text=text,
        failure=failure or "",
        is_state_written=save_state(path=state_path, state=after),
    )


__all__ = ["NotifyReport", "is_digest_due", "is_digest_near", "run_notify"]
