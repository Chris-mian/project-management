"""The background runner: prepares cards and does approved work without a live session."""

from __future__ import annotations

import argparse
import os
import sys
import time
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .config import RunnerConfig

EXIT_OK = 0
EXIT_PROBLEM = 1


AFTER_PID_WAIT_SECONDS = 30.0
AFTER_PID_POLL_SECONDS = 0.1


def _wait_for_exit(*, pid: int) -> None:
    """Return once `pid` has exited, or after a short limit; the minute pass covers the rest."""
    deadline = time.monotonic() + AFTER_PID_WAIT_SECONDS
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        except PermissionError:
            pass
        time.sleep(AFTER_PID_POLL_SECONDS)


def _fresh_config() -> RunnerConfig | None:
    """The settings as they are on disk now; None when they are gone or cannot be read."""
    from .config import RunnerConfigError, load_config

    try:
        return load_config()
    except (RunnerConfigError, OSError, UnicodeDecodeError):
        return None


def _rule_check(*, config: RunnerConfig) -> Callable[[], str] | None:
    """The proof a rule start needs: a sandboxed run holds here. Under locked trust the guard
    check already proves it; under full trust the locked self-test runs, cached apart."""
    if not config.is_full_trust:
        return None
    from .constants import RULE_SELFTEST_RESULT_NAME
    from .selftest import guard_problem
    from .tick import read_roots

    return lambda: guard_problem(
        claude_binary=config.claude_binary,
        read=read_roots(config=config),
        is_full_trust=False,
        hard_stops=config.hard_stops,
        result_name=RULE_SELFTEST_RESULT_NAME,
    )


def _handle_tick(args: argparse.Namespace) -> int:
    """One pass. Prints what it did; says why when the runner is off."""
    if getattr(args, "after_pid", 0):
        _wait_for_exit(pid=args.after_pid)
    from ..task.store import TaskStore
    from .config import RunnerConfigError, config_path, load_config
    from .launch import ProcessLauncher
    from .publish import publish
    from .selftest import guard_problem
    from .state import RunStore
    from .tick import Runner, read_roots

    try:
        config = load_config()
    except RunnerConfigError as problem:
        print(f"runner off: {problem}", file=sys.stderr)
        return EXIT_PROBLEM
    if config is None:
        print(f"runner off: no settings at {config_path()}")
        return EXIT_OK
    if not config.is_enabled_here:
        print("runner off on this machine (not listed in enabled_on)")
        return EXIT_OK
    report = Runner(
        config=config,
        store=TaskStore(),
        runs=RunStore(),
        launcher=ProcessLauncher(),
        guard_check=lambda: guard_problem(
            claude_binary=config.claude_binary,
            read=read_roots(config=config),
            is_full_trust=config.is_full_trust,
            hard_stops=config.hard_stops,
        ),
        publisher=publish,
        rule_check=_rule_check(config=config),
        fresh_config=_fresh_config,
        clock=lambda: datetime.now().astimezone(),
    ).tick()
    for line in report.lines:
        print(line)
    return EXIT_OK


def _handle_status(args: argparse.Namespace) -> int:
    """Which runs are going on this machine."""
    from .launch import ProcessLauncher
    from .state import RunStore

    launcher = ProcessLauncher()
    runs = RunStore().all()
    if not runs:
        print("no background runs on this machine")
    for run in runs:
        state = "running" if launcher.is_alive(run=run) else "finished, not yet filed"
        print(f"{run.task_id}\t{run.phase}\t{state}\tsince {run.started_at}\t{run.cwd}")
    return EXIT_OK


def register_subcommand(subparsers: argparse._SubParsersAction) -> None:
    """Attach `spine taskrun` to the CLI."""
    parser = subparsers.add_parser(
        "taskrun", help="Prepare cards and do approved work in the background."
    )
    verbs = parser.add_subparsers(dest="taskrun_verb", required=True)
    tick = verbs.add_parser("tick", help="File finished runs, then start what is waiting.")
    tick.add_argument(
        "--after-pid",
        type=int,
        default=0,
        help="Wait for this process to exit first (a run's shell, so its result is filed).",
    )
    tick.set_defaults(handler=_handle_tick)
    status = verbs.add_parser("status", help="List the runs going on this machine.")
    status.set_defaults(handler=_handle_status)
