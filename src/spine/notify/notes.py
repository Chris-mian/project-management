"""What the daily message says about each task, kept in `<tasks dir>/_notes-<machine>.json`.

Each machine writes only its own file, so two machines never edit the same one. A note holds for
the task as it stood when the note was written; a task that changed since has none.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from ..constants import NOTES_FILE_PREFIX, NOTES_FILE_SUFFIX
from ..paths import tasks_dir
from ..task.decision_briefs import briefs_of
from ..task.model import Task

STATE_FINISHED = "finished"
STATE_NEEDS_ANSWER = "needs_answer"
STATE_UNFINISHED = "unfinished"
STATES = (STATE_FINISHED, STATE_NEEDS_ANSWER, STATE_UNFINISHED)
TEMP_PREFIX = "."
TEMP_SUFFIX = ".tmp"


@dataclass(frozen=True, slots=True)
class Note:
    """One task in plain words: where it stands, where it belongs, and what it asks of the reader."""

    where: str
    state: str = STATE_UNFINISHED
    project: str = ""
    milestone: str = ""
    question: str = ""
    suggestion: str = ""
    # The settled question this one asks again, and the session's own words that prove a finish.
    repeats: str = ""
    evidence: str = ""
    # The task's `updated_at`, and when its session last spoke, as the note saw them.
    task_updated_at: str = ""
    session_said_at: str = ""
    written_at: str = ""


def _words(*, text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold()))


def is_asking(*, note: Note | None, task: Task) -> bool:
    """The note asks something the task file does not already hold an answer to."""
    if note is None or note.state != STATE_NEEDS_ANSWER:
        return False
    asked, repeated = _words(text=note.question), f" {_words(text=note.repeats)} "
    answered = {_words(text=brief.question) for brief in briefs_of(task=task) if brief.answered}
    return not any(asked == known or f" {known} " in repeated for known in answered if known)


def notes_path(*, machine: str) -> Path:
    return tasks_dir() / f"{NOTES_FILE_PREFIX}{Path(machine).name}{NOTES_FILE_SUFFIX}"


def _note(*, raw: object) -> Note | None:
    if not isinstance(raw, dict):
        return None
    names = {field.name for field in fields(Note)}
    kept = {key: value for key, value in raw.items() if key in names and isinstance(value, str)}
    return Note(**kept) if kept.get("where") else None


def load_notes(*, path: Path) -> dict[str, Note]:
    """One machine's notes by task id; none when the file is missing or does not read."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    read = {str(task_id): _note(raw=value) for task_id, value in raw.items()}
    return {task_id: note for task_id, note in read.items() if note is not None}


def _rank(*, note: Note) -> tuple[bool, str]:
    """A note that heard the session beats one written from the task file alone."""
    return (bool(note.session_said_at), note.written_at)


def all_notes(*, updated_at: Mapping[str, str]) -> dict[str, Note]:
    """Every machine's notes that still hold for their task, the best one per task."""
    found: dict[str, Note] = {}
    for path in sorted(tasks_dir().glob(f"{NOTES_FILE_PREFIX}*{NOTES_FILE_SUFFIX}")):
        for task_id, note in load_notes(path=path).items():
            if note.task_updated_at != updated_at.get(task_id):
                continue
            known = found.get(task_id)
            if known is None or _rank(note=note) > _rank(note=known):
                found[task_id] = note
    return found


def save_notes(*, path: Path, notes: Mapping[str, Note]) -> bool:
    """Write the notes atomically; False when nothing changed and nothing was written."""
    if load_notes(path=path) == dict(notes):
        return False
    body = {task_id: asdict(note) for task_id, note in sorted(notes.items())}
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{TEMP_PREFIX}{path.name}{TEMP_SUFFIX}")
    temporary.write_text(
        json.dumps(body, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    os.replace(temporary, path)
    return True
