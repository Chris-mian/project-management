"""Tunable limits and well-known names.

Nothing outside this module hardcodes a size, threshold, filename, or env var.
"""

from __future__ import annotations

import re

from .model import DocKind, LinkType, ReadWhen

FRONTMATTER_DELIMITER = "---"
DOC_FILE_SUFFIX = ".md"

SPINE_HOME_ENV_VAR = "SPINE_HOME"
SPINE_SESSION_ID_ENV_VAR = "SPINE_SESSION_ID"
SPINE_PROJECT_ENV_VAR = "SPINE_PROJECT"
SPINE_DISABLED_ENV_VAR = "SPINE_DISABLED"

DEFAULT_SPINE_DIR_NAME = "spine"
REGISTRY_FILE_NAME = "registry.toml"
GRAPH_DB_FILE_NAME = "graph.sqlite3"
SESSIONS_DIR_NAME = "sessions"
CHECKOUTS_DIR_NAME = "checkouts"
PICKS_DB_FILE_NAME = "picks.sqlite3"

PROJECT_SLUG_SEPARATOR = "-"
DOC_ID_SEPARATOR = ":"

MAX_LINES_PER_READ_WHEN: dict[ReadWhen, int] = {
    ReadWhen.EVERY_TIME: 700,
    ReadWhen.IN_AREA: 1200,
    ReadWhen.RARELY: 4000,
    ReadWhen.LOOKED_UP: 4000,
    ReadWhen.LOG: 4000,
}

INJECTION_LINE_BUDGET = 2500
# What one task is worth reading before starting it. The injection budget is the ceiling on
# a whole session's documents, and spending it on the first prompt costs ~25k tokens.
TASK_CONTEXT_LINE_BUDGET = 400
EVERY_TIME_RESERVED_LINES = 700

MIN_CONFIDENCE_FOR_SILENT_PICK = 0.6
MIN_CONFIDENCE_FOR_AUTO_ATTACH = 0.5
EXACT_MATCH_CONFIDENCE = 1.0
NO_MATCH_CONFIDENCE = 0.0

MODEL_INFERRED_LINK_CONFIDENCE = 0.7
TEXTUAL_LINK_CONFIDENCE = 1.0

REGISTRY_PROJECTS_TABLE = "projects"
REGISTRY_KEY_NAME = "name"
REGISTRY_KEY_DOCS_DIR = "docs_dir"
REGISTRY_KEY_REPOS = "repos"
REGISTRY_KEY_PATH_GLOBS = "path_globs"
REGISTRY_KEY_BRANCH_PREFIXES = "branch_prefixes"
REGISTRY_KEY_LINEAR_PROJECT = "linear_project"
REGISTRY_KEY_TICKET_PREFIXES = "ticket_prefixes"
REGISTRY_KEY_TITLE_TERMS = "title_terms"
REGISTRY_KEY_CODE_PATH_GLOBS = "code_path_globs"
REGISTRY_KEY_AUTHORS = "authors"
REGISTRY_KEY_AREA = "area"
REGISTRY_KEY_PRIORITY = "priority"
REGISTRY_KEY_TARGET = "target"
# The document a project's milestones are read from, as a path under its docs dir.
REGISTRY_KEY_PLAN_DOC = "plan_doc"
REGISTRY_BARE_KEY_EXTRA_CHARS = "-_"
REGISTRY_LOCK_SUFFIX = ".lock"
REGISTRY_TEMP_SUFFIX = ".tmp"

REPO_MATCH_CONFIDENCE = 0.6
BRANCH_PREFIX_MATCH_CONFIDENCE = 0.5
# A glob is written by hand for one project, so it carries the same weight as a branch prefix
# and is enough to attach on its own.
PATH_GLOB_MATCH_CONFIDENCE = 0.5
PROMPT_MENTION_CONFIDENCE = 0.3
# A ticket key names exactly one project; unlike a repo or the word "access", nothing shares it.
TICKET_PREFIX_MATCH_CONFIDENCE = 0.9
TICKET_KEY_PATTERN = r"\b([A-Z]{2,6})-\d+\b"
DOC_TEXT_ENCODING = "utf-8"

FRONTMATTER_KEY_SEPARATOR = ":"
FRONTMATTER_COMMENT_PREFIX = "#"
FRONTMATTER_NULL_LITERAL = "null"
FRONTMATTER_TRUE_LITERAL = "true"
FRONTMATTER_FALSE_LITERAL = "false"
FRONTMATTER_LIST_OPEN = "["
FRONTMATTER_LIST_CLOSE = "]"
FRONTMATTER_LIST_ITEM_SEPARATOR = ","
FRONTMATTER_QUOTE_CHARACTERS = ('"', "'")

DOC_KIND_KEY = "kind"
DOC_READ_WHEN_KEY = "read_when"
DOC_TITLE_KEY = "title"
DOC_AREA_KEY = "area"
DOC_LIFECYCLE_KEY = "lifecycle"
DOC_BRIEF_KEY = "brief"
DOC_GENERATED_KEYS = ("generated", "is_generated")

