"""Tell Chris about work without being asked: one message when approved work stalls, and one
morning message a day. Only the machine the runner runs on sends (`enabled_on`), with the
command the runner settings name in `notify_command`."""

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
from .run import Morning, NotifyReport, run_notify
from .sender import command_sender
from .state import notify_state_path

if TYPE_CHECKING:
    from ..taskrun.config import RunnerConfig

__all__ = ["NotifyReport", "notify_pass", "register_subcommand", "run_notify"]

OFF_NO_SETTINGS = "notify off: no runner settings"
OFF_OTHER_MACHINE = "notify off on this machine (not the first machine in the shared enabled_on)"
BUSY = "notify: another pass is running on this machine"
OFF_NO_COMMAND = "notify off: the runner settings name no notify_command"
MORNING_MODULE = "spine.lead.briefing"
MORNING_FUNCTION = "morning_briefing"


def _morning() -> Morning | None:
    """The lead's morning briefing when it is installed; None means the stalled-work digest."""
    try:
        module = __import__(MORNING_MODULE, fromlist=[MORNING_FUNCTION])
    except ImportError:
        return None
    briefing = getattr(module, MORNING_FUNCTION, None)
    if briefing is None:
        return None
    return lambda now: briefing(now=now)


def _summary(*, report: NotifyReport, is_dry_run: bool) -> list[str]:
    lines = []
    for label, text in (("stall message", report.stall_text), ("morning", report.digest_text)):
        if text:
            lines.append(f"{label}{' (dry run)' if is_dry_run else ''}:\n{text}")
    lines += [f"send failed: {failure}" for failure in report.failures]
    return lines or ["nothing to send"]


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


def _elected_sender(*, fallback: tuple[str, ...]) -> str:
    """The first machine in the shared `enabled_on`, read before any machine's overrides, so
    two machines that each list themselves locally cannot both send."""
    from ..taskrun.config import config_path

    try:
        raw = json.loads(config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    shared = raw.get("enabled_on") if isinstance(raw, dict) else None
    names = [name for name in shared if isinstance(name, str)] if isinstance(shared, list) else []
    chosen = names or list(fallback)
    return chosen[0] if chosen else ""


def _sender_config() -> tuple[RunnerConfig | None, str]:
    """The runner settings when this machine is the one sender, else None and why not. The
    sender is the first machine in `enabled_on`, so two listed machines never both send."""
    from ..task.store import machine_name
    from ..taskrun.config import RunnerConfigError, load_config

    try:
        config = load_config()
    except RunnerConfigError as problem:
        return None, f"notify off: {problem}"
    if config is None:
        return None, OFF_NO_SETTINGS
    if _elected_sender(fallback=config.enabled_on) != machine_name():
        return None, OFF_OTHER_MACHINE
    if not config.notify_command:
        return None, OFF_NO_COMMAND
    return config, ""


def notify_pass(*, is_dry_run: bool) -> list[str]:
    """One pass where this machine is the sender; otherwise one line saying why not."""
    from ..task.sync import sync
    from ..taskboard.board import load_board

    config, why_not = _sender_config()
    if config is None:
        return [why_not]
    with _pass_lock() as is_held:
        if not is_held:
            return [BUSY]
        report = run_notify(
            board=load_board(),
            now=datetime.now().astimezone(),
            sender=command_sender(command=config.notify_command),
            state_path=notify_state_path(),
            digest_hour=config.digest_hour,
            morning=_morning(),
            is_dry_run=is_dry_run,
        )
    if report.is_state_written:
        sync(paths=(notify_state_path(),), message="notify: state", wait_seconds=0)
    return _summary(report=report, is_dry_run=is_dry_run)


def _handle_run(args: argparse.Namespace) -> int:
    for line in notify_pass(is_dry_run=bool(args.dry_run)):
        print(line)
    return EXIT_OK


def register_subcommand(subparsers: argparse._SubParsersAction) -> None:
    """Attach `spine notify` to the CLI."""
    parser = subparsers.add_parser(
        "notify", help="Message Chris about stalled work and send the morning message."
    )
    verbs = parser.add_subparsers(dest="notify_command", metavar="VERB")
    run_parser = verbs.add_parser("run", help="One pass: send what is due.")
    run_parser.add_argument(
        "--dry-run", action="store_true", help="Print what would be sent; send and write nothing."
    )
    run_parser.set_defaults(handler=_handle_run)
