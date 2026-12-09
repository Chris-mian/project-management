"""The task ledger's UserPromptSubmit helper: `spine taskprompt handle` and `asked-word`."""

from __future__ import annotations

import argparse
import json
import os
import sys

from .. import paths as spine_paths
from ..cli import EXIT_OK
from .reading import PromptReading, read_prompt
from .respond import HookOutput, append_line, handle, is_hook_disabled
from .transcript import last_assistant_reply

__all__ = [
    "HookOutput",
    "PromptReading",
    "add_asked_word",
    "handle",
    "last_assistant_reply",
    "read_prompt",
    "register_subcommand",
]

EXIT_BAD_VALUE = 5
COMMENT_PREFIX = "#"


def _handle_prompt(args: argparse.Namespace) -> int:
    """Read the hook JSON on stdin and print what the hook should emit; never fails."""
    if is_hook_disabled(environ=os.environ):
        return EXIT_OK
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        if not isinstance(payload, dict):
            return EXIT_OK
        output = handle(payload=payload, session_override=args.session).render()
    except Exception as failure:  # noqa: BLE001 - a hook problem must never block a prompt
        print(f"spine taskprompt: {failure}", file=sys.stderr)
        return EXIT_OK
    if output:
        print(output)
    return EXIT_OK


def add_asked_word(*, word: str) -> bool:
    """Add a word to the asked-about words file; False when it was already listed."""
    path = spine_paths.asked_about_words_path()
    listed = (
        {
            line.strip().lower()
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith(COMMENT_PREFIX)
        }
        if path.is_file()
        else set()
    )
    if word.lower() in listed:
        return False
    append_line(path=path, line=word)
    return True


def _handle_asked_word(args: argparse.Namespace) -> int:
    word = " ".join(args.add.split())
    if not word:
        print("give a word or label to add", file=sys.stderr)
        return EXIT_BAD_VALUE
    is_added = add_asked_word(word=word)
    print(f"added {word}" if is_added else f"already listed: {word}")
    return EXIT_OK


def register_subcommand(subparsers: argparse._SubParsersAction) -> None:
    """Attach `spine taskprompt` to the CLI."""
    parser = subparsers.add_parser("taskprompt", help="Prompt hook helper for the task ledger.")
    verbs = parser.add_subparsers(dest="taskprompt_command", metavar="VERB")

    handler = verbs.add_parser("handle", help="Read UserPromptSubmit JSON on stdin; print output.")
    handler.add_argument("--session", default=None, help="Overrides the input's session_id.")
    handler.set_defaults(handler=_handle_prompt)

    asked = verbs.add_parser("asked-word", help="Add a word the reply check should flag.")
    asked.add_argument("--add", required=True, metavar="WORD")
    asked.set_defaults(handler=_handle_asked_word)
