"""The card gate: no file edit or agent launch until the session's task has a card on record.

Called from `hooks/spine-task-gate.sh` on PreToolUse. Only an attended interactive terminal
session (or one pinned to a task with `SPINE_TASK_ID`) that started after the gate was
installed is refused; everyone else gets one warning line and goes ahead. Reading is never
gated, and any doubt or internal error allows.
"""

from __future__ import annotations

import fnmatch
import glob
import json
import os
import tempfile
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
    SPINE_DISABLED_ENV_VAR,
    SPINE_TASK_GATE_ENV_VAR,
    SPINE_TASK_ID_ENV_VAR,
    SUBAGENT_TRANSCRIPT_DIR_NAME,
    SUBAGENT_TRANSCRIPT_PREFIX,
    TASK_CLOSED_STEPS,
    TASK_GATE_EXEMPT_AGENT_TYPES,
    TASK_GATE_EXEMPT_PATH_FRAGMENTS_ANYWHERE,
    TASK_GATE_EXEMPT_PATH_GLOBS,
    TASK_GATE_OFF_VALUE,
    TASK_GATE_TEMP_ROOTS,
    TASK_SIZE_BIG,
    TASK_SIZE_TINY,
    TASK_STEP_DONE,
    TRANSCRIPT_FILE_SUFFIX,
)
from ..task.model import Task
from ..task.store import SessionTasks, TaskStore
from .checks import ALLOWED, GuardVerdict

# Local until the lead moves them into constants.py (listed in this unit's outOfScope).
GATED_EDIT_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
# "Task" is the Agent tool's older name.
GATED_AGENT_TOOLS = frozenset({"Agent", "Task", "Workflow"})
READ_TOOL_NAME = "Read"
# How much of the end of the transcript the must-read check scans before a full scan.
TRANSCRIPT_TAIL_BYTES = 8 * 1024 * 1024
# How many opening lines the session-start lookup scans for a `timestamp`.
TRANSCRIPT_HEAD_LINES = 200
GLOB_CHARACTERS = frozenset("*?[")

WARNING_PREFIX = "card gate, warning only"


@dataclass(frozen=True, slots=True)
class Enforcement:
    """Whether a failed check refuses, and if not, why it only warns."""

    refuses: bool
    reason_for_warning: str = ""


# ---- what the gate looks at ---------------------------------------------------------------


def _is_under(*, path: Path, root: Path) -> bool:
    """Whether `path` is `root` or sits inside it."""
    return path == root or root in path.parents


def _is_under_temp_root(*, resolved: Path) -> bool:
    """Whether a resolved path sits under a system temp directory."""
    roots = (*TASK_GATE_TEMP_ROOTS, tempfile.gettempdir())
    return any(_is_under(path=resolved, root=Path(root).resolve(strict=False)) for root in roots)


def is_exempt_path(*, path: str) -> bool:
    """Scratch, temp, memory, plan and task files never need a card."""
    if not path:
        return False
    expanded = Path(path).expanduser()
    resolved = expanded.resolve(strict=False)
    for candidate in {os.path.abspath(expanded), str(resolved)}:
        if any(fragment in candidate for fragment in TASK_GATE_EXEMPT_PATH_FRAGMENTS_ANYWHERE):
            return True
        if any(fnmatch.fnmatch(candidate, pattern) for pattern in TASK_GATE_EXEMPT_PATH_GLOBS):
            return True
    if _is_under_temp_root(resolved=resolved):
        return True
    tasks_dir = spine_paths.tasks_dir().expanduser().resolve(strict=False)
    return _is_under(path=resolved, root=tasks_dir)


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


def _first_timestamp(*, transcript: Path) -> datetime | None:
    """The `timestamp` of the first transcript line that carries one, within the first lines."""
    with transcript.open("rb") as handle:
        for number, raw in enumerate(handle):
            if number >= TRANSCRIPT_HEAD_LINES:
                return None
            if b'"timestamp"' not in raw:
                continue
            try:
                entry = json.loads(raw)
            except ValueError:
                continue
            value = entry.get("timestamp") if isinstance(entry, Mapping) else None
            if not isinstance(value, str):
                continue
            try:
                parsed = datetime.fromisoformat(value)
            except ValueError:
                continue
            return parsed if parsed.tzinfo is not None else parsed.astimezone()
    return None