MARKDOWN_TABLE_CELL_SEPARATOR = "|"
MARKDOWN_TABLE_RULE_CHARACTERS = frozenset("-: ")
BRIEF_TABLE_MIN_CELLS = 2
BRIEF_REFERENCE_SUFFIXES = (".md", ".html")
MARKDOWN_LINK_TARGET_PATTERN = re.compile(r"\]\(([^)]+)\)")
MARKDOWN_FRAGMENT_SEPARATOR = "#"
MARKDOWN_LINK_PATTERN = re.compile(r"\[([^\]]*)\]\(([^)]+)\)")
MINIMUM_PURPOSE_WORDS = 3
BRIEF_TEXT_MAX_CHARACTERS = 160
BODY_STRUCTURE_LINE_PREFIXES = ("#", "`")
BODY_WRAPPING_LINE_PREFIXES = (">", "|", "-", "*")
METADATA_FIELD_SUFFIX = ":"
METADATA_BOLD_FIELD_PREFIX = "**"
METADATA_BOLD_FIELD_SUFFIX = ":**"
SENTENCE_END_CHARACTERS = frozenset(".!?")
PURPOSE_FIELD_PREFIXES = ("**Purpose:**", "Purpose:")

MARKDOWN_H1_PREFIX = "# "
MARKDOWN_FENCE_PREFIX = "```"
FILENAME_WORD_SEPARATOR = "-"
DOC_KIND_WORD_SEPARATOR = "_"

DOC_KIND_BY_FILENAME_PREFIX: dict[str, DocKind] = {
    "brief": DocKind.BRIEF,
    "rules": DocKind.PROJECT_RULES,
    "classification": DocKind.CLASSIFICATION,
    "milestone": DocKind.MILESTONE,
    "design": DocKind.AREA_DESIGN,
    "rollout": DocKind.ROLLOUT,
    "test-coverage": DocKind.TEST_COVERAGE,
    "decisions": DocKind.DECISION_LOG,
    "decision-log": DocKind.DECISION_LOG,
    "open-questions": DocKind.OPEN_QUESTIONS,
}
BRIEF_FILENAME_STEMS: frozenset[str] = frozenset({"readme", "index", "start-here"})
BRIEF_FILENAME_SUFFIX = "-start-here"
FALLBACK_DOC_KIND = DocKind.GENERATED

DOCS_COMMAND_NAME = "docs"
DOCS_LIST_ACTION = "list"
DOCS_CHECK_ACTION = "check"
DOCS_ACTION_DEST = "docs_action"
DOCS_DIR_OPTION = "--dir"
DOCS_DIR_DEST = "docs_dir"

DOCS_MISSING_DIR_MESSAGE = "no corpus directory at {docs_dir}"
DOCS_LIST_ROW_FORMAT = "{doc_id}\t{kind}\t{read_when}\t{line_count}\t{title}"
DOCS_BREACH_ROW_FORMAT = "{doc_id}\t{read_when}\t{line_count}/{cap_lines} lines\t+{excess_lines}"

EXIT_CAP_BREACH = 1
EXIT_BRIEF_GAP = 2

DOCS_INDEX_ACTION = "index"
DOCS_OUT_OPTION = "--out"
DOCS_OUT_DEST = "out_path"
DOCS_ROOT_OPTION = "--root"
DOCS_ROOT_DEST = "root_dir"
DOCS_UNSTATED_ROW_FORMAT = "{path}\tno stated purpose\t{brief}"
DOCS_UNSTATED_SUMMARY_FORMAT = (
    "{unstated} of {total} documents state no purpose; "
    "name them in a `| Read | For |` table in their corpus's start-here document"
)
DOCS_DERIVED_BRIEF_PLACEHOLDER = "(guessed from the body)"
DOCS_README_WRITTEN_FORMAT = "wrote {path}: {documents} documents across {projects} projects"

README_HEADER = "# Docs"
README_GENERATED_NOTICE = (
    "Generated by `spine docs index`. Every line is the purpose a document's corpus states for "
    "it, so edit the corpus's start-here table rather than this page."
)
README_PROJECT_HEADING_PREFIX = "## "
README_SECTION_SEPARATOR = "\n\n"
README_DOC_LINE_TEMPLATE = "- [`{name}`]({path}) — {brief}"
README_UNBRIEFED_LINE_TEMPLATE = "- [`{name}`]({path})"
CITATION_LINK_TYPES: frozenset[LinkType] = frozenset(
    {
        LinkType.BLOCKS,
        LinkType.CLASSIFIES,
        LinkType.CONSTRAINS,
        LinkType.DEPENDS_ON,
        LinkType.DERIVED_FROM,
        LinkType.IMPLEMENTS,
        LinkType.MENTIONS,
        LinkType.RAMPS,
        LinkType.VERIFIES,
    }
)
UNKNOWN_SESSION_ID = "unknown"

AREA_MATCH_WEIGHT = 3.0
TITLE_TERM_OVERLAP_WEIGHT = 2.0
GRAPH_PROXIMITY_WEIGHT = 1.0
# Headings say what a document is about; the body says what it covers. A question naming
# a symbol or a state usually matches the body and nothing else.
BODY_TERM_MATCH_WEIGHT = 2.5
MIN_RANKING_TERM_LENGTH = 3
MARKDOWN_HEADING_PREFIX = "#"
RANKING_TERM_PATTERN = r"[^\W_]+"
RANKING_SCORE_PRECISION = 9

BULK_INJECTION_GROUP_ORDER: tuple[ReadWhen, ...] = (ReadWhen.EVERY_TIME, ReadWhen.IN_AREA)
ON_REQUEST_GROUP_ORDER: tuple[ReadWhen, ...] = (ReadWhen.RARELY,)
# What a task pick reads: the documents for this area, plus the ones written to be fetched
# when a question calls for them. Always-read documents arrive at session start instead.
TASK_PICK_GROUP_ORDER: tuple[ReadWhen, ...] = (ReadWhen.IN_AREA, ReadWhen.LOOKED_UP)

