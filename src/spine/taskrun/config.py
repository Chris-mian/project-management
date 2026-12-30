"""The runner's settings: which machine runs, which repos it may work in, and its limits.

They live in a private file beside the card templates, never in this repository, because
they name real repositories and tools.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from ..constants import NOTIFY_DIGEST_HOUR_DEFAULT, NOTIFY_HOURS_IN_DAY
from ..guard.hardstops import (
    TRUST_FULL,
    TRUST_LOCKED,
    HardStops,
    HardStopsError,
    parse_hard_stops,
)
from ..paths import claude_config_dir
from ..task.store import machine_name
from .autonomy import Autonomy, parse_autonomy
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

REPOS_KEY = "repos"
MACHINES_KEY = "machines"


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
    # A public repository: commits stay local until a reply of `push` on the task. Ignored
    # under full trust, where a run pushes its own branch itself.
    hold_push: bool = False
    # The owner's own repository: under full trust a run may push any branch and merge here.
    own: bool = False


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
    # `locked` (the default): allow lists and a sandbox. `full`: everything but the hard stops.
    trust: str = TRUST_LOCKED
    hard_stops: HardStops = field(default_factory=HardStops)
    # On a machine not in `enabled_on`: the command a write runs to wake the runner where it
    # is on (for example an ssh to that machine that pulls the ledger and runs one pass).
    kick_elsewhere: tuple[str, ...] = ()
    # The command that syncs the task repo (commit, rebase, push), run at once when a
    # task's push is refused because another machine pushed first.
    push_rejected_command: tuple[str, ...] = ()
    # The command that sends Chris a message: the text arrives on its standard input, and a
    # non-zero exit is a failed send. Only the machine in `enabled_on` sends.
    notify_command: tuple[str, ...] = ()
    # The local hour from which the morning message goes out, once a day.
    digest_hour: int = NOTIFY_DIGEST_HOUR_DEFAULT
    # Which work may start with no go. Off unless the settings carry an `autonomy` block.
    autonomy: Autonomy = field(default_factory=Autonomy)

    @property
    def is_full_trust(self) -> bool:
        return self.trust == TRUST_FULL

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
                own=values.get("own") is True,
            )
        )
    return tuple(repos)


def _merged(*, base: dict[str, object], override: dict[str, object]) -> dict[str, object]:
    """`override` laid over `base`, one level deep for objects; repos are merged per repo, so
    a machine can change one repo's `path` or `setup` and keep the rest."""
    merged = dict(base)
    for key, value in override.items():
        current = merged.get(key)
        if key == REPOS_KEY and isinstance(current, dict) and isinstance(value, dict):
            repos = dict(current)
            for repo_key, fields in value.items():
                known = repos.get(repo_key)
                if isinstance(known, dict) and isinstance(fields, dict):
                    repos[repo_key] = {**known, **fields}
                else:
                    repos[repo_key] = fields
            merged[key] = repos
        elif isinstance(current, dict) and isinstance(value, dict):
            merged[key] = {**current, **value}
        else:
            merged[key] = value
    return merged


def for_machine(*, raw: dict[str, object], machine: str) -> dict[str, object]:
    """The settings as `machine` sees them: its entry under `machines` laid over the rest."""
    machines = raw.get(MACHINES_KEY)
    base = {key: value for key, value in raw.items() if key != MACHINES_KEY}
    override = machines.get(machine) if isinstance(machines, dict) else None
    if override is None:
        return base
    if not isinstance(override, dict):
        raise RunnerConfigError(f"machines.{machine} is not an object")
    return _merged(base=base, override=override)


def _hour(*, value: object) -> int:
    """An hour of the day, 0 to 23; the default when absent or out of range."""
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < NOTIFY_HOURS_IN_DAY:
        return value
    return NOTIFY_DIGEST_HOUR_DEFAULT


def _trust(*, value: object) -> str:
    if value is None:
        return TRUST_LOCKED
    if value not in (TRUST_LOCKED, TRUST_FULL):
        raise RunnerConfigError(f"trust must be {TRUST_LOCKED!r} or {TRUST_FULL!r}, not {value!r}")
    return str(value)


def parse_config(*, text: str, machine: str | None = None) -> RunnerConfig:
    """Read task-runner.json as `machine` (this one by default) sees it. Raises
    RunnerConfigError when it is not usable."""
    try:
        loaded = json.loads(text)
    except json.JSONDecodeError as cause:
        raise RunnerConfigError(f"{CONFIG_FILE_NAME} is not JSON: {cause}") from cause
    if not isinstance(loaded, dict):
        raise RunnerConfigError(f"{CONFIG_FILE_NAME} is not an object")
    raw = for_machine(raw=loaded, machine=machine or machine_name())
    try:
        hard_stops = parse_hard_stops(raw=raw.get("hard_stops"))
    except HardStopsError as cause:
        raise RunnerConfigError(str(cause)) from cause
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
        repos=_repos(raw=raw.get(REPOS_KEY)),
        max_parallel=parallel
        if isinstance(parallel, int) and parallel > 0
        else DEFAULT_MAX_PARALLEL,
        branch_prefix=prefix if isinstance(prefix, str) and prefix else DEFAULT_BRANCH_PREFIX,
        claude_binary=binary if isinstance(binary, str) and binary else DEFAULT_CLAUDE_BINARY,
        default_cwd=Path(default_cwd).expanduser() if isinstance(default_cwd, str) else None,
        sandbox_read=_strings(value=raw.get("sandbox_read")),
        kick_elsewhere=_strings(value=raw.get("kick_elsewhere")),
        push_rejected_command=_strings(value=raw.get("push_rejected_command")),
        notify_command=_strings(value=raw.get("notify_command")),
        digest_hour=_hour(value=raw.get("digest_hour")),
        trust=_trust(value=raw.get("trust")),
        hard_stops=hard_stops,
        autonomy=parse_autonomy(raw=raw),
    )


def load_config(*, path: Path | None = None) -> RunnerConfig | None:
    """The settings, or None when the file does not exist (the runner is then off)."""
    source = path or config_path()
    if not source.is_file():
        return None
    return parse_config(text=source.read_text(encoding="utf-8"))