def _birth_time(*, transcript: Path) -> datetime | None:
    """The transcript file's creation time where the OS records one (macOS, some BSDs)."""
    birth = getattr(transcript.stat(), "st_birthtime", None)
    if not birth:
        return None
    return datetime.fromtimestamp(birth).astimezone()


def parent_transcript(*, transcript: str | None) -> str | None:
    """The parent session's transcript when `transcript` is a subagent's own file.

    A subagent's file sits somewhere under `<dir>/<session-id>/subagents/` (workflow agents
    nest deeper); when the parent's `<dir>/<session-id>.jsonl` exists it is returned,
    otherwise `transcript` is unchanged.
    """
    if not transcript:
        return transcript
    path = Path(transcript).expanduser()
    if not path.name.startswith(SUBAGENT_TRANSCRIPT_PREFIX) or path.suffix != TRANSCRIPT_FILE_SUFFIX:
        return transcript
    subagents_dir = next(
        (folder for folder in path.parents if folder.name == SUBAGENT_TRANSCRIPT_DIR_NAME), None
    )
    if subagents_dir is None:
        return transcript
    session_dir = subagents_dir.parent
    parent = session_dir.parent / f"{session_dir.name}{TRANSCRIPT_FILE_SUFFIX}"
    try:
        return str(parent) if parent.is_file() else transcript
    except OSError:
        return transcript


def session_start_time(*, transcript: str | None) -> datetime | None:
    """When the session started; None when that cannot be known.

    The first `timestamp` in the transcript (the parent's, for a subagent's transcript),
    else the transcript file's birth time.
    """
    transcript = parent_transcript(transcript=transcript)
    if not transcript:
        return None
    transcript_path = Path(transcript).expanduser()
    try:
        return _first_timestamp(transcript=transcript_path) or _birth_time(
            transcript=transcript_path
        )
    except OSError:
        return None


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
    born = session_start_time(transcript=transcript)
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
    """The goal's must-read paths, as the context layer resolves them; () on any doubt.

    `spine.context.render.must_read_paths` owns the path rules. A failure to import it, load
    the registry or resolve the entries means nothing is required.
    """
    if not goal:
        return ()
    try:
        from ..context.render import must_read_paths as context_must_read_paths
        from ..registry.store import TomlProjectRegistry

        project = TomlProjectRegistry().get(slug=goal)
        if project is None:
            return ()
        return tuple(str(path) for path in context_must_read_paths(project=project))
    except Exception:  # noqa: BLE001 - an unreadable must-read list requires nothing
        return ()


def _transcript_lines(*, transcript: Path, whole: bool) -> Iterator[Mapping[str, object]]:
    """Parsed transcript lines that hold a Read call or a failed result.

    Streams line by line: the last TRANSCRIPT_TAIL_BYTES only, or the whole file when `whole`.
    """
    size = transcript.stat().st_size
    with transcript.open("rb") as handle:
        if not whole and size > TRANSCRIPT_TAIL_BYTES:
            handle.seek(size - TRANSCRIPT_TAIL_BYTES)
            handle.readline()
        for raw in handle:
            if f'"{READ_TOOL_NAME}"'.encode() not in raw and b'"is_error"' not in raw:
                continue
            try:
                entry = json.loads(raw)
            except ValueError:
                continue
            if isinstance(entry, Mapping):
                yield entry


def _content_blocks(*, entry: Mapping[str, object]) -> Iterator[Mapping[str, object]]:
    message = entry.get("message")
    content = message.get("content") if isinstance(message, Mapping) else None
    if not isinstance(content, list):
        return
    for block in content:
        if isinstance(block, Mapping):
            yield block


def _existing_transcript(*, transcript: str | None) -> Path | None:
    """The transcript to scan (the parent's, for a subagent's file), or None when absent."""
    transcript = parent_transcript(transcript=transcript)
    if not transcript:
        return None
    transcript_path = Path(transcript).expanduser()
    return transcript_path if transcript_path.is_file() else None


