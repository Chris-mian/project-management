"""The card gate: no file edit or agent launch until the session's task has a card on record.

Called from `hooks/spine-task-gate.sh` on PreToolUse. Only an attended interactive terminal
session (or one pinned to a task with `SPINE_TASK_ID`) that started after the gate was
installed is refused; everyone else gets one warning line and goes ahead. Reading is never
gated, and any doubt or internal error allows.
"""

from __future__ import annotations

import fnmatch
import json
import os
import tomllib
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .. import paths as spine_paths
from ..constants import (
    CLAUDE_CODE_ATTENDED_VALUE,
    CLAUDE_CODE_ENTRYPOINT_ENV_VAR,
    CLAUDE_CODE_INTERACTIVE_ENTRYPOINT,
    CLAUDE_CODE_SESSION_ATTENDED_ENV_VAR,
    REGISTRY_KEY_DOCS_DIR,
    REGISTRY_KEY_MUST_READ,
    REGISTRY_PROJECTS_TABLE,
    SPINE_DISABLED_ENV_VAR,
    SPINE_TASK_GATE_ENV_VAR,
    SPINE_TASK_ID_ENV_VAR,
    TASK_CLOSED_STEPS,
    TASK_GATE_EXEMPT_AGENT_TYPES,
    TASK_GATE_EXEMPT_PATH_FRAGMENTS,
    TASK_GATE_EXEMPT_PATH_GLOBS,
    TASK_GATE_OFF_VALUE,
    TASK_SIZE_BIG,
    TASK_SIZE_TINY,
)
from ..task.model import Task
from ..task.store import SessionTasks, TaskStore
from .checks import ALLOWED, GuardVerdict

# Local until the lead moves them into constants.py (listed in this unit's outOfScope).
GATED_EDIT_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
# "Task" is the Agent tool's older name.
GATED_AGENT_TOOLS = frozenset({"Agent", "Task", "Workflow"})
READ_TOOL_NAME = "Read"
# How much of the end of the transcript the must-read check scans.
TRANSCRIPT_TAIL_BYTES = 8 * 1024 * 1024
GLOB_CHARACTERS = frozenset("*?[")

WARNING_PREFIX = "card gate, warning only"


@dataclass(frozen=True, slots=True)
class Enforcement:
    """Whether a failed check refuses, and if not, why it only warns."""

    refuses: bool
    reason_for_warning: str = ""


# ---- what the gate looks at ---------------------------------------------------------------


def is_exempt_path(*, path: str) -> bool:
    """Scratch, temp, memory, plan and task files never need a card."""
    if not path:
        return False
    expanded = Path(path).expanduser()
    candidates = {os.path.abspath(expanded), str(expanded.resolve(strict=False))}
    for candidate in candidates:
        if any(fragment in candidate for fragment in TASK_GATE_EXEMPT_PATH_FRAGMENTS):
            return True
        if any(fnmatch.fnmatch(candidate, pattern) for pattern in TASK_GATE_EXEMPT_PATH_GLOBS):
            return True
    tasks_dir = spine_paths.tasks_dir().expanduser().resolve(strict=False)
    resolved = expanded.resolve(strict=False)
    return resolved == tasks_dir or tasks_dir in resolved.parents


def gate_since() -> datetime | None:
    """When the gate was installed, from TASK_GATE_SINCE; None when absent or unreadable.

    The file holds an ISO-8601 time or epoch seconds. A time without a zone is local time.
    """
    since_path = spine_paths.task_gate_since_path()
    if not since_path.is_file():
        return None
    text = since_path.read_text(encoding="utf-8").strip()
    if not text:
        return None
    try:
        return datetime.fromtimestamp(float(text)).astimezone()
    except ValueError:
        pass
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.astimezone()


def transcript_birth_time(*, transcript: str | None) -> datetime | None:
    """When the session's transcript file was created; None when that cannot be known."""
    if not transcript:
        return None
    try:
        stat = Path(transcript).expanduser().stat()
    except OSError:
        return None
    birth = getattr(stat, "st_birthtime", None)
    if not birth:
        return None
    return datetime.fromtimestamp(birth).astimezone()