PICK_REASON_ALL_FIT = "all_candidates_fit"
PICK_REASON_NO_CANDIDATES = "no_candidates"
PICK_REASON_AMBIGUOUS_INDEX = "ambiguous_brief_index"
PICK_REASON_ATTACHED = "attached_project"
# An unresolved attachment is recorded so a session is traceable, not so it is attributed.
AMBIGUOUS_PICK_CONFIDENCE = 0.0
PICK_REASON_BUDGET_EXHAUSTED = "budget_exhausted"
PICK_REASON_EVERY_TIME_OVER_RESERVE = "every_time_over_reserve"
# A task pick decided by the relevance model: it chose documents, it chose none, or it could not
# answer. Only the last is transient, so it is the only one that leaves the session free to retry.
PICK_REASON_MODEL_PICK = "model_pick"
PICK_REASON_MODEL_NONE = "model_none"
PICK_REASON_MODEL_UNAVAILABLE = "model_unavailable"
MODEL_PICK_REASONS: frozenset[str] = frozenset(
    {PICK_REASON_MODEL_PICK, PICK_REASON_MODEL_NONE, PICK_REASON_MODEL_UNAVAILABLE}
)
MODEL_PICK_CONFIDENCE = 1.0
# The project a model pick row names when the pick touched no project. An unanswered pick names
# its outage scope here instead: this value for a session with no bound task, else the task's key.
MODEL_PICK_NO_PROJECT_SLUG = ""
# Unanswered picks per session or task before spine stops asking, so a model that keeps timing
# out does not add its timeout to every prompt for the rest of the session.
MODEL_UNAVAILABLE_RETRY_LIMIT = 3

# Rows that say which project a session belongs to, not which documents it was given. They carry
# no chosen set, so anything reading picks as selections — the task path, the daily summary —
# has to skip them.
ATTACHMENT_PICK_REASONS: frozenset[str] = frozenset(
    {PICK_REASON_AMBIGUOUS_INDEX, PICK_REASON_ATTACHED, PICK_REASON_MODEL_UNAVAILABLE}
)

PICKS_TABLE_NAME = "picks"
DOC_ID_LIST_SEPARATOR = ","
PICKS_DB_BUSY_TIMEOUT_SECONDS = 5.0

GRAPH_STORE_MODULE_NAME = "index"
GRAPH_STORE_FACTORY_NAME = "open_graph_store"
PROJECT_REGISTRY_MODULE_NAME = "registry"
PROJECT_REGISTRY_FACTORY_NAME = "load_registry"

ENTRY_ANCHOR_SEPARATOR = "#"
ENTRY_HEADING_PREFIX = "## "
ENTRY_SLUG_SEPARATOR = "-"
ENTRY_SLUG_ALLOWED_EXTRA = "-"
MIN_ENTRY_TITLE_TERM_LENGTH = 4
MIN_ENTRY_MATCH_TERMS = 1

SEGMENTED_DOC_KINDS: frozenset[DocKind] = frozenset({DocKind.DECISION_LOG, DocKind.OPEN_QUESTIONS})

CLASSIFIER_MODEL_ID = "claude-opus-5"
CLASSIFIER_EFFORT = "low"
CLASSIFIER_MAX_TOKENS = 8000
CLASSIFIER_BATCH_SIZE = 12
CLASSIFIER_EXCERPT_CHARS = 1200
CLASSIFIER_PROMPT_VERSION = "2"
CLASSIFIER_CACHE_FILE_NAME = "classifications.sqlite3"
CLASSIFIER_MIN_CONFIDENCE = 0.5
ANTHROPIC_PACKAGE_NAME = "anthropic"

DASHBOARD_HOST = "127.0.0.1"
DASHBOARD_PORT = 8791
DASHBOARD_PICK_BUDGET = 2500
HEALTH_DUPLICATE_TITLE_SIMILARITY = 0.82
HEALTH_MAX_EVERY_TIME_DOCS = 3

DASHBOARD_PROBE_TIMEOUT_SECONDS = 2.0

ATTACH_CONFIDENCE_MARGIN = 0.05
SESSION_CONTEXT_TOTAL_BUDGET = 700

MAX_AUTO_ATTACH_PROJECTS = 2

FACTS_DB_FILE_NAME = "facts.sqlite3"
FACTS_COMMIT_LIMIT = 200
FACTS_PR_LIMIT = 50
FACTS_AUTHOR_PR_LIMIT = 200
CACHED_PULL_REQUEST_QUERIES = 32
FACTS_LOOKBACK_DAYS = 30
GIT_LOG_FORMAT = "%H%x1f%an%x1f%aI%x1f%s"
GIT_FIELD_SEPARATOR = "\x1f"
GITHUB_CLI_PATH = "/opt/homebrew/bin/gh"
FACTS_MIN_TITLE_TERM_LENGTH = 4
# A pull request whose head is the main line is a release train, such as `main` merged into a
# deploy branch: it touches everything and belongs to no project. Stacked pull requests, whose
# base is a feature branch, are ordinary work and are still judged.
FACTS_MAIN_LINE_BRANCHES: frozenset[str] = frozenset({"main", "master"})
CONVENTIONAL_COMMIT_TYPES: frozenset[str] = frozenset(
    {
        "build",
        "chore",
        "docs",
        "feat",
        "fix",
        "perf",
        "refactor",
        "revert",
        "style",
        "test",
    }
)
SUBPROCESS_TIMEOUT_SECONDS = 20