def paths_read(*, transcript: str | None, whole: bool = False) -> tuple[Path, ...]:
    """Every path this session read successfully with Read, from its transcript.

    Scans the tail of the transcript, or all of it when `whole`. A Read whose tool_result came
    back with `is_error` (missing file, denied, a directory) does not count. A Read with a
    `limit` still counts as having opened the file.
    """
    transcript_path = _existing_transcript(transcript=transcript)
    if transcript_path is None:
        return ()
    reads: list[tuple[object, Path]] = []
    failed_ids: set[object] = set()
    for entry in _transcript_lines(transcript=transcript_path, whole=whole):
        for block in _content_blocks(entry=entry):
            kind = block.get("type")
            if kind == "tool_result" and block.get("is_error") is True:
                failed_ids.add(block.get("tool_use_id"))
                continue
            if kind != "tool_use" or block.get("name") != READ_TOOL_NAME:
                continue
            tool_input = block.get("input")
            file_path = tool_input.get("file_path") if isinstance(tool_input, Mapping) else None
            if isinstance(file_path, str) and file_path:
                reads.append((block.get("id"), Path(file_path).expanduser().resolve(strict=False)))
    return tuple(
        path for call_id, path in reads if call_id is None or call_id not in failed_ids
    )


def _is_glob(*, entry: str) -> bool:
    return bool(GLOB_CHARACTERS & set(entry))


def _resolved_glob(*, pattern: str) -> str:
    """The pattern with its fixed leading directories resolved (symlinks followed)."""
    parts = Path(pattern).expanduser().parts
    fixed = 0
    while fixed < len(parts) and not _is_glob(entry=parts[fixed]):
        fixed += 1
    if fixed == 0:
        return pattern
    base = Path(*parts[:fixed]).resolve(strict=False)
    return str(base.joinpath(*parts[fixed:]))


def _can_be_read(*, entry: str) -> bool:
    """Whether a must-read entry names something that exists: a path, or a glob with a match."""
    if _is_glob(entry=entry):
        return next(glob.iglob(str(Path(entry).expanduser()), recursive=True), None) is not None
    return Path(entry).expanduser().exists()


def _was_read(*, required: str, read: tuple[Path, ...]) -> bool:
    """A file entry needs that file read; a directory or glob entry, any one file under it."""
    if _is_glob(entry=required):
        patterns = {required, _resolved_glob(pattern=required)}
        return any(fnmatch.fnmatch(str(path), pattern) for path in read for pattern in patterns)
    target = Path(required).expanduser().resolve(strict=False)
    if target.is_dir():
        return any(target in path.parents for path in read)
    return any(path == target for path in read)


def _unread(*, required: tuple[str, ...], read: tuple[Path, ...]) -> tuple[str, ...]:
    return tuple(path for path in required if not _was_read(required=path, read=read))


def _tail_covers_whole(*, transcript: str | None) -> bool:
    """Whether the tail scan already read the entire transcript."""
    transcript_path = _existing_transcript(transcript=transcript)
    return transcript_path is None or transcript_path.stat().st_size <= TRANSCRIPT_TAIL_BYTES


def missing_must_reads(*, goal: str, transcript: str | None) -> tuple[str, ...]:
    """The goal's must-read paths this session has not opened.

    Entries that do not exist (or globs with no match) cannot be read and are skipped. The
    tail of the transcript is scanned first; only when something is still missing is the
    whole transcript scanned.
    """
    required = tuple(path for path in must_read_paths(goal=goal) if _can_be_read(entry=path))
    if not required:
        return ()
    missing = _unread(required=required, read=paths_read(transcript=transcript))
    if not missing or _tail_covers_whole(transcript=transcript):
        return missing
    return _unread(required=missing, read=paths_read(transcript=transcript, whole=True))


# ---- the decision --------------------------------------------------------------------------


