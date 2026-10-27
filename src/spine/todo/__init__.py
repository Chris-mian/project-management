"""Dated todos: what is due today, what is late, what each project still owes."""

from __future__ import annotations

import argparse
import sys

from ..cli import EXIT_OK
from ..constants import TODO_MAX_TITLE_CHARS
from .dates import UnparseableDueDateError, parse_due
from .model import Todo, TodoBucket, UnknownPriorityError, parse_priority
from .store import TodoStore, todos_db_path
from .view import DayGroup, DayView, build_day_view, open_counts_by_project

__all__ = [
    "DayGroup",
    "DayView",
    "Todo",
    "TodoBucket",
    "TodoStore",
    "UnknownPriorityError",
    "UnparseableDueDateError",
    "build_day_view",
    "open_counts_by_project",
    "parse_due",
    "parse_priority",
    "register_subcommand",
    "todos_db_path",
]

EXIT_UNKNOWN_TODO = 4
EXIT_BAD_DUE_DATE = 5
EXIT_EMPTY_TITLE = 6
EXIT_BAD_PRIORITY = 7
FIELD_SEPARATOR = "\t"
NO_DUE_DATE_PLACEHOLDER = "—"


def _handle_add(args: argparse.Namespace) -> int:
    title = " ".join(args.title).strip()[:TODO_MAX_TITLE_CHARS]
    if not title:
        print("a todo needs a title", file=sys.stderr)
        return EXIT_EMPTY_TITLE
    try:
        due = parse_due(text=args.due) if args.due else None
    except UnparseableDueDateError as bad:
        print(str(bad), file=sys.stderr)
        return EXIT_BAD_DUE_DATE
    try:
        priority = parse_priority(text=args.priority)
    except UnknownPriorityError as bad:
        print(str(bad), file=sys.stderr)
        return EXIT_BAD_PRIORITY
    added = TodoStore().add(title=title, due=due, project_slug=args.project, priority=priority)
    print(
        f"{added.todo_id}\t{added.priority}\t{added.due or NO_DUE_DATE_PLACEHOLDER}\t{added.title}"
    )
    return EXIT_OK


def _print_group(*, group: DayGroup) -> None:
    if not group.todos:
        return
    print(f"\n{group.label}")
    for todo in group.todos:
        marker = "x" if todo.is_done else " "
        project = f" [{todo.project_slug}]" if todo.project_slug else ""
        print(
            f"  [{marker}] {todo.todo_id}{FIELD_SEPARATOR}{todo.priority}{FIELD_SEPARATOR}"
            f"{todo.title}{project}"
        )


def _handle_day(args: argparse.Namespace) -> int:
    view = build_day_view(today=args.on)
    for group in view.groups:
        _print_group(group=group)
    print(f"\n{view.overdue_count} overdue, {view.due_today_count} due today")
    return EXIT_OK


def _handle_list(args: argparse.Namespace) -> int:
    for todo in TodoStore().open_todos(project_slug=args.project):
        print(
            FIELD_SEPARATOR.join(
                (
                    todo.todo_id,
                    todo.priority,
                    todo.due or NO_DUE_DATE_PLACEHOLDER,
                    todo.project_slug or NO_DUE_DATE_PLACEHOLDER,
                    todo.title,
                )
            )
        )
    return EXIT_OK


def _report(*, changed: bool, todo_id: str, verb: str) -> int:
    if changed:
        print(f"{verb} {todo_id}")
        return EXIT_OK
    print(f"no todo {todo_id!r}", file=sys.stderr)
    return EXIT_UNKNOWN_TODO


def _handle_done(args: argparse.Namespace) -> int:
    return _report(changed=TodoStore().complete(todo_id=args.id), todo_id=args.id, verb="done")


def _handle_reopen(args: argparse.Namespace) -> int:
    return _report(changed=TodoStore().reopen(todo_id=args.id), todo_id=args.id, verb="reopened")


def _handle_drop(args: argparse.Namespace) -> int:
    return _report(changed=TodoStore().drop(todo_id=args.id), todo_id=args.id, verb="dropped")


def _handle_defer(args: argparse.Namespace) -> int:
    try:
        due = parse_due(text=args.due)
    except UnparseableDueDateError as bad:
        print(str(bad), file=sys.stderr)
        return EXIT_BAD_DUE_DATE
    changed = TodoStore().defer(todo_id=args.id, due=due)
    return _report(changed=changed, todo_id=args.id, verb=f"moved to {due or 'no date'}")


def _handle_priority(args: argparse.Namespace) -> int:
    try:
        priority = parse_priority(text=args.level)
    except UnknownPriorityError as bad:
        print(str(bad), file=sys.stderr)
        return EXIT_BAD_PRIORITY
    changed = TodoStore().prioritize(todo_id=args.id, priority=priority)
    return _report(changed=changed, todo_id=args.id, verb=f"set {priority} on")


def _register_add(verbs: argparse._SubParsersAction) -> None:
    adder = verbs.add_parser("add", help="Capture a todo, optionally due on a day.")
    adder.add_argument("title", nargs="+")
    adder.add_argument("--due", default=None, help="ISO date, M/D, today, tomorrow, or a weekday.")
    adder.add_argument("--project", default=None, help="Registered project slug.")
    adder.add_argument("--priority", default=None, help="P0 (most urgent) to P3; default P2.")
    adder.set_defaults(handler=_handle_add)


def _register_reads(verbs: argparse._SubParsersAction) -> None:
    day = verbs.add_parser("day", help="What is overdue, due today, and due this week.")
    day.add_argument("--on", default=None, help="Treat this ISO date as today.")
    day.set_defaults(handler=_handle_day)

    lister = verbs.add_parser("list", help="Every open todo, soonest first.")
    lister.add_argument("--project", default=None)
    lister.set_defaults(handler=_handle_list)


def _register_writes(verbs: argparse._SubParsersAction) -> None:
    for verb, help_text, handler in (
        ("done", "Mark a todo complete.", _handle_done),
        ("reopen", "Undo a done or dropped todo.", _handle_reopen),
        ("drop", "Retire a todo without doing it.", _handle_drop),
    ):
        parser = verbs.add_parser(verb, help=help_text)
        parser.add_argument("--id", required=True)
        parser.set_defaults(handler=handler)

    deferrer = verbs.add_parser("defer", help="Move a todo to another day.")
    deferrer.add_argument("--id", required=True)
    deferrer.add_argument("--due", required=True)
    deferrer.set_defaults(handler=_handle_defer)

    prioritizer = verbs.add_parser("priority", help="Set a todo's priority, P0 to P3.")
    prioritizer.add_argument("--id", required=True)
    prioritizer.add_argument("--level", required=True)
    prioritizer.set_defaults(handler=_handle_priority)


def register_subcommand(subparsers: argparse._SubParsersAction) -> None:
    """Attach `spine todo` to the CLI."""
    parser = subparsers.add_parser("todo", help="Dated todos, by day and by project.")
    verbs = parser.add_subparsers(dest="todo_command", metavar="VERB")
    _register_add(verbs)
    _register_reads(verbs)
    _register_writes(verbs)