SESSIONS_DB_FILE_NAME = "live_sessions.sqlite3"
SESSION_LEASE_SECONDS = 900
SESSION_STALE_SECONDS = 1800
STEERING_INBOX_DIR_NAME = "steering"
BROADCAST_FILE_NAME = "broadcasts.jsonl"
MAX_BROADCAST_REPLAY = 50

GUARD_UNDECLARED_MESSAGE = "this session has not said what it is doing"
GUARD_OUTSIDE_SCOPE_MESSAGE = "editing outside what this session declared"
CRITIQUE_MAX_ROUNDS = 3
CRITIQUE_MODEL_ID = "claude-opus-5"
CRITIQUE_EFFORT = "medium"
CRITIQUE_MAX_TOKENS = 8000

PROPOSALS_DB_FILE_NAME = "proposals.sqlite3"
PROPOSAL_APPEND_HEADING = "## Shipped since this document was written"
# Shipped work is recorded in its own looked-up document, not the brief: the brief is loaded into
# every session and has to stay short.
SHIPPED_LOG_STEM = "shipped"
SHIPPED_LOG_FILE_NAME = f"{SHIPPED_LOG_STEM}.md"
# A citation of a closed pull request that says, close by, what became of it is not stale.
# Words that also describe an open pull request ("unmerged") do not count.
CLOSED_PR_ACKNOWLEDGED_PATTERN = (
    r"~~|\b(?:closed|supersed|abandon|withdr|replaced|revert|folded|dropped|never merged)"
)
CLOSED_PR_ACKNOWLEDGED_WINDOW = 120
PROPOSAL_MAX_PER_PROJECT = 25

DRIFT_MAX_REPORTED_DOCS = 8

STYLE_MAX_SENTENCE_WORDS = 34
CRITIQUE_MAX_GROWTH_RATIO = 1.5

PLAN_SETTLED_STATUSES = frozenset({"done"})
PLAN_STALLED_STATUSES = frozenset({"blocked"})
PLAN_STATUS_COLUMN_NAMES = frozenset({"status", "state"})
PLAN_EVIDENCE_COLUMN_NAMES = frozenset({"evidence", "remaining", "note", "notes"})
PLAN_OPEN_QUESTION_HEADINGS = ("open question", "open item", "unresolved")
PLAN_MAX_ITEMS_PER_PROJECT = 400
PLAN_MAX_OPEN_QUESTIONS = 20
PLAN_CONTEXT_MAX_ITEMS = 6
PLAN_BEARING_KINDS = frozenset({"milestone", "rollout", "open_questions"})

COLLISION_MAX_REPORTED = 10
DECISION_REVIEW_MAX_SHOWN = 8
DECISIONS_DB_FILE_NAME = "decisions.sqlite3"
PLAN_DONE_WEIGHT = 10
# Shapes of a milestone target that state a year, after commas become spaces.
PLAN_TARGET_DATE_FORMATS: tuple[str, ...] = (
    "%b %d %Y",
    "%B %d %Y",
    "%d %b %Y",
    "%d %B %Y",
)
# Appended to a milestone key a document uses twice, with its count.
PLAN_KEY_SEPARATOR = "-"
HEALTH_DUPLICATE_BODY_OVERLAP = 0.5
MAX_PHRASING_SENTENCE_CHARS = 300
ONBOARDING_STALE_ENTRY_DAYS = 30
ONBOARDING_MAX_REPORTED_DOCS = 8
PLAN_HISTORY_DB_FILE_NAME = "plan_history.sqlite3"
PLAN_HISTORY_MAX_POINTS = 60

PERCENT_MULTIPLIER = 100
PLAN_RESOLVED_QUESTION_MARK = "~~"
PLAN_DECISION_HEADLINE_CHARS = 72
PLAN_DECISION_SEPARATORS = (":", " — ", " – ", " - ", ". ", "? ")
PLAN_MAX_DECISIONS_SHOWN = 3
PLAN_PLACEHOLDER_TITLES = frozenset({"-", "–", "—", "n/a", "na", "tbd", "?"})
PLAN_REFERENCE_COLUMN_NAMES = frozenset(
    {"pr", "prs", "id", "ids", "ref", "refs", "link", "links", "issue", "ticket", "no", "num"}
)

TODOS_DB_FILE_NAME = "todos.sqlite3"
TODO_MAX_STORED = 500
TODO_DB_BUSY_TIMEOUT_SECONDS = 5.0
TODO_UPCOMING_HORIZON_DAYS = 14
TODO_CALENDAR_DAYS = 3
TODO_DATE_FORMAT = "%Y-%m-%d"
TODO_DAY_LABEL_FORMAT = "%a %d %b"
TODO_SHORT_DATE_SEPARATOR = "/"
TODO_WEEKDAY_PREFIX_LENGTH = 3
DAYS_PER_WEEK = 7
TODO_RELATIVE_DAY_WORDS: dict[str, int] = {
    "yesterday": -1,
    "today": 0,
    "tonight": 0,
    "tomorrow": 1,
}
TODO_WEEKDAY_WORDS: dict[str, int] = {
    "mon": 0,
    "tue": 1,
    "wed": 2,
    "thu": 3,
    "fri": 4,
    "sat": 5,
    "sun": 6,
}
TODO_UNDATED_WORDS = frozenset({"none", "someday", "later", "-"})
TODO_MAX_TITLE_CHARS = 200
# Most urgent first; the dashboard's priority view renders in this order.
TODO_PRIORITIES: tuple[str, ...] = ("P0", "P1", "P2", "P3")
TODO_DEFAULT_PRIORITY = "P2"

