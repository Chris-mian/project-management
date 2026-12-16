"""Names and defaults for the pull request review queue."""

from __future__ import annotations

CONFIG_FILE_NAME = "pr-reviews.json"
DB_FILE_NAME = "reviews.sqlite3"
DB_BUSY_TIMEOUT_SECONDS = 5.0
STATE_DIR_NAME = "reviews"
CHECKOUTS_DIR_NAME = "checkouts"
LOCK_FILE_NAME = ".tick.lock"

DEFAULT_AGENT = "impl-pressure-tester"
DEFAULT_CLAUDE_BINARY = "claude"
DEFAULT_GH_BINARY = "gh"
DEFAULT_RUN_BUDGET_USD = 3.0
DEFAULT_DAILY_CAP_USD = 25.0
DEFAULT_RUN_MINUTES = 20
DEFAULT_MAX_RUNS_PER_TICK = 3
SECONDS_PER_MINUTE = 60
GIT_TIMEOUT_SECONDS = 900
GH_TIMEOUT_SECONDS = 60

# The agent may read the checkout and the history; it may not change anything.
AGENT_ALLOWED_TOOLS = (
    "Read",
    "Grep",
    "Glob",
    "Bash(git diff:*)",
    "Bash(git log:*)",
    "Bash(git show:*)",
    "Bash(git blame:*)",
    "Bash(git grep:*)",
    "Bash(rg:*)",
    "Bash(ls:*)",
    "Bash(wc:*)",
)
# The reviewer's own instructions and hooks shape interactive work, not this run. Relative
# to the home folder.
USER_CLAUDE_MD_EXCLUDES = (".claude/CLAUDE.md", ".claude/RTK.md", ".claude/rules/**")

# A review row moves through these.
STATE_QUEUED = "queued"
STATE_RUNNING = "running"
STATE_READY = "ready"
STATE_ERROR = "error"
STATE_POSTING = "posting"
STATE_POSTED = "posted"
STATE_DISMISSED = "dismissed"
STATES = frozenset(
    {
        STATE_QUEUED,
        STATE_RUNNING,
        STATE_READY,
        STATE_ERROR,
        STATE_POSTING,
        STATE_POSTED,
        STATE_DISMISSED,
    }
)
# Post works only from these.
POSTABLE_STATES = frozenset({STATE_READY})
# A newer commit or a cleared request marks these as outdated.
OUTDATABLE_STATES = frozenset({STATE_QUEUED, STATE_RUNNING, STATE_READY, STATE_ERROR})
RETRYABLE_STATES = frozenset({STATE_ERROR, STATE_DISMISSED})
DISMISSABLE_STATES = frozenset({STATE_QUEUED, STATE_READY, STATE_ERROR})
# Rows a pass still owes work or the reviewer still owes a decision; the dashboard lists them
# first.
OPEN_STATES = frozenset({STATE_QUEUED, STATE_RUNNING, STATE_READY, STATE_ERROR, STATE_POSTING})

# Why a row is no longer current. Shown next to it; Post still works.
OUTDATED_NEW_COMMIT = "a newer commit was pushed"
OUTDATED_REQUEST_CLEARED = "the review request was cleared"
STALE_RUN_ERROR = "the pass running this review stopped before it finished"

DECISION_PENDING = "pending"
DECISION_APPROVED = "approved"
DECISION_DISMISSED = "dismissed"
DECISIONS = frozenset({DECISION_PENDING, DECISION_APPROVED, DECISION_DISMISSED})

EVENT_COMMENT = "COMMENT"
EVENT_APPROVE = "APPROVE"
EVENT_REQUEST_CHANGES = "REQUEST_CHANGES"
REVIEW_EVENTS = frozenset({EVENT_COMMENT, EVENT_APPROVE, EVENT_REQUEST_CHANGES})
REVIEW_SIDE = "RIGHT"
OUT_OF_DIFF_HEADING = "On lines outside this diff:"

SEVERITIES = frozenset({"high", "med", "low"})
INTENT_LABELS = frozenset({"contradicts-intent", "unstated", "matches-intent"})
INTENT_MATCHES = "matches-intent"
FINDING_STATUSES = frozenset({"CONFIRMED", "SUSPECTED"})
JSON_FENCE_PATTERN = r"```json[ \t]*\n(.*?)\n```"
DIFF_HUNK_PATTERN = r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@"
DIFF_NEW_FILE_PREFIX = "+++ b/"
DIFF_CONTEXT_LINES = 3
ERROR_SNIPPET_CHARS = 600
PROMPT_DESCRIPTION_MAX_CHARS = 20000
