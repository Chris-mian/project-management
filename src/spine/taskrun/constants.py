"""Names and defaults for the background runner."""

from __future__ import annotations

CONFIG_FILE_NAME = "task-runner.json"
# In a task's run folder: the pull request text and commit a held push waits with.
HELD_FILE_NAME = "held-pull-request.json"
HELD_TIP_KEY = "tip"
STATE_DIR_NAME = "taskrun"
RESULTS_DIR_NAME = "results"
TICK_LOCK_DIR_NAME = ".tick.lock"
# Left by a pass that found the lock taken, so the pass holding it goes round once more.
TICK_AGAIN_FILE_NAME = ".tick.again"

# Front matter the runner keeps on a task.
FIELD_RUN = "run"
RUN_BACKGROUND = "background"
FIELD_STATE = "runner_state"
STATE_QUEUED = "queued"
STATE_PREPARING = "preparing"
STATE_WORKING = "working"
FIELD_SESSION = "runner_session"
FIELD_MACHINE = "runner_machine"
FIELD_STARTED = "runner_started"
FIELD_REPO = "repo"
FIELD_PREPARED_BY = "prepared_by"
PREPARED_BY_RUNNER = "runner"

# Set on a backlog task (saved by a session or moved in from an old list) when its card is
# prepared: the card is there to read, but nobody asked for it, so it does not wait on Chris.
FIELD_BACKLOG = "backlog"
BACKLOG_YES = "yes"
# Who has a task is two fields with one writer each, so a late sync of the two machines keeps
# both. A session that starts or cards a task writes a new claim; a run writes the claim it saw
# when it started. A claim the runner has not seen was made since: the session has the task,
# until Go is pressed on one the owner had sent, which hands it to the runner.
FIELD_CLAIM = "session_claim"
FIELD_CLAIM_SEEN = "runner_claim_seen"
# The start receipt: which go the runner last answered, named by that go's stamp, when it first
# saw it, and, while the work has not started, why it waits. A go the receipt does not name has
# not been seen by the runner yet.
FIELD_SEEN_GO = "runner_seen_go"
# The receipt's fields, which a merge of two machines' edits keeps together from one side.
RECEIPT_FIELDS = ("runner_seen_go", "runner_seen_at", "runner_wait")
FIELD_SEEN_AT = "runner_seen_at"
FIELD_WAIT = "runner_wait"
WAIT_NO_SLOT = "every background slot is busy"
WAIT_GUARD = "the write guard check failed on the runner's machine"
RECEIPT_NOT_SEEN = "not_seen"
RECEIPT_WAITING = "waiting"
RECEIPT_STARTED = "started"
# The mark of the card a go was given for. A sync can bring another card in under that go.
FIELD_GO_CARD = "go_card"
# `messages_read` as it was before the runner's card runs. A session that takes the task is
# given those messages again: the runner's card, which had them, may not be the one that stays.
FIELD_READ_BEFORE = "runner_read_before"
# `go_by` starts with one of these when the go came from Chris's words inside a session, which
# then does the work: `hook` when he said go, `request` when his message asked for the work.
GO_BY_SESSION = ("hook", "request")

# A task from one of these was handed over by Chris: its card is prepared at once. Every other
# saved task gets one too, after the ones handed over and once no session is touching it.
HANDED_OVER_SOURCES = frozenset({"t", "later", "dashboard", "missed", "slack", "sweep"})
# A day, so the runner never writes a card while a session is still planning the same task: the
# two machines see each other's edits only minutes later.
BACKLOG_QUIET_HOURS = 24
CODE_KIND = "code"
CARD_SIZES = ("small", "big")

DEFAULT_MAX_PARALLEL = 2
DEFAULT_BRANCH_PREFIX = "task"
DEFAULT_CLAUDE_BINARY = "claude"
DEFAULT_BASE_REF = "origin/main"
DEFAULT_CARD_MODEL = "claude-fable-5-2"
DEFAULT_WORK_MODEL = "claude-opus-5-5"
DEFAULT_CARD_MINUTES = 20
DEFAULT_WORK_MINUTES = 180
DEFAULT_CARD_BUDGET_USD = 3.0
DEFAULT_WORK_BUDGET_USD = 25.0

