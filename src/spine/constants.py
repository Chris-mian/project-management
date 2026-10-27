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
REGISTRY_BARE_KEY_EXTRA_CHARS = "-_"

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

# Rows that say which project a session belongs to, not which documents it was given. They carry
# no chosen set, so anything reading picks as selections — the task path, the daily summary —
# has to skip them.
ATTACHMENT_PICK_REASONS: frozenset[str] = frozenset(
    {PICK_REASON_AMBIGUOUS_INDEX, PICK_REASON_ATTACHED}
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

SEGMENTED_DOC_KINDS: frozenset[DocKind] = frozenset(
    {DocKind.DECISION_LOG, DocKind.OPEN_QUESTIONS}
)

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
