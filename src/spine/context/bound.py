"""The task a session is bound to, and which task its documents were last picked for."""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path

from ..paths import spine_home

# Spine state the context package keeps for itself; the lead may move these to constants.py.
TASK_PICK_MARKERS_DIR_NAME = "context_task_picks"
UNSAFE_FILE_NAME_CHARACTERS = re.compile(r"[^A-Za-z0-9._-]")
UNSAFE_FILE_NAME_REPLACEMENT = "_"
PICK_KEY_SEPARATOR = "\t"


@dataclass(frozen=True, slots=True)
class BoundTask:
    """The fields of a session's task that decide its project and its documents."""

    task_id: str
    title: str
    goal: str | None


def bound_task(*, session_id: str | None) -> BoundTask | None:
    """The session's task, or None when it has none or the task store cannot be read."""
    if not session_id:
        return None
    try:
        from ..task import current_task_view

        view = current_task_view(session_id=session_id)
    except Exception as cause:  # noqa: BLE001 - `spine context which` has no catch of its own
        print(f"spine: could not read the session's task: {cause}", file=sys.stderr)
        return None
    if view is None:
        return None
    goal = str(view.get("goal") or "").strip()
    return BoundTask(
        task_id=str(view["id"]), title=str(view.get("title") or ""), goal=goal or None
    )


def pick_key(*, task: BoundTask) -> str:
    """What a pick is remembered by: the task id and its goal, so setting a goal picks again."""
    return f"{task.task_id}{PICK_KEY_SEPARATOR}{task.goal or ''}"


def _marker_path(*, session_id: str) -> Path:
    safe_name = UNSAFE_FILE_NAME_CHARACTERS.sub(UNSAFE_FILE_NAME_REPLACEMENT, session_id)
    return spine_home() / TASK_PICK_MARKERS_DIR_NAME / safe_name


def last_picked_task(*, session_id: str) -> str | None:
    """The pick key this session's documents were last picked for, if any."""
    try:
        recorded = _marker_path(session_id=session_id).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return recorded or None


def remember_picked_task(*, session_id: str, key: str) -> None:
    """Record the pick key documents were picked for. A failed write only costs a re-pick."""
    path = _marker_path(session_id=session_id)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(key, encoding="utf-8")
    except OSError:
        return
