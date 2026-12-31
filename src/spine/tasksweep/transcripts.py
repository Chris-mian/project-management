"""Messages Chris typed, read from Claude Code transcripts.

Only top-level `<folder>/<session>.jsonl` files are read, so subagent transcripts under
`<folder>/<session>/subagents/` never are. Personal, scratch and temp folders are never opened.
"""

from __future__ import annotations

import json
import os
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ..constants import (
    SESSION_TAIL_MESSAGE_MAX_CHARS,
    SESSION_TAIL_MESSAGES,
    TASK_PROMPT_CAPTURE_PREFIXES,
    TASK_PROMPT_FEEDBACK_PREFIX,
)
from .constants import (
    DEFAULT_CLAUDE_PROJECTS_DIR,
    DOCUMENT_SUFFIXES,
    DOCUMENT_TYPE_PATTERN,
    DURATION_PATTERN,
    DURATION_UNIT_SECONDS,
    ESCAPED_WHITESPACE_PATTERN,
    HEADLESS_ENTRYPOINT_PREFIX,
    HUMAN_ORIGIN_KIND,
    INTERACTIVE_ENTRYPOINTS,
    MACHINE_TEXT_PREFIXES,
    MAX_MAIN_REQUEST_CHARS,
    MAX_MESSAGE_CHARS,
    PERSONAL_FOLDER_PREFIX,
    PICTURE_SUFFIXES,
    PRIVILEGE_PATTERN,
    SCRATCH_FOLDER_MARKER,
    SPINE_CLAUDE_PROJECTS_DIR_ENV_VAR,
    SPLICED_BLOCK_PATTERN,
    SUBAGENTS_DIR_NAME,
    TEMP_FOLDER_PREFIXES,
    TRANSCRIPT_GLOB,
)

USER_ENTRY_TYPE = "user"
ASSISTANT_ENTRY_TYPE = "assistant"
TEXT_BLOCK_TYPE = "text"
TOOL_RESULT_BLOCK_TYPE = "tool_result"
TOOL_USE_BLOCK_TYPE = "tool_use"
DOCUMENT_BLOCK_TYPE = "document"
ALREADY_CAPTURED_PREFIXES: tuple[str, ...] = (
    *TASK_PROMPT_CAPTURE_PREFIXES,
    TASK_PROMPT_FEEDBACK_PREFIX,
)


class ClosedSessionError(Exception):
    """The session holds a privilege stamp, or something that cannot be checked for one."""


class InvalidDurationError(ValueError):
    """A --since value that is not `<n>m`, `<n>h`, `<n>d` or `<n>w`."""


@dataclass(frozen=True, slots=True)
class TypedMessage:
    """One message Chris typed, cleaned of anything the harness spliced into it."""

    message_id: str
    session_id: str
    said_at: datetime
    text: str
    cwd: str


@dataclass(frozen=True, slots=True)
class SessionMessages:
    """A session's first request and the typed messages inside the sweep window."""

    session_id: str
    main_request: str
    messages: tuple[TypedMessage, ...]


@dataclass(frozen=True, slots=True)
class SessionTail:
    """The last things a session's agent said, and whether anything happened after them: a
    message to it, or a tool it ran."""

    messages: tuple[str, ...]
    said_at: datetime
    is_last_word: bool


def parse_duration(*, text: str) -> timedelta:
    """`90m`, `1h`, `7d` or `2w` as a timedelta."""
    match = DURATION_PATTERN.match(text)
    if match is None:
        raise InvalidDurationError(f"expected a duration like 1h or 7d, not {text!r}")
    return timedelta(seconds=int(match.group(1)) * DURATION_UNIT_SECONDS[match.group(2)])


def projects_dir() -> Path:
    """`$SPINE_CLAUDE_PROJECTS_DIR`, else ~/.claude/projects."""
    override = os.environ.get(SPINE_CLAUDE_PROJECTS_DIR_ENV_VAR)
    return Path(override or DEFAULT_CLAUDE_PROJECTS_DIR).expanduser()


def is_excluded_folder(*, name: str) -> bool:
    """Personal, scratch and temp folders are never read."""
    return (
        name.startswith((PERSONAL_FOLDER_PREFIX, *TEMP_FOLDER_PREFIXES))
        or SCRATCH_FOLDER_MARKER in name.lower()
    )


def has_privilege_stamp(*, text: str) -> bool:
    """True when the text carries a privilege stamp anywhere."""
    return PRIVILEGE_PATTERN.search(text) is not None


