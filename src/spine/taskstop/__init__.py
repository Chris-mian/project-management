"""The Stop hook's helper: keep the task record fresh and the final reply readable.

`spine taskstop check` reads the Stop hook input on stdin and prints either nothing or
`{"decision": "block", "reason": …}`. It blocks at most once per turn, only where the card
gate's `enforcement` refuses (an attended terminal or task-pinned session that started after
the gate was switched on), never with `SPINE_TASK_GATE=off`, and stays silent on any internal
error.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from .. import paths as spine_paths
from ..cli import EXIT_OK
from ..constants import (
    SPINE_DISABLED_ENV_VAR,
    SPINE_TASK_GATE_ENV_VAR,
    SPINE_TASK_ID_ENV_VAR,
    TASK_GATE_OFF_VALUE,
    TASK_SECTION_LOG,
    TASK_STOP_MIN_TOOL_CALLS_WITH_TASK,
    TASK_STOP_MIN_TOOL_CALLS_WITHOUT_TASK,
)
from ..guard.card import enforcement
from ..task.model import Task
from ..task.store import SessionTasks, TaskStore
from .limits import (
    BLOCK_MARKER_DIR_NAME,
    BLOCK_MARKER_SUFFIX,
    STEP_ENTRY_TOLERANCE_SECONDS,
    STEP_LOG_EVENT,
)
from .reply import load_asked_words, reply_problems
from .transcript import EMPTY_TURN, TurnTail, parse_stamp, read_turn_tail

__all__ = ["StopContext", "decide", "register_subcommand"]

DECISION_BLOCK = "block"
# `- <timestamp> step <step>`, as `Task.with_log_entry(event=f"step {task.step}")` writes it.
STEP_LOG_LINE = re.compile(rf"^-\s+(?P<stamp>\S+)\s+{STEP_LOG_EVENT}(?:\s+\S+)?$")
INPUT_STOP_HOOK_ACTIVE = "stop_hook_active"
INPUT_SESSION_ID = "session_id"
INPUT_TRANSCRIPT_PATH = "transcript_path"
INPUT_LAST_ASSISTANT_MESSAGE = "last_assistant_message"
UNSAFE_FILE_NAME_CHARACTERS = re.compile(r"[^A-Za-z0-9_.-]")


@dataclass(frozen=True)
class StopContext:
    """What one Stop decision looks at."""

    session_id: str | None
    task: Task | None
    is_session_waived: bool
    turn: TurnTail
    reply: str
    closed_task: Task | None = None


def _transcript_path(*, payload: Mapping[str, object]) -> str | None:
    """The payload's transcript path, or None when it is missing or not a string."""
    transcript = payload.get(INPUT_TRANSCRIPT_PATH)
    return transcript if isinstance(transcript, str) and transcript else None


def is_enforced(*, payload: Mapping[str, object], environ: Mapping[str, str]) -> bool:
    """True only when the hook is on and the card gate would refuse this session."""
    if payload.get(INPUT_STOP_HOOK_ACTIVE) is True or environ.get(SPINE_DISABLED_ENV_VAR):
        return False
    if environ.get(SPINE_TASK_GATE_ENV_VAR, "").strip().lower() == TASK_GATE_OFF_VALUE:
        return False
    return enforcement(environ=environ, transcript=_transcript_path(payload=payload)).refuses


def _bound_task(*, task_id: str | None) -> Task | None:
    """The session's task file, open or closed, or None when there is none."""
    return TaskStore().get(task_id=task_id) if task_id else None


def build_context(
    *, payload: Mapping[str, object], environ: Mapping[str, str], session_override: str | None
) -> StopContext:
    """Gather the session's task, this turn's tool calls and the final reply."""
    raw_session = session_override or payload.get(INPUT_SESSION_ID)
    session_id = str(raw_session) if raw_session else None
    sessions = SessionTasks() if session_id else None
    bound_id = sessions.current(session_id=session_id) if sessions and session_id else None
    transcript = _transcript_path(payload=payload)
    turn = read_turn_tail(transcript_path=Path(transcript)) if transcript else EMPTY_TURN
    reply = payload.get(INPUT_LAST_ASSISTANT_MESSAGE)
    bound = _bound_task(task_id=environ.get(SPINE_TASK_ID_ENV_VAR) or bound_id)
    return StopContext(
        session_id=session_id,
        task=bound if bound is not None and bound.is_open else None,
        closed_task=bound if bound is not None and not bound.is_open else None,
        is_session_waived=bool(
            sessions and session_id and sessions.is_waived(session_id=session_id)
        ),
        turn=turn,
        reply=reply if isinstance(reply, str) else "",
    )


def _last_step_at(*, task: Task) -> datetime | None:
    """When the newest `spine task step` entry in the task's Log was written, or None."""
    latest: datetime | None = None
    for line in task.section(name=TASK_SECTION_LOG).splitlines():
        match = STEP_LOG_LINE.match(line.strip())
        if match is None:
            continue
        stamp = parse_stamp(value=match.group("stamp"))
        if stamp is not None and (latest is None or stamp > latest):
            latest = stamp
    return latest


