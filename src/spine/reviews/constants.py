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
NOTIFY_TIMEOUT_SECONDS = 240

# The agent runs in restricted mode on code the author controls: file tools only, confined to
# the checkout, no settings files, no shell, no network. Its definition is passed inline under
# this name so an agent file in the checkout cannot replace it.
AGENT_TOOLS = "Read,Grep,Glob"
INLINE_AGENT_NAME = "spine-pull-request-review"
AGENTS_DIR_PARTS = (".claude", "agents")
AGENT_FILE_SUFFIX = ".md"
FRONTMATTER_FENCE = "---"
# Files the pass writes beside the checkout, never inside it, for the agent to read in place of
# running git.
INPUTS_DIR_SUFFIX = "-inputs"
DIFF_FILE_NAME = "pr.diff"
STAT_FILE_NAME = "stat.txt"
COMMITS_FILE_NAME = "commits.txt"
SAFE_DIFF_OPTIONS = (
    "--no-ext-diff",
    "--no-color",
    "--no-textconv",
    "--src-prefix=a/",
    "--dst-prefix=b/",
)

# A review row moves through these.
STATE_QUEUED = "queued"
STATE_RUNNING = "running"
STATE_READY = "ready"
STATE_ERROR = "error"
STATE_POSTING = "posting"
# A post whose outcome is not known: GitHub may or may not have the review.
STATE_POST_UNKNOWN = "post_unknown"
STATE_POSTED = "posted"
STATE_DISMISSED = "dismissed"
STATES = frozenset(
    {
        STATE_QUEUED,
        STATE_RUNNING,
        STATE_READY,
        STATE_ERROR,
        STATE_POSTING,
        STATE_POST_UNKNOWN,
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
OPEN_STATES = frozenset(
    {STATE_QUEUED, STATE_RUNNING, STATE_READY, STATE_ERROR, STATE_POSTING, STATE_POST_UNKNOWN}
)
# A post running longer than this was interrupted; its outcome is then checked on GitHub.
POSTING_STALE_MINUTES = 10
# `gh api` reports a refused request as "(HTTP 4xx)"; GitHub then created nothing.
GH_CLIENT_ERROR_PATTERN = r"\(HTTP 4\d\d\)"
NO_REVIEW_FOUND_MESSAGE = "GitHub shows no review from this post, so posting again is safe"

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
# GitHub refuses these without a body.
EVENTS_NEEDING_BODY = frozenset({EVENT_COMMENT, EVENT_REQUEST_CHANGES})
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
SHORT_SNIPPET_CHARS = 200
SHORT_SHA_CHARS = 8
DEFAULT_LIST_LIMIT = 20
PROMPT_DESCRIPTION_MAX_CHARS = 20000
