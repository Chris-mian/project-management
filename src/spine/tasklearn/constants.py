"""Names and limits used only by `spine tasklearn`.

The shared limits (30-day expiry, checklist cap of 7, file names in the tasks dir) live in
`spine.constants`; these are local to this package until the lead moves them.
"""

from __future__ import annotations

# Card template headings, exactly as written in ~/dev/docs/claude-config/cards/<kind>.md.
CARD_HEADING_PREFIX = "## "
CARD_PERMANENT_HEADING = "Permanent checklist"
CARD_RECENT_HEADING = "Recently corrected"
CARD_BULLET_PREFIX = "- "

# Tasks with kind unset file their corrections here.
GENERAL_CARD_KIND = "general"
CARD_FILE_SUFFIX = ".md"

# State: which feedback lines were filed, which permanent lines were undone, what was proposed.
TASKLEARN_DB_FILE_NAME = "tasklearn.sqlite3"
TASKLEARN_DB_BUSY_TIMEOUT_SECONDS = 5.0
TASKLEARN_LOCK_DIR_NAME = ".tasklearn.lock"

# Same-correction judgment through the classifier's model and client.
ANTHROPIC_API_KEY_ENV_VAR = "ANTHROPIC_API_KEY"
JUDGE_NO_MATCH = 0

# The commit message when card files and the change log are synced.
TASKLEARN_SYNC_MESSAGE = "tasklearn: card template changes"

# Change log actions, read by the morning note.
ACTION_ADDED = "added to Recently corrected"
ACTION_PROMOTED = "moved to Permanent checklist (corrected twice)"
ACTION_EXPIRED = "dropped from Recently corrected (no repeat in 30 days)"
ACTION_PROPOSED = "proposed for Permanent checklist (checklist is full; not added)"
ACTION_UNDONE = "removed from Permanent checklist by undo; will not be promoted again"
CHANGE_FIELD_SEPARATOR = " · "
NO_TASK_IDS = "no task"
CHANGE_LOG_HEADER = (
    "# Card template changes\n"
    + "\n"
    + "Written by `spine tasklearn`. One line per change to a card template in\n"
    + "claude-config/cards: date · kind · what changed · the line · the tasks behind it.\n"
    + "\n"
)
