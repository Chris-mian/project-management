"""Where spine keeps its state on disk."""

from __future__ import annotations

import os
from pathlib import Path

from .constants import (
    ASKED_ABOUT_FILE_NAME,
    ASKED_ABOUT_WORDS_FILE_NAME,
    CHECKOUTS_DIR_NAME,
    DEFAULT_CLAUDE_CONFIG_DIR,
    DEFAULT_SPINE_DIR_NAME,
    DEFAULT_TASKS_DIR,
    GRAPH_DB_FILE_NAME,
    PICKS_DB_FILE_NAME,
    REGISTRY_FILE_NAME,
    SESSIONS_DIR_NAME,
    SPINE_CLAUDE_CONFIG_DIR_ENV_VAR,
    SPINE_HOME_ENV_VAR,
    SPINE_TASKS_DIR_ENV_VAR,
    TASK_CARDS_DIR_NAME,
    TASK_GATE_SINCE_FILE_NAME,
    TASK_SESSION_PROMPTS_DIR_NAME,
    TASK_SESSIONS_DB_FILE_NAME,
)

XDG_STATE_HOME_ENV_VAR = "XDG_STATE_HOME"
DEFAULT_STATE_DIR = Path(".local/state")


HIDDEN_PREFIX = "."


def spine_home() -> Path:
    """Root of spine's own state, overridable for tests and alternate setups."""
    override = os.environ.get(SPINE_HOME_ENV_VAR)
    if override:
        return Path(override).expanduser()
    state_root = os.environ.get(XDG_STATE_HOME_ENV_VAR)
    base = Path(state_root).expanduser() if state_root else Path.home() / DEFAULT_STATE_DIR
    return base / DEFAULT_SPINE_DIR_NAME


def registry_path() -> Path:
    return spine_home() / REGISTRY_FILE_NAME


def graph_db_path() -> Path:
    return spine_home() / GRAPH_DB_FILE_NAME


def picks_db_path() -> Path:
    return spine_home() / PICKS_DB_FILE_NAME


def sessions_dir() -> Path:
    return spine_home() / SESSIONS_DIR_NAME


def checkouts_dir() -> Path:
    return spine_home() / CHECKOUTS_DIR_NAME


def tasks_dir() -> Path:
    """Where task files live: `$SPINE_TASKS_DIR`, else ~/dev/docs/tasks."""
    override = os.environ.get(SPINE_TASKS_DIR_ENV_VAR)
    return Path(override or DEFAULT_TASKS_DIR).expanduser()


def session_tasks_db_path() -> Path:
    """The sqlite file that binds a session id to the task it is working."""
    return spine_home() / TASK_SESSIONS_DB_FILE_NAME


def session_prompts_dir() -> Path:
    """One file per attended session holding the prompts Chris typed there, newest last."""
    return spine_home() / TASK_SESSION_PROMPTS_DIR_NAME


def task_gate_since_path() -> Path:
    """Holds the time the card gate was installed; older sessions are only warned."""
    return spine_home() / TASK_GATE_SINCE_FILE_NAME


def claude_config_dir() -> Path:
    """Chris's claude-config folder: `$SPINE_CLAUDE_CONFIG_DIR`, else ~/dev/docs/claude-config."""
    override = os.environ.get(SPINE_CLAUDE_CONFIG_DIR_ENV_VAR)
    return Path(override or DEFAULT_CLAUDE_CONFIG_DIR).expanduser()


def visible_files(*, folder: Path) -> list[Path]:
    """The files under `folder`, sorted, leaving out hidden ones and those in hidden folders:
    tools leave their own bookkeeping there, and it is nobody's result."""
    if not folder.is_dir():
        return []
    return sorted(
        path
        for path in folder.rglob("*")
        if path.is_file()
        and not any(part.startswith(HIDDEN_PREFIX) for part in path.relative_to(folder).parts)
    )


def task_cards_dir() -> Path:
    """Card templates, one `<kind>.md` per task kind, plus `_rule.md` and `_layouts.md`."""
    return claude_config_dir() / TASK_CARDS_DIR_NAME


def asked_about_path() -> Path:
    """Where the prompt hook appends replies Chris asked about with a bare `?`."""
    return claude_config_dir() / ASKED_ABOUT_FILE_NAME


def asked_about_words_path() -> Path:
    """Words the Stop hook's reply check flags because Chris has asked what they mean."""
    return claude_config_dir() / ASKED_ABOUT_WORDS_FILE_NAME


def ensure_spine_home() -> Path:
    """Create the state directory tree if it is missing."""
    home = spine_home()
    home.mkdir(parents=True, exist_ok=True)
    sessions_dir().mkdir(parents=True, exist_ok=True)
    checkouts_dir().mkdir(parents=True, exist_ok=True)
    return home