def enforcement(*, environ: Mapping[str, str], transcript: str | None) -> Enforcement:
    """Refuse only attended terminal sessions (or task-pinned ones) newer than the gate."""
    pinned = bool(environ.get(SPINE_TASK_ID_ENV_VAR))
    attended_terminal = (
        environ.get(CLAUDE_CODE_SESSION_ATTENDED_ENV_VAR) == CLAUDE_CODE_ATTENDED_VALUE
        and environ.get(CLAUDE_CODE_ENTRYPOINT_ENV_VAR) == CLAUDE_CODE_INTERACTIVE_ENTRYPOINT
    )
    if not pinned and not attended_terminal:
        return Enforcement(refuses=False, reason_for_warning="not an attended terminal session")
    since = gate_since()
    if since is None:
        return Enforcement(refuses=False, reason_for_warning="the gate is not switched on yet")
    born = transcript_birth_time(transcript=transcript)
    if born is None:
        return Enforcement(
            refuses=False, reason_for_warning="this session's start time is unknown"
        )
    if born < since:
        return Enforcement(
            refuses=False, reason_for_warning="this session started before the gate"
        )
    return Enforcement(refuses=True)


# ---- the must-read check -------------------------------------------------------------------


def must_read_paths(*, goal: str) -> tuple[str, ...]:
    """The goal's `must_read` paths, read from the registry TOML; () when absent or malformed.

    A relative path is taken from the project's docs dir.
    """
    if not goal:
        return ()
    registry_file = spine_paths.registry_path()
    if not registry_file.is_file():
        return ()
    try:
        with registry_file.open("rb") as handle:
            document = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError):
        return ()
    projects = document.get(REGISTRY_PROJECTS_TABLE)
    table = projects.get(goal) if isinstance(projects, Mapping) else None
    if not isinstance(table, Mapping):
        return ()
    entries = table.get(REGISTRY_KEY_MUST_READ)
    if not isinstance(entries, list):
        return ()
    docs_dir = table.get(REGISTRY_KEY_DOCS_DIR)
    base = Path(docs_dir).expanduser() if isinstance(docs_dir, str) else None
    found: list[str] = []
    for entry in entries:
        if not isinstance(entry, str) or not entry.strip():
            continue
        entry_path = Path(entry.strip()).expanduser()
        if not entry_path.is_absolute() and base is not None:
            entry_path = base / entry_path
        found.append(str(entry_path))
    return tuple(found)


def _tool_uses(*, transcript: Path) -> Iterator[Mapping[str, object]]:
    size = transcript.stat().st_size
    with transcript.open("rb") as handle:
        if size > TRANSCRIPT_TAIL_BYTES:
            handle.seek(size - TRANSCRIPT_TAIL_BYTES)
            handle.readline()
        for raw in handle:
            if f'"{READ_TOOL_NAME}"'.encode() not in raw:
                continue
            try:
                entry = json.loads(raw)
            except ValueError:
                continue
            message = entry.get("message") if isinstance(entry, Mapping) else None
            content = message.get("content") if isinstance(message, Mapping) else None
            if not isinstance(content, list):
                continue
            for block in content:
                if isinstance(block, Mapping) and block.get("type") == "tool_use":
                    yield block


def paths_read(*, transcript: str | None) -> tuple[Path, ...]:
    """Every file this session opened with Read, from the tail of its transcript."""
    if not transcript:
        return ()
    transcript_path = Path(transcript).expanduser()
    if not transcript_path.is_file():
        return ()
    found: list[Path] = []
    for block in _tool_uses(transcript=transcript_path):
        if block.get("name") != READ_TOOL_NAME:
            continue
        tool_input = block.get("input")
        file_path = tool_input.get("file_path") if isinstance(tool_input, Mapping) else None
        if isinstance(file_path, str) and file_path:
            found.append(Path(file_path).expanduser().resolve(strict=False))
    return tuple(found)


def _was_read(*, required: str, read: tuple[Path, ...]) -> bool:
    if GLOB_CHARACTERS & set(required):
        return any(fnmatch.fnmatch(str(path), required) for path in read)
    target = Path(required).resolve(strict=False)
    return any(path == target or target in path.parents for path in read)


def missing_must_reads(*, goal: str, transcript: str | None) -> tuple[str, ...]:
    """The goal's must-read paths this session has not opened."""
    required = must_read_paths(goal=goal)
    if not required:
        return ()
    read = paths_read(transcript=transcript)
    return tuple(path for path in required if not _was_read(required=path, read=read))


# ---- the decision --------------------------------------------------------------------------


