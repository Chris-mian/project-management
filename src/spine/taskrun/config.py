"""The runner's settings: which machine runs, which repos it may work in, and its limits.

They live in a private file beside the card templates, never in this repository, because
they name real repositories and tools.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from ..paths import claude_config_dir
from ..task.store import machine_name
from .constants import (
    CONFIG_FILE_NAME,
    DEFAULT_BASE_REF,
    DEFAULT_BRANCH_PREFIX,
    DEFAULT_CARD_BUDGET_USD,
    DEFAULT_CARD_MINUTES,
    DEFAULT_CARD_MODEL,
    DEFAULT_CLAUDE_BINARY,
    DEFAULT_MAX_PARALLEL,
    DEFAULT_WORK_BUDGET_USD,
    DEFAULT_WORK_MINUTES,
    DEFAULT_WORK_MODEL,
)


class RunnerConfigError(ValueError):
    """task-runner.json exists but cannot be used."""


@dataclass(frozen=True, slots=True)
class PhaseLimits:
    """Model, time and spend for one kind of run, and the outside tools it may read with."""

    model: str
    max_minutes: int
    # Zero means no spend limit.
    max_budget_usd: float
    mcp_read: tuple[str, ...] = ()
    allow_web_search: bool = False


@dataclass(frozen=True, slots=True)
class RepoConfig:
    """A repository the runner may open a worktree in."""

    key: str
    path: Path
    base: str = DEFAULT_BASE_REF
    bash_allow: tuple[str, ...] = ()
    setup: tuple[str, ...] = ()
    # Beyond its worktree: folders its tests must write (a package cache) and hosts they need.
    sandbox_write: tuple[str, ...] = ()
    sandbox_domains: tuple[str, ...] = ()
    sandbox_local_network: bool = False
    # Where to push, when not the address in the repository's own settings.
    remote: str = ""
    # A public repository: commits stay local until a reply of `push` on the task.
    hold_push: bool = False


@dataclass(frozen=True, slots=True)
class RunnerConfig:
    enabled_on: tuple[str, ...]
    since: str
    card: PhaseLimits
    work: PhaseLimits
    repos: tuple[RepoConfig, ...] = ()
    max_parallel: int = DEFAULT_MAX_PARALLEL
    branch_prefix: str = DEFAULT_BRANCH_PREFIX
    claude_binary: str = DEFAULT_CLAUDE_BINARY
    default_cwd: Path | None = None
    # Folders under the home folder every run's shell may read, beyond the built-in list.
    sandbox_read: tuple[str, ...] = ()

    def repo(self, *, key: str) -> RepoConfig | None:
        return next((repo for repo in self.repos if repo.key == key), None)

    @property
    def is_enabled_here(self) -> bool:
        return machine_name() in self.enabled_on


def config_path() -> Path:
    return claude_config_dir() / CONFIG_FILE_NAME


def _strings(*, value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(item.strip() for item in value if isinstance(item, str) and item.strip())


def _limits(*, raw: object, model: str, minutes: int, budget: float) -> PhaseLimits:
    values = raw if isinstance(raw, dict) else {}
    max_minutes = values.get("max_minutes")
    max_budget = values.get("max_budget_usd")
    return PhaseLimits(
        model=values.get("model") if isinstance(values.get("model"), str) else model,
        max_minutes=max_minutes if isinstance(max_minutes, int) and max_minutes > 0 else minutes,
        max_budget_usd=(
            float(max_budget)
            if isinstance(max_budget, (int, float))
            and not isinstance(max_budget, bool)
            and max_budget >= 0
            else budget
        ),
        mcp_read=_strings(value=values.get("mcp_read")),
        allow_web_search=values.get("allow_web_search") is True,
    )


def _repos(*, raw: object) -> tuple[RepoConfig, ...]:
    if not isinstance(raw, dict):
        return ()
    repos = []
    for key, values in raw.items():
        if not isinstance(values, dict) or not isinstance(values.get("path"), str):
            raise RunnerConfigError(f"repo {key!r} needs a path")
        base = values.get("base")
        repos.append(
            RepoConfig(
                key=str(key),
                path=Path(values["path"]).expanduser(),
                base=base if isinstance(base, str) and base else DEFAULT_BASE_REF,
                bash_allow=_strings(value=values.get("bash_allow")),
                setup=_strings(value=values.get("setup")),
                sandbox_write=_strings(value=values.get("sandbox_write")),
                sandbox_domains=_strings(value=values.get("sandbox_domains")),
                sandbox_local_network=values.get("sandbox_local_network") is True,
                remote=values.get("remote") if isinstance(values.get("remote"), str) else "",
                hold_push=values.get("hold_push") is True,
            )
        )
    return tuple(repos)


def parse_config(*, text: str) -> RunnerConfig:
    """Read task-runner.json. Raises RunnerConfigError when it is not usable."""
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as cause:
        raise RunnerConfigError(f"{CONFIG_FILE_NAME} is not JSON: {cause}") from cause
    if not isinstance(raw, dict):
        raise RunnerConfigError(f"{CONFIG_FILE_NAME} is not an object")
    parallel = raw.get("max_parallel")
    prefix = raw.get("branch_prefix")
    binary = raw.get("claude_binary")
    default_cwd = raw.get("default_cwd")
    return RunnerConfig(
        enabled_on=_strings(value=raw.get("enabled_on")),
        since=raw.get("since") if isinstance(raw.get("since"), str) else "",
        card=_limits(
            raw=raw.get("card"),
            model=DEFAULT_CARD_MODEL,
            minutes=DEFAULT_CARD_MINUTES,
            budget=DEFAULT_CARD_BUDGET_USD,
        ),
        work=_limits(
            raw=raw.get("work"),
            model=DEFAULT_WORK_MODEL,
            minutes=DEFAULT_WORK_MINUTES,
            budget=DEFAULT_WORK_BUDGET_USD,
        ),
        repos=_repos(raw=raw.get("repos")),
        max_parallel=parallel
        if isinstance(parallel, int) and parallel > 0
        else DEFAULT_MAX_PARALLEL,
        branch_prefix=prefix if isinstance(prefix, str) and prefix else DEFAULT_BRANCH_PREFIX,
        claude_binary=binary if isinstance(binary, str) and binary else DEFAULT_CLAUDE_BINARY,
        default_cwd=Path(default_cwd).expanduser() if isinstance(default_cwd, str) else None,
        sandbox_read=_strings(value=raw.get("sandbox_read")),
    )


def load_config(*, path: Path | None = None) -> RunnerConfig | None:
    """The settings, or None when the file does not exist (the runner is then off)."""
    source = path or config_path()
    if not source.is_file():
        return None
    return parse_config(text=source.read_text(encoding="utf-8"))