# Under the home folder, what a run's shell may read without being told: common homes of the
# tools tests run, and git's own settings. The settings file adds this machine's own.
DEFAULT_SANDBOX_READ: tuple[str, ...] = (
    "~/.local/bin",
    "~/.local/share/uv",
    "~/.cache/uv",
    "~/.cargo/bin",
    "~/.rustup",
    "~/.nvm",
    "~/.pyenv",
    "~/.bun",
    "~/Library/pnpm",
    "~/.gitconfig",
    "~/.config/git",
)

OUTCOME_DONE = "done"
OUTCOME_NEEDS_YOU = "needs_you"
OUTCOME_FAILED = "failed"
OUTCOMES = (OUTCOME_DONE, OUTCOME_NEEDS_YOU, OUTCOME_FAILED)

SLUG_MAX_CHARS = 40
GIT_TIMEOUT_SECONDS = 180
SETUP_TIMEOUT_SECONDS = 900
PROCESS_CHECK_TIMEOUT_SECONDS = 10
FAILURE_DETAIL_MAX_CHARS = 300

# Owner messages on the task when a start last failed; only a later reply asks for another try.
FIELD_START_FAILED_AT = "start_failed_at"

# Autonomy by rule: the settings block that lets some work start with no go. Code work is never
# covered (it needs a repository's allow lists), nor messages (they reach people).
AUTONOMY_KEY = "autonomy"
AUTONOMY_ALLOWED_KINDS = ("investigation", "doc", "design", "data", "review")
AUTONOMY_DEFAULT_KINDS = ("investigation", "doc")
AUTONOMY_DEFAULT_CLOSE_DAYS = 3
AUTONOMY_MAX_CLOSE_DAYS = 365
SECONDS_PER_DAY = 86400
# A start given by the rule, kept apart from `go_by`: which rule and when, the card it was for,
# and whether the owner has seen it in "Decided for you".
FIELD_GRANTED_BY = "granted_by"
GRANTED_BY_RULE = "rule"
FIELD_GRANTED_CARD = "granted_card"
FIELD_GRANTED_SEEN = "granted_seen"
# Why the rule did not start a task it otherwise covers (the sandbox could not be proven).
FIELD_RULE_WAIT = "rule_wait"
# The kind and project the task had before its first card run, written once. The rule trusts
# these, never the ones a card run chose.
FIELD_INTAKE = "intake"
INTAKE_TEMPLATE = "kind={kind} goal={goal}"
# Steps at which rule-started work can still be asked to reverse what it did.
REVERSIBLE_STEPS = ("working", "needs_you", "in_review")
# The locked self-test's result, kept apart from the full-trust one so neither re-runs the other.
RULE_SELFTEST_RESULT_NAME = "rule-selftest.json"
RULE_PROOF_FAILED = "the sandbox could not be proven on the runner's machine"
REVERSAL_MESSAGE = (
    "Reverse this: it was started by the autonomy rule, not by my go. Stop, undo what it "
    "changed, and say what was undone."
)
# Closing by rule: what a rule-started run's finished result was (when, a digest of its text, how
# many owner messages there were), so only that exact result closes after the quiet days.
FIELD_RULE_RESULT = "rule_result"
RULE_RESULT_TEMPLATE = "at={at} result={digest} msgs={count}"
RULE_RESULT_DIGEST_HEX = 12
FIELD_CLOSED_BY = "closed_by"
CLOSED_BY_RULE = "rule"
FIELD_CLOSED_SEEN = "closed_seen"
# The owner's own Done or Drop, with when: it always wins over a close by rule.
FIELD_OWNER_CLOSED = "owner_closed"
# The result a close by rule closed, and when a reply last reopened one.
FIELD_CLOSED_RESULT = "closed_result"
FIELD_REOPENED_AT = "reopened_at"
# The owner's close a reopen saw; one it did not see came later, and stands.
FIELD_REOPEN_SAW = "reopen_saw"
REOPEN_SAW_NONE = "none"
# With the session claim current when the owner closed it.
OWNER_CLOSED_TEMPLATE = "{step} {at} claim={claim}"
NO_CLAIM = "-"
OWNER_DISPOSITION_EVENT = "the owner's own {step} kept over the close by rule"
# Read by the board as a finish, like any other done.
CLOSED_BY_RULE_EVENT = "done, closed by rule after {days} quiet days"
REOPENED_BY_REPLY_EVENT = "reopened: a reply came after the close by rule"