# --- Task ledger (spine task, and the units built on it) -------------------------------------
# Environment variables.
SPINE_TASKS_DIR_ENV_VAR = "SPINE_TASKS_DIR"
SPINE_TASK_PREFIX_ENV_VAR = "SPINE_TASK_PREFIX"
SPINE_TASK_GATE_ENV_VAR = "SPINE_TASK_GATE"
SPINE_TASK_ID_ENV_VAR = "SPINE_TASK_ID"
# Root of the cards, asked-about files; tests point it at a temp dir.
SPINE_CLAUDE_CONFIG_DIR_ENV_VAR = "SPINE_CLAUDE_CONFIG_DIR"
TASK_GATE_OFF_VALUE = "off"

# Who is refused rather than warned: an attended interactive terminal session only.
CLAUDE_CODE_ENTRYPOINT_ENV_VAR = "CLAUDE_CODE_ENTRYPOINT"
CLAUDE_CODE_SESSION_ATTENDED_ENV_VAR = "CLAUDE_CODE_SESSION_ATTENDED"
CLAUDE_CODE_INTERACTIVE_ENTRYPOINT = "cli"
CLAUDE_CODE_ATTENDED_VALUE = "1"

# Where task files and Chris's card config live.
DEFAULT_TASKS_DIR = "~/dev/docs/tasks"
DEFAULT_CLAUDE_CONFIG_DIR = "~/dev/docs/claude-config"
TASK_CARDS_DIR_NAME = "cards"
TASK_CARD_RULE_FILE_NAME = "_rule.md"
TASK_CARD_LAYOUTS_FILE_NAME = "_layouts.md"
ASKED_ABOUT_FILE_NAME = "asked-about.md"
ASKED_ABOUT_WORDS_FILE_NAME = "asked-about-words.txt"
# Files in the tasks dir that are not tasks start with this; the store skips them.
TASK_NON_TASK_FILE_PREFIX = "_"
TASK_AUDIT_FILE_NAME = "_audit.md"
TASK_CARD_CHANGES_FILE_NAME = "_card-changes.md"
TASK_FILE_SUFFIX = ".md"
DEFAULT_TASK_PREFIX = "T"
TASK_SESSIONS_DB_FILE_NAME = "task_sessions.sqlite3"
TASK_SESSIONS_DB_BUSY_TIMEOUT_SECONDS = 5.0
TASK_GATE_SINCE_FILE_NAME = "TASK_GATE_SINCE"

# Field values. "unset" is the explicit not-yet-decided value for kind and size.
TASK_UNSET = "unset"
TASK_STEP_SUGGESTED = "suggested"
TASK_STEP_SAVED = "saved"
TASK_STEP_CARD_READY = "card_ready"
TASK_STEP_GO = "go"
TASK_STEP_WORKING = "working"
TASK_STEP_NEEDS_YOU = "needs_you"
TASK_STEP_IN_REVIEW = "in_review"
TASK_STEP_DONE = "done"
TASK_STEP_DROPPED = "dropped"
TASK_STEPS: tuple[str, ...] = (
    TASK_STEP_SUGGESTED,
    TASK_STEP_SAVED,
    TASK_STEP_CARD_READY,
    TASK_STEP_GO,
    TASK_STEP_WORKING,
    TASK_STEP_NEEDS_YOU,
    TASK_STEP_IN_REVIEW,
    TASK_STEP_DONE,
    TASK_STEP_DROPPED,
)
TASK_CLOSED_STEPS = frozenset({TASK_STEP_DONE, TASK_STEP_DROPPED})
# Steps before Chris said go; a big task in one of these is not yet cleared to start.
TASK_PRE_GO_STEPS = frozenset({TASK_STEP_SUGGESTED, TASK_STEP_SAVED, TASK_STEP_CARD_READY})
TASK_SIZE_TINY = "tiny"
TASK_SIZE_SMALL = "small"
TASK_SIZE_BIG = "big"
TASK_SIZES: tuple[str, ...] = (TASK_SIZE_TINY, TASK_SIZE_SMALL, TASK_SIZE_BIG, TASK_UNSET)
TASK_KINDS: tuple[str, ...] = (
    "investigation",
    "code",
    "review",
    "design",
    "doc",
    "data",
    "message",
    TASK_UNSET,
)
TASK_SOURCES: tuple[str, ...] = (
    "later",
    "t",
    "session",
    "dashboard",
    "sweep",
    "missed",
    "import",
    "slack",
    "lead",
)
# Optional front matter keys, written only when set, so a task file without them stays valid.
TASK_FIELD_PRIORITY = "priority"
TASK_FIELD_DUE = "due"
TASK_FIELD_AREA = "area"
# The key of the milestone a task belongs to, as its project's plan document names it.
TASK_FIELD_MILESTONE = "milestone"
# While a go waits for the runner's receipt, the dashboard may run the task repo's sync this
# often at most, so the receipt arrives in seconds and not with the next timed sync.
RECEIPT_SYNC_SECONDS = 20
# The milestone value that keeps a task out of every milestone, whatever its ticket says.
TASK_MILESTONE_NONE = "none"
# What a request sends to clear the field, so the task's ticket places it again. Never stored.
TASK_MILESTONE_BY_TICKET = "auto"
TASK_PRIORITY_URGENT = "urgent"
TASK_PRIORITY_HIGH = "high"
TASK_PRIORITY_NORMAL = "normal"
TASK_PRIORITY_LOW = "low"
TASK_PRIORITIES: tuple[str, ...] = (
    TASK_PRIORITY_URGENT,
    TASK_PRIORITY_HIGH,
    TASK_PRIORITY_NORMAL,
    TASK_PRIORITY_LOW,
)
# Imported todos carry P0-P3; read them as the words above.
TASK_LEGACY_PRIORITIES: dict[str, str] = {
    "P0": TASK_PRIORITY_URGENT,
    "P1": TASK_PRIORITY_HIGH,
    "P2": TASK_PRIORITY_NORMAL,
    "P3": TASK_PRIORITY_LOW,
}
TASK_AREA_PLATFORM = "platform"
TASK_AREA_WORKFLOW = "workflow"
TASK_AREA_PERSONAL = "personal"
TASK_AREAS: tuple[str, ...] = (TASK_AREA_PLATFORM, TASK_AREA_WORKFLOW, TASK_AREA_PERSONAL)
TASK_DEFAULT_CLI_SOURCE = "t"
TASK_SESSION_SOURCE = "session"
# Who gave a go. `lead` is the go an approved lead plan gives the tasks it hands out; it is never
# typed on the command line.
TASK_GO_BY_LEAD = "lead"
TASK_GO_BY_TYPED: tuple[str, ...] = ("hook", "dashboard", "cli")
TASK_GO_BY_VALUES: tuple[str, ...] = (*TASK_GO_BY_TYPED, TASK_GO_BY_LEAD)
TASK_MAX_TITLE_CHARS = 200