def _is_stale(*, task: Task, turn: TurnTail) -> bool:
    """True when the task's Log has no `spine task step` entry from this turn.

    Other writes (go, feedback, taskfresh) do not count. An unknown turn start is not stale.
    """
    if turn.started_at is None:
        return False
    stepped_at = _last_step_at(task=task)
    if stepped_at is None:
        return True
    tolerance = timedelta(seconds=STEP_ENTRY_TOLERANCE_SECONDS)
    return stepped_at + tolerance < turn.started_at


def stale_task_reason(*, context: StopContext) -> str | None:
    """Check (a): a turn that did work but did not run `spine task step`."""
    task = context.task
    calls = context.turn.tool_calls
    if task is None or calls < TASK_STOP_MIN_TOOL_CALLS_WITH_TASK:
        return None
    if not _is_stale(task=task, turn=context.turn):
        return None
    return (
        f"This turn made {calls} tool calls but task {task.task_id} ({task.title}) was not "
        + "updated. Before you finish, record where it stands: "
        + f'`spine task step --id {task.task_id} --result "<what is done so far>"`, adding '
        + '`--missing "<what is left>"`, `--step <step>` or `--pr <url>` when they changed. '
        + "Then finish your turn in one line."
    )


def missing_card_reason(*, context: StopContext) -> str | None:
    """Check (b): real work in a session with no task on record."""
    calls = context.turn.tool_calls
    if context.task is not None or context.is_session_waived or not context.session_id:
        return None
    if calls < TASK_STOP_MIN_TOOL_CALLS_WITHOUT_TASK:
        return None
    session = context.session_id
    closed = context.closed_task
    if closed is not None:
        return (
            f"This turn made {calls} tool calls and this session's task {closed.task_id} is "
            + f"already {closed.step}. If this work continues that task, run "
            + f"`spine task reopen --id {closed.task_id}`. If it is new work, write the card "
            + f'for Chris and run `spine task start --session {session} "<title>"`. '
            + "Then finish your turn in one line."
        )
    return (
        f"This turn made {calls} tool calls and this session has no task on record. Write the "
        + "card for Chris, then run "
        + f'`spine task start --session {session} "<title>"` and '
        + "`spine task card --id <the id it printed> --stdin` with the card on stdin. "
        + f'If Chris already said "no card" for this work, run `spine task waive --session {session}`.'
    )


def reply_reason(*, context: StopContext) -> str | None:
    """Check (c): the final reply fails one of the readability patterns."""
    if not context.reply.strip():
        return None
    words = load_asked_words(path=spine_paths.asked_about_words_path())
    problems = reply_problems(text=context.reply, asked_words=words)
    if not problems:
        return None
    listed = "\n".join(f"- {problem}" for problem in problems)
    return (
        "Rewrite your last reply so the clean version is the last thing on screen. "
        + f"It failed the reply check:\n{listed}"
    )


def _marker_path(*, session_id: str) -> Path:
    safe_name = UNSAFE_FILE_NAME_CHARACTERS.sub("_", session_id)
    return spine_paths.spine_home() / BLOCK_MARKER_DIR_NAME / f"{safe_name}{BLOCK_MARKER_SUFFIX}"


def _already_blocked(*, context: StopContext) -> bool:
    if not context.session_id or not context.turn.turn_id:
        return False
    try:
        marker = _marker_path(session_id=context.session_id).read_text(encoding="utf-8")
    except OSError:
        return False
    return marker.strip() == context.turn.turn_id


def _remember_block(*, context: StopContext) -> None:
    if not context.session_id or not context.turn.turn_id:
        return
    marker = _marker_path(session_id=context.session_id)
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(context.turn.turn_id, encoding="utf-8")
    except OSError:
        pass


def decide(
    *,
    payload: Mapping[str, object],
    environ: Mapping[str, str],
    session_override: str | None = None,
) -> str | None:
    """The block reason for this Stop, or None to let the turn end. First failed check wins."""
    if not is_enforced(payload=payload, environ=environ):
        return None
    context = build_context(payload=payload, environ=environ, session_override=session_override)
    if _already_blocked(context=context):
        return None
    for check in (stale_task_reason, missing_card_reason, reply_reason):
        reason = check(context=context)
        if reason is not None:
            _remember_block(context=context)
            return reason
    return None


def _read_payload(*, raw: str) -> dict[str, object]:
    try:
        parsed = json.loads(raw)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _handle_check(args: argparse.Namespace) -> int:
    try:
        payload = _read_payload(raw=sys.stdin.read())
        reason = decide(payload=payload, environ=os.environ, session_override=args.session)
    except Exception as error:  # noqa: BLE001 - a hook problem must never block a turn
        print(f"spine taskstop: {error}", file=sys.stderr)
        return EXIT_OK
    if reason is not None:
        print(json.dumps({"decision": DECISION_BLOCK, "reason": reason}))
    return EXIT_OK


def register_subcommand(subparsers: argparse._SubParsersAction) -> None:
    """Attach `spine taskstop` to the CLI."""
    parser = subparsers.add_parser("taskstop", help="Stop hook checks for the task ledger.")
    verbs = parser.add_subparsers(dest="taskstop_command", metavar="VERB")
    checker = verbs.add_parser(
        "check", help="Read Stop hook JSON on stdin; print a block decision or nothing."
    )
    checker.add_argument("--session", default=None, help="Overrides the input's session_id.")
    checker.set_defaults(handler=_handle_check)
