"""What was already sent to Chris, kept in `<tasks dir>/_notify.json` so every machine's board
can show it: the stall each task was last reported for, the day of the last morning message,
and the last send and the last failure."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, replace
from pathlib import Path

from ..constants import NOTIFY_STATE_FILE_NAME
from ..paths import tasks_dir

KEY_REPORTED = "reported"
KEY_DIGEST_DAY = "digest_day"
KEY_LAST_SENT_AT = "last_sent_at"
KEY_LAST_FAILED_AT = "last_failed_at"
KEY_LAST_ERROR = "last_error"
TEMP_PREFIX = "."
TEMP_SUFFIX = ".tmp"


@dataclass(frozen=True, slots=True)
class NotifyState:
    """`reported` maps a task id to the stall it was reported for (its `updated_at` then)."""

    reported: dict[str, str] = field(default_factory=dict)
    digest_day: str = ""
    last_sent_at: str = ""
    last_failed_at: str = ""
    last_error: str = ""

    def status(self) -> dict[str, str]:
        """The fields the board shows: the last send, and the failure no later pass cleared."""
        found = {KEY_LAST_SENT_AT: self.last_sent_at}
        if self.last_error:
            found[KEY_LAST_FAILED_AT] = self.last_failed_at
            found[KEY_LAST_ERROR] = self.last_error
        return {key: value for key, value in found.items() if value}

    def as_dict(self) -> dict[str, object]:
        return {
            KEY_REPORTED: dict(sorted(self.reported.items())),
            KEY_DIGEST_DAY: self.digest_day,
            KEY_LAST_SENT_AT: self.last_sent_at,
            KEY_LAST_FAILED_AT: self.last_failed_at,
            KEY_LAST_ERROR: self.last_error,
        }

    def sent(self, *, at: str) -> NotifyState:
        return replace(self, last_sent_at=at)

    def failed(self, *, at: str, error: str) -> NotifyState:
        return replace(self, last_failed_at=at, last_error=error)

    def cleared(self) -> NotifyState:
        """After a pass whose every send went through: no failure is left to show."""
        return replace(self, last_error="")


def notify_state_path() -> Path:
    return tasks_dir() / NOTIFY_STATE_FILE_NAME


def _text(*, raw: dict[str, object], key: str) -> str:
    value = raw.get(key)
    return value if isinstance(value, str) else ""


def load_state(*, path: Path) -> NotifyState:
    """The state on disk; an empty state when the file is missing or unreadable."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return NotifyState()
    if not isinstance(raw, dict):
        return NotifyState()
    reported = raw.get(KEY_REPORTED)
    return NotifyState(
        reported={
            str(key): value for key, value in (reported or {}).items() if isinstance(value, str)
        }
        if isinstance(reported, dict)
        else {},
        digest_day=_text(raw=raw, key=KEY_DIGEST_DAY),
        last_sent_at=_text(raw=raw, key=KEY_LAST_SENT_AT),
        last_failed_at=_text(raw=raw, key=KEY_LAST_FAILED_AT),
        last_error=_text(raw=raw, key=KEY_LAST_ERROR),
    )


def save_state(*, path: Path, state: NotifyState) -> bool:
    """Write the state atomically; False when it is unchanged and nothing was written."""
    text = json.dumps(state.as_dict(), indent=2, ensure_ascii=False) + "\n"
    if path.is_file() and path.read_text(encoding="utf-8") == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{TEMP_PREFIX}{path.name}{TEMP_SUFFIX}")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)
    return True


__all__ = ["NotifyState", "load_state", "notify_state_path", "save_state"]