# Front matter keys, in the order a new task file writes them.
TASK_FIELD_ID = "id"
TASK_FIELD_CREATED_AT = "created_at"
TASK_FIELD_UPDATED_AT = "updated_at"
TASK_FIELDS: tuple[str, ...] = (
    TASK_FIELD_ID,
    "title",
    "kind",
    "size",
    "step",
    "goal",
    "ticket",
    "pr",
    "branch",
    "worktree",
    "owner",
    "go_by",
    "waived",
    "source",
    TASK_FIELD_CREATED_AT,
    TASK_FIELD_UPDATED_AT,
)
# Sections, in the order a new task file writes them.
TASK_SECTION_REQUEST = "Request"
TASK_SECTION_CARD = "Card"
TASK_SECTION_RESULT = "Result so far"
TASK_SECTION_MISSING = "Missing"
TASK_SECTION_NEEDS_YOU = "Needs you"
TASK_SECTION_FEEDBACK = "Feedback"
TASK_SECTION_LOG = "Log"
TASK_SECTIONS: tuple[str, ...] = (
    TASK_SECTION_REQUEST,
    TASK_SECTION_CARD,
    TASK_SECTION_RESULT,
    TASK_SECTION_MISSING,
    TASK_SECTION_NEEDS_YOU,
    TASK_SECTION_FEEDBACK,
    TASK_SECTION_LOG,
)
TASK_FEEDBACK_GENERAL_LINE = "general"
TASK_WAIVED_MARK = "no card"

# Id minting and write lock: a mkdir lock inside the tasks dir (macOS has no flock).
TASK_LOCK_DIR_NAME = ".spine-task.lock"
TASK_LOCK_TIMEOUT_SECONDS = 5.0
TASK_LOCK_STALE_SECONDS = 30.0
TASK_LOCK_POLL_SECONDS = 0.02
# How long a task write waits for a running rebase, before it reads and before it commits.
TASK_REBASE_WAIT_SECONDS = 2.0

# Sync: add, commit only the given paths, one push. Never rebase, stash, reset or add -A.
TASK_SYNC_INDEX_LOCK_RETRIES = 3
TASK_SYNC_INDEX_LOCK_RETRY_SECONDS = 0.2
TASK_SYNC_GIT_TIMEOUT_SECONDS = 10.0
TASK_PUSH_RECOVERY_ATTEMPTS = 3
TASK_PUSH_RECOVERY_WAIT_SECONDS = 3.0
TASK_CAPTURE_PUSH_WAIT_SECONDS = 5.0
TASK_PUSHED_MESSAGE = "on GitHub"
TASK_PUSH_PENDING_MESSAGE = "saved on this Mac, push pending"

# Gate.
TASK_GATE_EXEMPT_AGENT_TYPES = frozenset(
    {
        "Explore",
        "web-fetch",
        "claude-code-guide",
        "statusline-setup",
        "plan-pressure-tester",
        "impl-pressure-tester",
    }
)
# Substrings of an absolute path that exempt it; the tasks dir itself is exempt too
# (paths.tasks_dir()), and so is anything matching TASK_GATE_EXEMPT_PATH_GLOBS.
TASK_GATE_EXEMPT_PATH_FRAGMENTS: tuple[str, ...] = (
    "/scratchpad/",
    "/tmp/",
    "/var/folders/",
    "/.claude/plans/",
)
TASK_GATE_EXEMPT_PATH_GLOBS: tuple[str, ...] = ("*/.claude/projects/*/memory/*",)

