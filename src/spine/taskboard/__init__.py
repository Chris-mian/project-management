"""The task board: `spine taskboard` in the terminal, and the data the dashboard draws."""

from __future__ import annotations

import argparse
import json
import sys

from ..cli import EXIT_OK
from .board import (
    GROUP_LABELS,
    Board,
    BoardGroup,
    BoardRow,
    KindFeedback,
    build_board,
    load_board,
)
from .render import render_board

__all__ = [
    "GROUP_LABELS",
    "Board",
    "BoardGroup",
    "BoardRow",
    "KindFeedback",
    "build_board",
    "load_board",
    "register_subcommand",
    "render_board",
]


def _handle_board(args: argparse.Namespace) -> int:
    board = load_board()
    if args.json:
        print(json.dumps(board.as_dict(), indent=2))
    else:
        print(render_board(board=board, show_all=args.all))
    for problem in board.problems:
        print(problem, file=sys.stderr)
    return EXIT_OK


def register_subcommand(subparsers: argparse._SubParsersAction) -> None:
    """Attach `spine taskboard` to the CLI."""
    parser = subparsers.add_parser("taskboard", help="Every task by group: what needs you first.")
    parser.add_argument("--json", action="store_true", help="The same data as /api/tasks.")
    parser.add_argument("--all", action="store_true", help="Show folded groups row by row.")
    parser.set_defaults(handler=_handle_board)
