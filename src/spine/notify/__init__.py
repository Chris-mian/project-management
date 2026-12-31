"""One message a day about the work: what needs an answer, what is moving, what closed.

Every machine writes notes on its own sessions' tasks each pass. Only the machine the runner runs
on sends (`enabled_on`), with the command the runner settings name in `notify_command`."""

from __future__ import annotations

import argparse
import fcntl
import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import TYPE_CHECKING

from ..cli import EXIT_OK
from ..constants import NOTIFY_LOCK_FILE_NAME
from .daily import compose_message, refresh_notes
from .fill import FillReport
from .run import NotifyReport, is_digest_near, run_notify
from .sender import command_sender
from .state import load_state, notify_state_path

if TYPE_CHECKING:
    from ..taskrun.config import RunnerConfig

__all__ = ["NotifyReport", "notify_pass", "register_subcommand", "run_notify"]

OFF_NO_SETTINGS = "notify off: no runner settings"
OFF_OTHER_MACHINE = "notify off on this machine (not the first machine in the shared enabled_on)"
NOTHING = "nothing to send"
BUSY = "notify: another pass is running on this machine"
OFF_NO_COMMAND = "notify off: the runner settings name no notify_command"


def _summary(*, report: NotifyReport, filled: FillReport, why_not: str) -> list[str]:
    lines = [f"closed: {', '.join(filled.closed)}"] if filled.closed else []
    lines += filled.problems
    if report.text:
        lines.append(f"message:\n{report.text}")
    if report.failure:
        lines.append(f"send failed: {report.failure}")
    if why_not:
        lines.append(why_not)
    return lines or [NOTHING]


@contextmanager
def _pass_lock() -> Iterator[bool]:
    """True while this process holds the machine's notify lock, False when another pass has it."""
    from ..paths import ensure_spine_home, spine_home

    ensure_spine_home()
    with open(spine_home() / NOTIFY_LOCK_FILE_NAME, "w", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _elected_sender() -> str:
    """The first machine in the shared `enabled_on`, read before any machine's overrides, so
    two machines that each list themselves locally cannot both send; "" when it lists none."""
    from ..taskrun.config import _strings, config_path

    try:
        raw = json.loads(config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    shared = raw.get("enabled_on") if isinstance(raw, dict) else None
    names = _strings(value=shared)
    return names[0] if names else ""


def _settings() -> tuple[RunnerConfig | None, str]:
    """The runner settings, else None and why there are none."""
    from ..taskrun.config import RunnerConfigError, load_config

    try:
        config = load_config()
    except RunnerConfigError as problem:
        return None, f"notify off: {problem}"
    return config, "" if config is not None else OFF_NO_SETTINGS


def _why_not_sender(*, config: RunnerConfig) -> str:
    """Why this machine does not send; "" when it does. The sender is the first machine in
    `enabled_on`, so two listed machines never both send."""
    from ..task.store import machine_name

    if _elected_sender() != machine_name():
        return OFF_OTHER_MACHINE
    return "" if config.notify_command else OFF_NO_COMMAND


def _filled(*, now: datetime, is_sender: bool, is_message_near: bool) -> FillReport:
    """The notes pass; when it fails the message still goes out, from the notes on file."""
    try:
        return refresh_notes(now=now, is_sender=is_sender, is_message_near=is_message_near)
    except Exception as failure:  # noqa: BLE001 - notes are extra; the message must be sent.
        return FillReport(problems=(f"notes failed: {failure}",))


def _send(*, config: RunnerConfig, now: datetime) -> NotifyReport:
    """Send the day's message when it is due, and share the state it leaves."""
    from ..task.sync import sync

    report = run_notify(
        compose=lambda: compose_message(now=now),
        now=now,
        sender=command_sender(command=config.notify_command),
        state_path=notify_state_path(),
        digest_hour=config.digest_hour,
    )
    if report.is_state_written:
        sync(paths=(notify_state_path(),), message="notify: state", wait_seconds=0)
    return report


def notify_pass(*, is_dry_run: bool) -> list[str]:
    """One pass: write this machine's notes, then send where this machine is the sender. A dry
    run shows the message from the notes on file, on any machine."""
    now = datetime.now().astimezone()
    if is_dry_run:
        return [compose_message(now=now) or NOTHING]
    config, problem = _settings()
    if config is None:
        return [problem]
    why_not = _why_not_sender(config=config)
    state = load_state(path=notify_state_path())
    with _pass_lock() as is_held:
        if not is_held:
            return [BUSY]
        filled = _filled(
            now=now,
            is_sender=not why_not,
            is_message_near=is_digest_near(now=now, hour=config.digest_hour, state=state),
        )
        report = NotifyReport() if why_not else _send(config=config, now=now)
    return _summary(report=report, filled=filled, why_not=why_not)


def _handle_run(args: argparse.Namespace) -> int:
    for line in notify_pass(is_dry_run=bool(args.dry_run)):
        print(line)
    return EXIT_OK


def register_subcommand(subparsers: argparse._SubParsersAction) -> None:
    """Attach `spine notify` to the CLI."""
    parser = subparsers.add_parser(
        "notify", help="Write notes on each task and send the daily message."
    )
    verbs = parser.add_subparsers(dest="notify_command", metavar="VERB")
    run_parser = verbs.add_parser("run", help="One pass: send what is due.")
    run_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the message as it stands; send and write nothing.",
    )
    run_parser.set_defaults(handler=_handle_run)