# Prompt hook.
TASK_PROMPT_CAPTURE_PREFIXES: dict[str, str] = {
    "later:": "later",
    "track:": "later",
    "missed:": "missed",
}
TASK_PROMPT_FEEDBACK_PREFIX = "card:"
TASK_PROMPT_GO_PHRASES: tuple[str, ...] = ("go", "go ahead", "yes go", "approved")
TASK_PROMPT_WAIVE_PHRASE = "no card"
# A turn that carries one of these tags was written by a program (a peer session's message,
# a notice, an event), not typed: the ledger reads nothing from it.
TASK_PROMPT_MACHINE_TURN_TAGS: tuple[str, ...] = (
    "cross-session-message",
    "agent-message",
    "task-notification",
    "side-sessions-event",
    "ci-monitor-event",
)
# Blocks that sit inside a typed turn. A go or a waiver is never read from inside one.
TASK_PROMPT_PASTE_TAG = "pasted_content"
TASK_PROMPT_EMBEDDED_TAGS: tuple[str, ...] = (TASK_PROMPT_PASTE_TAG, "system-reminder")
# Stands in for an embedded block; padded so the words on either side cannot join into a phrase.
TASK_PROMPT_BLOCK_MARK = " \u2423 "
TASK_PROMPT_REWRITE_TRIGGER = "?"
TASK_PROMPT_CONFUSION_PHRASES: tuple[str, ...] = (
    "what do you mean",
    "no idea what you",
    "what are you talking about",
)
TASK_ASKED_ABOUT_EXCERPT_CHARS = 400
TASK_CARD_RULE_MAX_LINES = 15

# Stop hook.
TASK_STOP_MIN_TOOL_CALLS_WITH_TASK = 3
TASK_STOP_MIN_TOOL_CALLS_WITHOUT_TASK = 8
TASK_REPLY_MAX_LINES_WITHOUT_HEADER = 40

# Freshness and learning.
TASK_STALE_AFTER_HOURS = 24
# A stalled task: a go on file (or at working / in review), quiet this long or left by a session
# that ended. Why it stalled, as the board and the messages say it.
TASK_STALL_QUIET = "quiet"
TASK_STALL_SESSION_ENDED = "session_ended"
TASK_STALL_UNTIMED = "untimed"
TASK_STALL_STEPS = frozenset({TASK_STEP_WORKING, TASK_STEP_IN_REVIEW})
TASK_STALL_LAST_LINE_MAX_CHARS = 120

# Messages to Chris (`spine notify run`): one machine sends, the one the runner runs on.
NOTIFY_STATE_FILE_NAME = "_notify.json"
NOTIFY_SEND_TIMEOUT_SECONDS = 300
NOTIFY_DIGEST_HOUR_DEFAULT = 9
NOTIFY_HOURS_IN_DAY = 24
# A session silent this long is taken as ended: there is no session-end signal to read.
TASK_STALL_SESSION_GONE_HOURS = 2
NOTIFY_LOCK_FILE_NAME = "notify.lock"
# The daily message: how many tasks each part shows, and the milestone's progress bar.
NOTIFY_NEEDS_MAX = 5
NOTIFY_MOVING_MAX = 5
NOTIFY_CLOSED_MAX = 10
NOTIFY_WINDOW_HOURS = 24
# What the log says when the daily pass closes a task; the last one's first word marks the finish.
NOTIFY_CLOSED_WHY_EVENT = "closed by spine: its session reported it finished"
NOTIFY_CLOSED_EVENT = "done"
NOTIFY_CLOSED_COMMIT = "closed by spine, its session finished it"
NOTIFY_NEEDS_TITLE = "NEEDS YOUR DECISION"
NOTIFY_MOVING_TITLE = "MOVING, NOTHING TO DO"
NOTIFY_CLOSED_TITLE = "CLOSED"
NOTIFY_REOPEN_HINT = "Closed by mistake? Reopen it on the board."
NOTIFY_BULLET = "• "
NOTIFY_MORE_NOTE = "{count} more on the board."
NOTIFY_UNREAD_NOTE = (
    "{count} task files could not be read; what they hold is missing here (see Home)."
)
NOTIFY_NO_RECORD = "No progress is on record."
# What a task asks when neither its file nor its note does, each with the suggested answer.
NOTIFY_STOPPED_QUESTION = ("This stopped and nobody is on it. Pick it up again?", "yes")
NOTIFY_FINISHED_QUESTION = ("This looks finished. Close it?", "yes")
NOTIFY_CARD_QUESTION = ("The plan is ready. Start it?", "yes, if the plan on the board looks right")
NOTIFY_REVIEW_QUESTION = ("The result is ready. Close it?", "yes, once you have looked at it")
NOTIFY_DEFAULT_QUESTION = ("It waits for you. Keep it?", "yes, and say what comes next")
NOTIFY_BAR_CELLS = 10
NOTIFY_BAR_DONE = "▓"
NOTIFY_BAR_LEFT = "░"
# What each task's line says, one file per machine in the tasks dir: a session's transcript is
# only on the machine it ran on.
NOTES_FILE_PREFIX = "_notes-"
NOTES_FILE_SUFFIX = ".json"
NOTES_PER_PASS_MAX = 24
# Stopped tasks are read every pass; the rest only from this long before the message is due.
NOTES_LEAD_HOURS = 2
NOTES_PARALLEL_CALLS = 4
NOTES_LINE_MAX_CHARS = 160
NOTES_TASK_TEXT_MAX_CHARS = 6000
SESSION_TAIL_MESSAGES = 2
SESSION_TAIL_MESSAGE_MAX_CHARS = 4000
NOTIFY_ERROR_MAX_CHARS = 300
NOTIFY_NO_PROJECT = "no project"
TASK_UNMOVED_AFTER_DAYS = 7
TASK_RECENTLY_CORRECTED_EXPIRY_DAYS = 30
TASK_CHECKLIST_CAP = 7

# Registry: per-project paths a card must show were read.
REGISTRY_KEY_MUST_READ = "must_read"

