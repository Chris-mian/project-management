"""Settings for the review queue, read from the private settings folder."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from ..paths import claude_config_dir
from ..task.store import machine_name
from .constants import (
    CONFIG_FILE_NAME,
    DEFAULT_AGENT,
    DEFAULT_CLAUDE_BINARY,
    DEFAULT_DAILY_CAP_USD,
    DEFAULT_GH_BINARY,
    DEFAULT_MAX_RUNS_PER_TICK,
    DEFAULT_RUN_BUDGET_USD,
    DEFAULT_RUN_MINUTES,
)


class ReviewConfigError(ValueError):
    """The settings file exists but cannot be used."""


@dataclass(frozen=True)
class ReviewConfig:
    """Who to review for, where each repo is checked out, and the spend limits."""

    login: str
    repos: dict[str, Path]
    enabled_on: tuple[str, ...]
    is_paused: bool = False
    agent: str = DEFAULT_AGENT
    claude_binary: str = DEFAULT_CLAUDE_BINARY
    gh_binary: str = DEFAULT_GH_BINARY
    run_budget_usd: float = DEFAULT_RUN_BUDGET_USD
    daily_cap_usd: float = DEFAULT_DAILY_CAP_USD
    run_minutes: int = DEFAULT_RUN_MINUTES
    max_runs_per_tick: int = DEFAULT_MAX_RUNS_PER_TICK
    notify_command: tuple[str, ...] = ()

    @property
    def is_enabled_here(self) -> bool:
        return machine_name() in self.enabled_on

    def checkout_for(self, *, repo: str) -> Path | None:
        return self.repos.get(repo)


def config_path() -> Path:
    return claude_config_dir() / CONFIG_FILE_NAME


def _positive_number(*, value: object, default: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return default
    return float(value)


def _repos(*, raw: object) -> dict[str, Path]:
    if not isinstance(raw, dict):
        raise ReviewConfigError("repos must map owner/name to a local checkout path")
    repos = {}
    for name, path in raw.items():
        if not isinstance(path, str) or "/" not in str(name):
            raise ReviewConfigError(f"repo {name!r} needs an owner/name key and a path")
        repos[str(name)] = Path(path).expanduser()
    return repos


def _text(*, raw: dict[str, object], key: str, default: str) -> str:
    value = raw.get(key)
    return value if isinstance(value, str) and value else default


def parse_config(*, text: str) -> ReviewConfig:
    """Read the settings JSON. Raises ReviewConfigError when it is not usable."""
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as cause:
        raise ReviewConfigError(f"{CONFIG_FILE_NAME} is not JSON: {cause}") from cause
    if not isinstance(raw, dict) or not isinstance(raw.get("login"), str) or not raw["login"]:
        raise ReviewConfigError(f"{CONFIG_FILE_NAME} needs a login")
    enabled_on = raw.get("enabled_on")
    notify = raw.get("notify_command")
    return ReviewConfig(
        login=raw["login"],
        repos=_repos(raw=raw.get("repos", {})),
        enabled_on=tuple(name for name in enabled_on if isinstance(name, str))
        if isinstance(enabled_on, list)
        else (),
        is_paused=raw.get("paused") is True,
        agent=_text(raw=raw, key="agent", default=DEFAULT_AGENT),
        claude_binary=_text(raw=raw, key="claude_binary", default=DEFAULT_CLAUDE_BINARY),
        gh_binary=_text(raw=raw, key="gh_binary", default=DEFAULT_GH_BINARY),
        run_budget_usd=_positive_number(
            value=raw.get("run_budget_usd"), default=DEFAULT_RUN_BUDGET_USD
        ),
        daily_cap_usd=_positive_number(
            value=raw.get("daily_cap_usd"), default=DEFAULT_DAILY_CAP_USD
        ),
        run_minutes=int(
            _positive_number(value=raw.get("run_minutes"), default=DEFAULT_RUN_MINUTES)
        ),
        notify_command=tuple(word for word in notify if isinstance(word, str))
        if isinstance(notify, list)
        else (),
        max_runs_per_tick=int(
            _positive_number(value=raw.get("max_runs_per_tick"), default=DEFAULT_MAX_RUNS_PER_TICK)
        ),
    )


def load_config(*, path: Path | None = None) -> ReviewConfig | None:
    """The settings, or None when the file does not exist (the queue is then off)."""
    source = path or config_path()
    if not source.is_file():
        return None
    return parse_config(text=source.read_text(encoding="utf-8"))
