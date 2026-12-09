"""Move the old lists into task files: the sqlite to-dos and the night-shift TASKS.md.

Both commands are safe to run again: an item already imported is skipped. Neither source is
ever modified.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from ..cli import EXIT_ERROR, EXIT_OK
from ..task.model import InvalidTaskValueError, TaskParseError
from ..task.store import TaskLockTimeoutError, TaskStore
from ..todo.store import todos_db_path
from .ledger import ImportItem, ImportOutcome, run_import
from .nightshift import NIGHTSHIFT_DEFAULT_FILE, nightshift_items, parse_nightshift
from .todos import TodoSourceMissingError, read_open_todos, todo_items

FIELD_SEPARATOR = "\t"
IMPORTED_LABEL = "imported"
WOULD_IMPORT_LABEL = "would import"
ALREADY_LABEL = "already"
NO_TASK_YET = "-"

__all__ = ["register_subcommand"]


def _outcome_line(*, outcome: ImportOutcome, dry_run: bool) -> str:
    if outcome.already_imported:
        label, task_id = ALREADY_LABEL, outcome.task_id or NO_TASK_YET
    elif dry_run:
        label, task_id = WOULD_IMPORT_LABEL, NO_TASK_YET
    else:
        label, task_id = IMPORTED_LABEL, outcome.task_id or NO_TASK_YET
    return FIELD_SEPARATOR.join((label, task_id, outcome.item.key, outcome.item.title))


def _summary_line(*, outcomes: Sequence[ImportOutcome], dry_run: bool) -> str:
    new_count = sum(1 for outcome in outcomes if not outcome.already_imported)
    old_count = len(outcomes) - new_count
    verb = WOULD_IMPORT_LABEL if dry_run else IMPORTED_LABEL
    return f"{verb} {new_count}, already imported {old_count}"


def _import_and_report(*, items: Sequence[ImportItem], dry_run: bool) -> int:
    """Run the import, print one line per item and a count; store errors exit 1."""
    try:
        outcomes = run_import(store=TaskStore(), items=items, dry_run=dry_run)
    except (TaskParseError, InvalidTaskValueError, TaskLockTimeoutError, OSError) as failure:
        print(f"import stopped: {failure}", file=sys.stderr)
        return EXIT_ERROR
    for outcome in outcomes:
        print(_outcome_line(outcome=outcome, dry_run=dry_run))
    print(_summary_line(outcomes=outcomes, dry_run=dry_run))
    return EXIT_OK


def _handle_todos(args: argparse.Namespace) -> int:
    try:
        todos = read_open_todos(db_path=todos_db_path())
    except TodoSourceMissingError as missing:
        print(str(missing), file=sys.stderr)
        return EXIT_ERROR
    return _import_and_report(items=todo_items(todos=todos), dry_run=args.dry_run)


def _handle_nightshift(args: argparse.Namespace) -> int:
    path = Path(args.file).expanduser()
    if not path.is_file():
        print(f"no night-shift task file at {path}", file=sys.stderr)
        return EXIT_ERROR
    entries = parse_nightshift(text=path.read_text(encoding="utf-8"))
    return _import_and_report(items=nightshift_items(entries=entries), dry_run=args.dry_run)


def register_subcommand(subparsers: argparse._SubParsersAction) -> None:
    """Attach `spine taskimport` to the CLI."""
    parser = subparsers.add_parser(
        "taskimport", help="Move old to-dos and night-shift lines into task files, once."
    )
    sources = parser.add_subparsers(dest="taskimport_command", metavar="SOURCE")

    todos = sources.add_parser("todos", help="Open rows of the spine to-do store.")
    todos.add_argument("--dry-run", action="store_true", help="Print what would happen only.")
    todos.set_defaults(handler=_handle_todos)

    nightshift = sources.add_parser("nightshift", help="todo and blocked lines of TASKS.md.")
    nightshift.add_argument("--file", default=NIGHTSHIFT_DEFAULT_FILE)
    nightshift.add_argument("--dry-run", action="store_true", help="Print what would happen only.")
    nightshift.set_defaults(handler=_handle_nightshift)