def _start_instructions(*, session_id: str | None) -> str:
    session = session_id or "<session id>"
    return (
        "Write the card for Chris in your reply first (Problem, Goal, How, Success "
        + "criteria, Open questions; every fact on it checked), then record it:\n"
        + f'  spine task start --session {session} "<title>" --kind <kind> '
        + "--size tiny|small|big [--goal <project>]\n"
        + "  spine task card --id <id printed by start> --stdin   (the card text on stdin)\n"
        + "A lookup or one-line fix is --size tiny and needs no card. A big task also waits "
        + "for Chris's go, unless his own prompt already asks for exactly this work (see "
        + '`spine task go --help`). Chris can say "no card" to skip the card for this task.'
    )


def _request_go_hint(*, task_id: str, session_id: str | None) -> str:
    """How to record a go from Chris's own words, and when that is not enough."""
    session = session_id or "<session id>"
    return (
        "If one of his last prompts already asks for exactly this work, inside a direction he "
        + "set (fix the findings on his PRs, build the fix he asked for), record go from his "
        + f'words instead: `spine task go --id {task_id} --by request --session {session} --quote "'
        + '<his words, exactly as typed>"`. Never for a change of approach, goals or scope, '
        + "anything sent or posted, a costly run, or a request that reads two ways."
    )


def _no_task_problem(*, session_id: str | None, detail: str) -> str:
    return f"{detail}, so this needs a card first.\n" + _start_instructions(
        session_id=session_id
    )


def _task_problem(*, task: Task, transcript: str | None, session_id: str | None) -> str:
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
            + "read-only digging can continue meanwhile. "
            + _request_go_hint(task_id=task.task_id, session_id=session_id)
        )
    if task.size != TASK_SIZE_BIG and not task.has_card:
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


@dataclass(frozen=True, slots=True)
class _Finding:
    """What the task lookup found: a problem that may refuse, or a notice that only warns."""

    problem: str = ""
    notice: str = ""


CLEAR = _Finding()


def _done_notice(*, task_id: str) -> str:
    return (
        f"this session's task {task_id} is done; run `spine task reopen --id {task_id}` if "
        + "this is still that task, or start a new task with `spine task start`"
    )


def _problem(
    *, session_id: str | None, environ: Mapping[str, str], transcript: str | None
) -> _Finding:
    pinned_id = environ.get(SPINE_TASK_ID_ENV_VAR, "").strip()
    sessions = SessionTasks()
    if session_id and sessions.is_waived(session_id=session_id):
        return CLEAR
    task_id = pinned_id or (sessions.current(session_id=session_id) if session_id else None)
    if not task_id:
        detail = "No task is bound to this session"
        return _Finding(problem=_no_task_problem(session_id=session_id, detail=detail))
    task = TaskStore().get(task_id=task_id)
    if task is None:
        detail = f"This session is bound to {task_id}, which has no file"
        return _Finding(problem=_no_task_problem(session_id=session_id, detail=detail))
    if task.is_waived:
        return CLEAR
    if task.step == TASK_STEP_DONE:
        return _Finding(notice=_done_notice(task_id=task_id))
    if task.step in TASK_CLOSED_STEPS:
        detail = (
            f"This session's task {task_id} is {task.step} (`spine task reopen --id "
            + f"{task_id}` if this is still that task)"
        )
        return _Finding(problem=_no_task_problem(session_id=session_id, detail=detail))
    return _Finding(
        problem=_task_problem(task=task, transcript=transcript, session_id=session_id)
    )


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
    finding = _problem(session_id=session_id, environ=env, transcript=transcript)
    if finding.notice:
        return GuardVerdict(is_allowed=True, message=f"{WARNING_PREFIX}: {finding.notice}")
    if not finding.problem:
        return ALLOWED
    decision = enforcement(environ=env, transcript=transcript)
    if decision.refuses:
        return GuardVerdict(is_allowed=False, message=f"{tool} refused. {finding.problem}")
    first_line = finding.problem.splitlines()[0]
    return GuardVerdict(
        is_allowed=True,
        message=f"{WARNING_PREFIX} ({decision.reason_for_warning}): {first_line}",
    )