def transcript_files(*, root: Path, since: datetime) -> tuple[Path, ...]:
    """Session transcripts touched since `since`, outside excluded folders, oldest first."""
    if not root.is_dir():
        return ()
    cutoff = since.timestamp()
    found: list[tuple[float, Path]] = []
    for path in root.glob(TRANSCRIPT_GLOB):
        if SUBAGENTS_DIR_NAME in path.parts or is_excluded_folder(name=path.parent.name):
            continue
        try:
            modified = path.stat().st_mtime
        except OSError:
            continue
        if path.is_file() and modified >= cutoff:
            found.append((modified, path))
    return tuple(path for _, path in sorted(found))


def _entry(*, line: str) -> dict[str, object] | None:
    try:
        entry = json.loads(line)
    except json.JSONDecodeError:
        return None
    return entry if isinstance(entry, dict) else None


def _entries(*, path: Path) -> Iterator[dict[str, object]]:
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            for line in handle:
                entry = _entry(line=line)
                if entry is not None:
                    yield entry
    except OSError:
        return


def _has_document_block(*, value: object) -> bool:
    """A document with its content, at any depth; data that is only labelled one is not."""
    waiting = [value]
    while waiting:
        part = waiting.pop()
        if isinstance(part, list):
            waiting.extend(part)
        elif isinstance(part, dict):
            if part.get("type") == DOCUMENT_BLOCK_TYPE and isinstance(part.get("source"), dict):
                return True
            waiting.extend(part.values())
    return False


def _may_hold_document(*, text: str) -> bool:
    """The text, read as JSON or as lines of it, holds a document, or cannot be read to tell."""
    if DOCUMENT_TYPE_PATTERN.search(text) is None:
        return False
    try:
        return _has_document_block(value=json.loads(text))
    except json.JSONDecodeError:
        pass
    try:
        values = [json.loads(line) for line in text.split("\n") if line.strip()]
    except json.JSONDecodeError:
        return True
    return _has_document_block(value=values)


def _check_unstamped(*, text: str, source: Path) -> None:
    is_stamped = has_privilege_stamp(text=ESCAPED_WHITESPACE_PATTERN.sub(" ", text))
    if is_stamped or _may_hold_document(text=text):
        raise ClosedSessionError(source.name)


def _unstamped_lines(*, path: Path) -> Iterator[str]:
    """The transcript's lines; raises ClosedSessionError at one that is stamped or cannot be
    checked, and OSError when the file cannot be read to its end."""
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            _check_unstamped(text=line, source=path)
            yield line


def _raw_text(*, content: object) -> str | None:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return None
    blocks = [block for block in content if isinstance(block, dict)]
    if any(block.get("type") == TOOL_RESULT_BLOCK_TYPE for block in blocks):
        return None
    return "\n".join(
        str(block.get("text", "")) for block in blocks if block.get("type") == TEXT_BLOCK_TYPE
    )


def _is_typed_by_chris(*, entry: dict[str, object], entrypoint: str) -> bool:
    if entry.get("type") != USER_ENTRY_TYPE:
        return False
    if entry.get("isSidechain") or entry.get("isMeta") or entry.get("isCompactSummary"):
        return False
    if "toolUseResult" in entry:
        return False
    origin = entry.get("origin")
    if isinstance(origin, dict):
        return origin.get("kind") == HUMAN_ORIGIN_KIND
    return entrypoint in INTERACTIVE_ENTRYPOINTS and origin is None


def clean_typed_text(*, raw: str, has_origin: bool) -> str | None:
    """The text with spliced blocks removed; None when nothing of Chris's is left.

    A message with a privilege stamp anywhere, spliced parts included, is None.
    """
    if has_privilege_stamp(text=raw):
        return None
    if not has_origin and raw.lstrip().startswith(MACHINE_TEXT_PREFIXES):
        return None
    cleaned = SPLICED_BLOCK_PATTERN.sub(" ", raw).strip()
    if not cleaned or cleaned.lower().startswith(ALREADY_CAPTURED_PREFIXES):
        return None
    return cleaned


def _said_at(*, entry: dict[str, object]) -> datetime | None:
    stamp = entry.get("timestamp")
    if not isinstance(stamp, str):
        return None
    try:
        parsed = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _typed_message(
    *, entry: dict[str, object], entrypoint: str, fallback_session: str
) -> TypedMessage | None:
    if not _is_typed_by_chris(entry=entry, entrypoint=entrypoint):
        return None
    message = entry.get("message")
    raw = _raw_text(content=message.get("content") if isinstance(message, dict) else None)
    said_at = _said_at(entry=entry)
    if raw is None or said_at is None:
        return None
    text = clean_typed_text(raw=raw, has_origin=isinstance(entry.get("origin"), dict))
    if text is None:
        return None
    session_id = str(entry.get("sessionId") or fallback_session)
    return TypedMessage(
        message_id=str(entry.get("uuid") or f"{session_id}@{said_at.isoformat()}"),
        session_id=session_id,
        said_at=said_at,
        text=text[:MAX_MESSAGE_CHARS],
        cwd=str(entry.get("cwd") or ""),
    )