def _start_instructions(*, session_id: str | None) -> str:
    session = session_id or "<session id>"
    return (
        "Write the card for Chris in your reply first (Understood, Done means, Plan, "
        + "Won't do, Need from you, Read), then record it:\n"
        + f'  spine task start --session {session} "<title>" --kind <kind> '
        + "--size tiny|small|big [--goal <project>]\n"
        + "  spine task card --id <id printed by start> --stdin   (the card text on stdin)\n"
        + "A lookup or one-line fix is --size tiny and needs no card. A big task also waits "
        + 'for Chris\'s go. Chris can say "no card" to skip the card for this task.'
    )


def _no_task_problem(*, session_id: str | None, detail: str) -> str:
    return f"{detail}, so this needs a card first.\n" + _start_instructions(
        session_id=session_id
    )


def _task_problem(*, task: Task, transcript: str | None) -> str:
    """Why this task does not yet clear the gate, or "" when it does."""
    if task.size == TASK_SIZE_TINY:
        return ""
    label = f"{task.task_id} ({task.title})" if task.title else task.task_id
    if task.size == TASK_SIZE_BIG and not task.go_by:
        if not task.has_card:
            return (
                f"{label} is big and has no card on record. Write the card for Chris, run "
                + f"`spine task card --id {task.task_id} --stdin`, and wait for his go."
            )
        return (
            f"{label} is big and Chris has not said go yet. Wait for his go on the card; "
            + "read-only digging can continue meanwhile."
        )
    if not task.has_card and not task.go_by:
        return (
            f"{label} has no card on record. Write the card for Chris, then run "
            + f"`spine task card --id {task.task_id} --stdin`."
        )
    missing = missing_must_reads(goal=task.goal, transcript=transcript)
    if missing:
        listed = "\n".join(f"  {path}" for path in missing)
        return (
            f"{label}'s card does not pass: goal {task.goal} has must-read files this session "
            + f"has not opened. Read each of these, then update the card's Read line:\n{listed}"
        )
    return ""


def _problem(*, session_id: str | None, environ: Mapping[str, str], transcript: str | None) -> str:
    pinned_id = environ.get(SPINE_TASK_ID_ENV_VAR, "").strip()
    sessions = SessionTasks()
    if session_id and sessions.is_waived(session_id=session_id):
        return ""
    task_id = pinned_id or (sessions.current(session_id=session_id) if session_id else None)
    if not task_id:
        return _no_task_problem(session_id=session_id, detail="No task is bound to this session")
    task = TaskStore().get(task_id=task_id)
    if task is None:
        return _no_task_problem(
            session_id=session_id, detail=f"This session is bound to {task_id}, which has no file"
        )
    if task.is_waived:
        return ""
    if task.step in TASK_CLOSED_STEPS:
        return _no_task_problem(
            session_id=session_id,
            detail=f"This session's task {task_id} is {task.step} (`spine task reopen --id "
            + f"{task_id}` if this is still that task)",
        )
    return _task_problem(task=task, transcript=transcript)


def check_card(
    *,
    session_id: str | None,
    tool: str,
    path: str | None = None,
    agent_type: str | None = None,
    transcript: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> GuardVerdict:
    """Whether this tool call may go ahead without a card, and what to say if not.

    Raises on internal errors; the CLI turns those into an allow with one stderr line.
    """
    env = os.environ if environ is None else environ
    if env.get(SPINE_DISABLED_ENV_VAR):
        return ALLOWED
    if env.get(SPINE_TASK_GATE_ENV_VAR, "").strip().lower() == TASK_GATE_OFF_VALUE:
        return ALLOWED
    if tool not in GATED_EDIT_TOOLS and tool not in GATED_AGENT_TOOLS:
        return ALLOWED
    if agent_type and agent_type in TASK_GATE_EXEMPT_AGENT_TYPES:
        return ALLOWED
    if tool in GATED_EDIT_TOOLS and path and is_exempt_path(path=path):
        return ALLOWED
    problem = _problem(session_id=session_id, environ=env, transcript=transcript)
    if not problem:
        return ALLOWED
    decision = enforcement(environ=env, transcript=transcript)
    if decision.refuses:
        return GuardVerdict(is_allowed=False, message=f"{tool} refused. {problem}")
    first_line = problem.splitlines()[0]
    return GuardVerdict(
        is_allowed=True,
        message=f"{WARNING_PREFIX} ({decision.reason_for_warning}): {first_line}",
    )
