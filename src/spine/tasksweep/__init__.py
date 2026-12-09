"""`spine tasksweep run`: find wants Chris mentioned in passing and suggest them as tasks.

Reads recent Claude Code transcripts, keeps only what Chris typed, asks the model which
sentences are deferred wants with no task, and adds each as a task with step `suggested` and
source `sweep`. No API key, or a failed model call, logs one line and exits 0.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from ..classify.client import ModelUnavailableError
from ..cli import EXIT_OK, EXIT_USAGE
from ..task.store import TaskStore
from .constants import DEFAULT_SINCE, LOG_PREFIX
from .finder import WantFinder
from .memory import SweptMemory
from .sweep import Suggestion, Sweeper, SweepOutcome
from .transcripts import InvalidDurationError, parse_duration, projects_dir

__all__ = ["Suggestion", "SweepOutcome", "Sweeper", "register_subcommand", "run_sweep"]

TABLE_COLUMNS: tuple[str, ...] = ("WHEN", "SESSION", "TITLE", "SENTENCE")
WHEN_FORMAT = "%m-%d %H:%M"
SESSION_ID_DISPLAY_CHARS = 8
TITLE_DISPLAY_CHARS = 48
COLUMN_GAP = "  "
NOTHING_FOUND_LINE = "nothing to suggest"


def log_line(*, text: str) -> None:
    """One line on stderr, which launchd writes to the job's log."""
    print(f"{LOG_PREFIX} {text}", file=sys.stderr)


def _table_rows(*, suggestions: Sequence[Suggestion]) -> list[tuple[str, ...]]:
    return [
        (
            suggestion.want.message.said_at.astimezone().strftime(WHEN_FORMAT),
            suggestion.want.message.session_id[:SESSION_ID_DISPLAY_CHARS],
            suggestion.want.title[:TITLE_DISPLAY_CHARS],
            suggestion.want.sentence,
        )
        for suggestion in suggestions
    ]


def format_table(*, suggestions: Sequence[Suggestion]) -> str:
    """Aligned columns: when, session, title, then Chris's sentence in full."""
    if not suggestions:
        return NOTHING_FOUND_LINE
    rows = [TABLE_COLUMNS, *_table_rows(suggestions=suggestions)]
    widths = [max(len(row[column]) for row in rows) for column in range(len(TABLE_COLUMNS) - 1)]
    return "\n".join(
        COLUMN_GAP.join([*(cell.ljust(width) for cell, width in zip(row, widths)), row[-1]])
        for row in rows
    )


def summary_text(*, outcome: SweepOutcome, is_dry_run: bool) -> str:
    """The one-line report of a run."""
    verb = "would add" if is_dry_run else "added"
    refused = f", {outcome.refused_batches} batch(es) declined" if outcome.refused_batches else ""
    return (
        f"read {outcome.sessions_read} session(s), sent {outcome.messages_sent} message(s), "
        + f"{verb} {len(outcome.suggestions)} suggestion(s){refused}"
    )


def run_sweep(
    *,
    since: str,
    is_dry_run: bool,
    root: Path | None = None,
    client: object | None = None,
) -> int:
    """Run one sweep and report it. Returns 0 when the model is unavailable or fails."""
    sweeper = Sweeper(
        finder=WantFinder(client=client),
        store=TaskStore(),
        memory=SweptMemory(),
        dry_run=is_dry_run,
    )
    try:
        outcome = sweeper.run(root=root or projects_dir(), since=parse_duration(text=since))
    except ModelUnavailableError as failure:
        log_line(text=f"model unavailable, sweep stopped: {failure}")
        return EXIT_OK
    if is_dry_run:
        print(format_table(suggestions=outcome.suggestions))
    log_line(text=summary_text(outcome=outcome, is_dry_run=is_dry_run))
    return EXIT_OK


def _handle_run(args: argparse.Namespace) -> int:
    try:
        parse_duration(text=args.since)
    except InvalidDurationError as problem:
        print(str(problem), file=sys.stderr)
        return EXIT_USAGE
    root = Path(args.projects_dir).expanduser() if args.projects_dir else None
    return run_sweep(since=args.since, is_dry_run=args.dry_run, root=root)


def register_subcommand(subparsers: argparse._SubParsersAction) -> None:
    """Attach `spine tasksweep` to the CLI."""
    parser = subparsers.add_parser(
        "tasksweep", help="Suggest tasks from wants mentioned in passing in transcripts."
    )
    parser.set_defaults(handler=lambda _args: _print_help(parser=parser))
    verbs = parser.add_subparsers(dest="tasksweep_command", metavar="VERB")
    runner = verbs.add_parser("run", help="Sweep recent transcripts once.")
    runner.add_argument("--since", default=DEFAULT_SINCE, help="Window, e.g. 1h or 7d.")
    runner.add_argument(
        "--dry-run", action="store_true", help="Print a table of what would be added; add nothing."
    )
    runner.add_argument(
        "--projects-dir", default=None, help="Transcript root (default ~/.claude/projects)."
    )
    runner.set_defaults(handler=_handle_run)


def _print_help(*, parser: argparse.ArgumentParser) -> int:
    parser.print_help()
    return EXIT_USAGE