def read_session(*, path: Path, since: datetime) -> SessionMessages | None:
    """The session's typed messages since `since`; None for a headless run or none typed."""
    entrypoint = ""
    main_request: str | None = None
    in_window: list[TypedMessage] = []
    for entry in _entries(path=path):
        if not entrypoint and isinstance(entry.get("entrypoint"), str):
            entrypoint = str(entry["entrypoint"])
            if entrypoint.startswith(HEADLESS_ENTRYPOINT_PREFIX):
                return None
        typed = _typed_message(entry=entry, entrypoint=entrypoint, fallback_session=path.stem)
        if typed is None:
            continue
        if main_request is None:
            main_request = typed.text[:MAX_MAIN_REQUEST_CHARS]
        if typed.said_at >= since:
            in_window.append(typed)
    if not in_window or main_request is None:
        return None
    return SessionMessages(
        session_id=in_window[0].session_id,
        main_request=main_request,
        messages=tuple(in_window),
    )


def _session_file(*, session_id: str) -> Path | None:
    """The session's transcript on this machine, outside the folders that are never opened."""
    if not session_id or Path(session_id).name != session_id:
        return None
    for path in projects_dir().glob(f"*/{session_id}.jsonl"):
        if not is_excluded_folder(name=path.parent.name):
            return path
    return None


def _spoken(*, entry: dict[str, object]) -> str:
    """The text of a top-level message from either side; "" for anything else."""
    if entry.get("isSidechain") or entry.get("type") not in (USER_ENTRY_TYPE, ASSISTANT_ENTRY_TYPE):
        return ""
    message = entry.get("message")
    text = _raw_text(content=message.get("content") if isinstance(message, dict) else None)
    return (text or "").strip()


def _raise(problem: OSError) -> None:
    raise problem


def _check_side_records(*, path: Path) -> None:
    """Check what the session keeps beside its transcript: subagent transcripts and long tool
    output. Raises like `_unstamped_lines`, also for a folder that cannot be listed."""
    beside = path.with_suffix("")
    if not beside.exists():
        return
    for folder, _, names in os.walk(beside, onerror=_raise):
        for record in (Path(folder) / name for name in names):
            suffix = record.suffix.lower()
            if suffix in DOCUMENT_SUFFIXES:
                raise ClosedSessionError(record.name)
            if suffix not in PICTURE_SUFFIXES:
                _check_unstamped(
                    text=record.read_text(encoding="utf-8", errors="replace"), source=record
                )


def _is_turn(*, entry: dict[str, object]) -> bool:
    """A message or a tool step of the session itself, not of the harness or a subagent."""
    is_aside = entry.get("isSidechain") or entry.get("isMeta")
    return not is_aside and entry.get("type") in (USER_ENTRY_TYPE, ASSISTANT_ENTRY_TYPE)


def _is_calling_a_tool(*, entry: dict[str, object]) -> bool:
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    blocks = content if isinstance(content, list) else []
    return any(isinstance(b, dict) and b.get("type") == TOOL_USE_BLOCK_TYPE for b in blocks)


def _read_tail(*, path: Path) -> SessionTail | None:
    kept: deque[str] = deque(maxlen=SESSION_TAIL_MESSAGES)
    said_at: datetime | None = None
    is_last_word = False
    for line in _unstamped_lines(path=path):
        entry = _entry(line=line)
        if entry is None:
            # A cut line may be the start of the next turn.
            is_last_word = is_last_word and not line.strip()
            continue
        if not _is_turn(entry=entry):
            continue
        text = _spoken(entry=entry) if entry.get("type") == ASSISTANT_ENTRY_TYPE else ""
        is_last_word = bool(text) and not _is_calling_a_tool(entry=entry)
        if text:
            kept.append(text[-SESSION_TAIL_MESSAGE_MAX_CHARS:])
            said_at = _said_at(entry=entry)
    if not kept or said_at is None:
        return None
    return SessionTail(messages=tuple(kept), said_at=said_at, is_last_word=is_last_word)


def session_tail(*, session_id: str) -> SessionTail | None:
    """The agent's last messages in the session; None when the transcript is not here, cannot be
    read whole, holds none, or any of the session's records (a message, a tool's output, a
    subagent's transcript, a document) is stamped privileged or cannot be checked."""
    path = _session_file(session_id=session_id)
    if path is None:
        return None
    try:
        _check_side_records(path=path)
        return _read_tail(path=path)
    except (OSError, ClosedSessionError):
        return None