# Card gate (`spine guard card`).
# The exit code for a deliberate refusal. Argparse exits 2 on a usage error, so the hook
# refuses only on this code; every other status allows.
TASK_GATE_REFUSE_EXIT_CODE = 10
# Paths exempt wherever these appear in them.
TASK_GATE_EXEMPT_PATH_FRAGMENTS_ANYWHERE: tuple[str, ...] = ("/scratchpad/", "/.claude/plans/")
# Paths whose resolved location sits under one of these (or tempfile.gettempdir()) are exempt.
TASK_GATE_TEMP_ROOTS: tuple[str, ...] = (
    "/tmp",
    "/private/tmp",
    "/var/folders",
    "/private/var/folders",
)
# A subagent writes its own transcript at <dir>/<session-id>/subagents/agent-*.jsonl, next to
# the parent's <dir>/<session-id>.jsonl.
SUBAGENT_TRANSCRIPT_DIR_NAME = "subagents"
SUBAGENT_TRANSCRIPT_PREFIX = "agent-"
TRANSCRIPT_FILE_SUFFIX = ".jsonl"

# Decision briefs: a question under a task's Needs you, kept on one line (`task/decision_briefs.py`).
BRIEF_SEPARATOR = " ¦ "
BRIEF_OPTION_SEPARATOR = " | "
BRIEF_REQUIRED_MARK = "required"
BRIEF_ID_PREFIX = "b"
BRIEF_LEGACY_ID_PREFIX = "r"
BRIEF_ID_HEX = 8
BRIEF_REVISION_HEX = 7
BRIEF_MAX_LINES = 7
BRIEF_LINE_CHARS = 200
BRIEF_MAX_OPTIONS = 5

# The lead's milestone plan (`lead/`): one plan file per milestone, beside the task files.
LEAD_PLANS_DIR_NAME = "lead-plans"
LEAD_PLAN_FILE_SEPARATOR = "--"
LEAD_PLAN_FILE_SUFFIX = ".md"
LEAD_PLAN_STATUS_DRAFT = "draft"
LEAD_PLAN_STATUS_APPROVED = "approved"
LEAD_PLAN_STATUS_HANDED_OUT = "handed_out"
LEAD_PLAN_STATUSES: tuple[str, ...] = (
    LEAD_PLAN_STATUS_DRAFT,
    LEAD_PLAN_STATUS_APPROVED,
    LEAD_PLAN_STATUS_HANDED_OUT,
)
LEAD_MANIFEST_FENCE_INFO = "spine-manifest"
LEAD_MANIFEST_VERSION = 1
LEAD_MANIFEST_DIGEST_HEX = 12
LEAD_MANIFEST_MAX_TASKS = 40
LEAD_TASK_KEY_PATTERN = r"^[a-z0-9]+(?:-[a-z0-9]+)*$"
# Project slugs and milestone keys a plan file is named after and writes verbatim.
LEAD_NAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]*$"
LEAD_MODEL_ID = "claude-opus-5"
LEAD_EFFORT = "high"
LEAD_MAX_TOKENS = 16000
# How much of the milestone's own section of the plan document goes into the prompt.
LEAD_SECTION_MAX_LINES = 120
# Approving and handing out a plan (`lead/handout.py`).
LEAD_TASK_SOURCE = "lead"
LEAD_BODY_DIGEST_HEX = 16
LEAD_FIELD_APPROVED_BODY = "approved_body"
LEAD_FIELD_APPROVED_BY = "approved_by"
LEAD_FIELD_HANDED_OUT = "handed_out"
LEAD_HANDED_OUT_JOINER = ","
LEAD_HANDED_OUT_PAIR = "="
# On a handed-out task: which plan item it is, so a hand-out run again never makes it twice.
TASK_FIELD_LEAD_ITEM = "lead_item"
LEAD_ITEM_TEMPLATE = "{project}--{milestone}#{key}@{body}"

# The morning briefing (`lead/briefing.py`): one message, by project, in this section order.
BRIEFING_SECTION_STALLED = "stalled"
BRIEFING_SECTION_WAITS = "waits"
BRIEFING_SECTION_MOVED = "moved"
BRIEFING_SECTION_NEXT = "next"
BRIEFING_SECTIONS: tuple[str, ...] = (
    BRIEFING_SECTION_STALLED,
    BRIEFING_SECTION_WAITS,
    BRIEFING_SECTION_MOVED,
    BRIEFING_SECTION_NEXT,
)
BRIEFING_SECTION_LABELS: dict[str, str] = {
    BRIEFING_SECTION_STALLED: "Stalled",
    BRIEFING_SECTION_WAITS: "Waits on you",
    BRIEFING_SECTION_MOVED: "Moved",
    BRIEFING_SECTION_NEXT: "Next",
}
BRIEFING_WINDOW_HOURS = 24
# Lines per section in one project's block; seven in all, so each section gets a say.
BRIEFING_SECTION_CAPS: dict[str, int] = {
    BRIEFING_SECTION_STALLED: 2,
    BRIEFING_SECTION_WAITS: 2,
    BRIEFING_SECTION_MOVED: 2,
    BRIEFING_SECTION_NEXT: 1,
}
BRIEFING_LINE_CHARS = 140
BRIEFING_NO_PROJECT = "no project"
BRIEFING_PROBLEMS_TITLE = "Could not read"
# Other modules' lines, as `module:function`; a module that is not there is skipped. When one
# runs, its lines replace the briefing's own waits lines, so a question is never listed twice.
BRIEFING_EXTRA_SOURCES: tuple[str, ...] = ("spine.taskboard.stalled:briefing_lines",)
