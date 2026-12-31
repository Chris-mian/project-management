"""Names and limits for the transcript sweep.

These belong in `spine/constants.py`; they live here because this unit may not edit that file.
The lead moves them when the build lands.
"""

from __future__ import annotations

import re
from datetime import timedelta

# Where Claude Code keeps transcripts: one folder per working directory, `<session>.jsonl` each.
SPINE_CLAUDE_PROJECTS_DIR_ENV_VAR = "SPINE_CLAUDE_PROJECTS_DIR"
DEFAULT_CLAUDE_PROJECTS_DIR = "~/.claude/projects"
TRANSCRIPT_GLOB = "*/*.jsonl"
SUBAGENTS_DIR_NAME = "subagents"

# Folders never opened, so nothing in them is sent or stored.
PERSONAL_FOLDER_PREFIX = "-Users-chrisliu-personal-"
TEMP_FOLDER_PREFIXES: tuple[str, ...] = (
    "-private-tmp",
    "-private-var-folders",
    "-tmp",
    "-var-folders",
)
SCRATCH_FOLDER_MARKER = "scratch"

# A message carrying one of these is skipped whole: never sent to the model, never stored.
PRIVILEGE_STAMPS: tuple[str, ...] = (
    "ATTORNEY-CLIENT PRIVILEGED",
    "A/C PRIV",
    "PRIV",
    "ACP",
    "ATTORNEY WORK PRODUCT",
    "PRIVILEGED & CONFIDENTIAL",
)
PRIVILEGE_PATTERN = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    + "|".join(re.escape(stamp).replace(r"\ ", r"\s+") for stamp in PRIVILEGE_STAMPS)
    + r")(?![A-Za-z0-9])",
    re.IGNORECASE,
)

# Line breaks and tabs as JSON writes them, once or more deeply quoted.
ESCAPED_WHITESPACE_PATTERN = re.compile(r"\\+[nrt]")
# Files a session keeps beside its transcript: pictures hold no text to check, and the text of
# a document cannot be checked here. Everything else is read as text.
PICTURE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif"})
DOCUMENT_SUFFIXES = frozenset({".pdf", ".doc", ".docx"})
# A record that may hold a document handed to the model. Data only labelled one matches too: a
# session is better left unread than read by mistake.
DOCUMENT_TYPE_PATTERN = re.compile(r'"type"\s*:\s*"document"')

# Entrypoints of sessions without a person at the keyboard (`claude -p`, SDK scripts).
HEADLESS_ENTRYPOINT_PREFIX = "sdk"
# Entrypoints where a line with no `origin` (older transcripts) may still be typed by Chris.
INTERACTIVE_ENTRYPOINTS = frozenset({"cli", "claude-desktop"})
HUMAN_ORIGIN_KIND = "human"

# Blocks the harness splices into a typed message; removed before the text is used. A closing
# tag may repeat the opening tag's attributes (`</pasted_content id="5c03">`).
SPLICED_TAG_NAMES: tuple[str, ...] = (
    "system-reminder",
    "pasted_content",
    "task-notification",
    "command-name",
    "command-message",
    "command-args",
    "local-command-stdout",
    "local-command-stderr",
    "local-command-caveat",
    "bash-input",
    "bash-stdout",
    "bash-stderr",
    "ci-monitor-event",
)
SPLICED_BLOCK_PATTERN = re.compile(
    r"<(" + "|".join(re.escape(name) for name in SPLICED_TAG_NAMES) + r")\b[^>]*>.*?</\1\b[^>]*>",
    re.DOTALL,
)
# Older transcripts have no `origin`; a line starting like this was written by the harness.
MACHINE_TEXT_PREFIXES: tuple[str, ...] = (
    "<",
    "Caveat:",
    "This session is being continued",
    "Stop hook",
    "Another Claude session",
    "Your response above was",
    "[Request interrupted",
)

# Durations accepted by --since.
DURATION_PATTERN = re.compile(r"^\s*(\d+)\s*([mhdw])\s*$")
DURATION_UNIT_SECONDS: dict[str, int] = {"m": 60, "h": 3600, "d": 86400, "w": 604800}
DEFAULT_SINCE = "1h"
# After failed runs the next one reaches back to the last success, but no further than this.
MAX_CATCH_UP = timedelta(days=7)

# What one run sends to the model.
MAX_MESSAGE_CHARS = 2000
MAX_MAIN_REQUEST_CHARS = 1500
MAX_MESSAGES_PER_CALL = 40
MAX_SESSIONS_PER_RUN = 80
MAX_EXISTING_TITLES = 300
MAX_SENTENCE_CHARS = 600
MAX_TITLE_CHARS = 120
SWEEP_PROMPT_VERSION = "1"

# Memory of what was swept.
SWEEP_DB_FILE_NAME = "task_sweep.sqlite3"
SWEEP_DB_BUSY_TIMEOUT_SECONDS = 5.0

# Extra front matter on a suggested task: where and when Chris said it.
SWEEP_FIELD_SESSION = "session"
SWEEP_FIELD_SAID_AT = "said_at"
SWEEP_FIELD_SAID_IN = "said_in"

LOG_PREFIX = "tasksweep:"
