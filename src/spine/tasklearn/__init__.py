"""`spine tasklearn`: card templates that learn from Chris's corrections, per kind of task."""

from __future__ import annotations

import argparse
import sys

from ..cli import EXIT_OK
from ..task.store import TaskLockTimeoutError
from .card import CardTemplate, RecentEntry, default_card_text, parse_card, render_card
from .judge import ModelCorrectionJudge, SameCorrectionJudge
from .learn import (
    CARD_KINDS,
    CardChange,
    ChecklistLineError,
    LearnResult,
    UnknownCardError,
    apply_feedback,
    learn_lock,
    undo_permanent_line,
)
from .ledger import LearnLedger

__all__ = [
    "CARD_KINDS",
    "CardChange",
    "CardTemplate",
    "ChecklistLineError",
    "LearnLedger",
    "LearnResult",
    "ModelCorrectionJudge",
    "RecentEntry",
    "SameCorrectionJudge",
    "UnknownCardError",
    "apply_feedback",
    "default_card_text",
    "parse_card",
    "register_subcommand",
    "render_card",
    "undo_permanent_line",
]

EXIT_UNKNOWN_KIND = 4
EXIT_BAD_LINE = 5
EXIT_LOCKED = 8
DRY_RUN_NOTE = "dry run: nothing written"


def _print_result(*, result: LearnResult, is_dry_run: bool) -> None:
    for change in result.changes:
        print(change.render())
    for note in result.notes:
        print(note, file=sys.stderr)
    summary = f"{result.filed} feedback line(s) read; {len(result.changes)} card change(s)"
    print(f"{summary}; {DRY_RUN_NOTE}" if is_dry_run else summary, file=sys.stderr)
    if result.sync_reason:
        print(f"sync: {result.sync_reason}", file=sys.stderr)


def _handle_apply(args: argparse.Namespace) -> int:
    try:
        with learn_lock():
            result = apply_feedback(judge=ModelCorrectionJudge(), is_dry_run=args.dry_run)
    except TaskLockTimeoutError as failure:
        print(str(failure), file=sys.stderr)
        return EXIT_LOCKED
    _print_result(result=result, is_dry_run=args.dry_run)
    return EXIT_OK


def _handle_undo(args: argparse.Namespace) -> int:
    try:
        with learn_lock():
            removed = undo_permanent_line(kind=args.kind, line_number=args.line)
    except UnknownCardError as failure:
        print(str(failure), file=sys.stderr)
        return EXIT_UNKNOWN_KIND
    except ChecklistLineError as failure:
        print(str(failure), file=sys.stderr)
        return EXIT_BAD_LINE
    except TaskLockTimeoutError as failure:
        print(str(failure), file=sys.stderr)
        return EXIT_LOCKED
    print(f"removed from {args.kind}: {removed}")
    return EXIT_OK


def register_subcommand(subparsers: argparse._SubParsersAction) -> None:
    """Attach `spine tasklearn` to the CLI."""
    parser = subparsers.add_parser(
        "tasklearn", help="File card feedback into each kind's card template."
    )
    parser.set_defaults(handler=lambda _args: parser.print_help() or EXIT_OK)
    verbs = parser.add_subparsers(dest="tasklearn_command", metavar="VERB")

    apply = verbs.add_parser("apply", help="File every new Feedback line from the task files.")
    apply.add_argument("--dry-run", action="store_true", help="Print the changes; write nothing.")
    apply.set_defaults(handler=_handle_apply)

    undo = verbs.add_parser("undo", help="Remove a Permanent checklist line for good.")
    # No argparse `choices`: an unknown kind must exit EXIT_UNKNOWN_KIND, not argparse's 2.
    undo.add_argument("--kind", required=True, help=f"One of: {', '.join(CARD_KINDS)}.")
    undo.add_argument("--line", required=True, type=int, help="Line number, counting from 1.")
    undo.set_defaults(handler=_handle_undo)
