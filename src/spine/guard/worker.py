"""The guard for a background run: a tool call is refused unless it is on the list.

A background run has nobody to ask, and Claude's own allow rules come from the user's settings,
which are far wider than an unattended run should have. So this hook is the gate, and it fails
closed: a tool, command or path it does not recognise is refused with a reason the worker can
act on.

Two phases. `card` may only read. `work` may also write inside the task's own folders, commit,
push the task's branch and open a draft pull request. Neither may merge, deploy, post to other
people, or call a tool that writes to another system.

Under full trust (`"trust": "full"` in the settings) none of that list applies: the guard
refuses only the hard stops in `hardstops.py`, and logs each one so the runner can turn it into
a question for the owner.

It is a guardrail for an honest worker, not a sandbox: an allowed test command runs the
repository's own code.
"""

from __future__ import annotations

import fnmatch
import glob
import json
import os
import re
import shlex
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from .hardstops import (
    PROTECTED_BRANCHES,
    TRUST_FULL,
    TRUST_LOCKED,
    HardStops,
    HardStopsError,
    RepoOf,
    RepoRule,
    hard_stop_problem,
    parse_hard_stops,
    parse_repo_rules,
    repo_of,
)

PHASE_CARD = "card"
PHASE_WORK = "work"
PHASES = (PHASE_CARD, PHASE_WORK)
POLICY_ENV_VAR = "SPINE_RUNNER_POLICY"
GUARD_LOG_ENV_VAR = "SPINE_RUNNER_GUARD_LOG"
TRUST_LEVELS = (TRUST_LOCKED, TRUST_FULL)
# A guard log line that starts with this is a hard stop: `stop<TAB>tool<TAB>what`.
HARD_STOP_LOG_MARK = "stop"
# An agent started with this isolation works where the guard cannot see it.
REMOTE_ISOLATION = "remote"

BASH_TOOL = "Bash"
EDIT_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
READ_TOOL = "Read"
GREP_TOOL = "Grep"
GLOB_TOOL = "Glob"
SEARCH_TOOLS = frozenset({GREP_TOOL, GLOB_TOOL})
MCP_PREFIX = "mcp__"
# Tools that touch nothing outside the run itself.
HARMLESS_TOOLS = frozenset(
    {
        "ToolSearch",
        "TodoWrite",
        "TaskCreate",
        "TaskUpdate",
        "TaskList",
        "TaskGet",
        "TaskOutput",
        "BashOutput",
        "KillShell",
        "StructuredOutput",
        "Skill",
    }
)
AGENT_TOOLS = frozenset({"Agent", "Task"})
AGENT_ISOLATION_KEY = "isolation"
WEB_TOOLS = frozenset({"WebSearch"})

HARMLESS_REDIRECT_TARGETS = frozenset({"/dev/null", "/dev/stderr", "/dev/stdout"})
# A redirect target the guard can check by reading it: no quotes, escapes or patterns.
PLAIN_PATH_WORD = re.compile(r"^[A-Za-z0-9_./~+@%,:=-]+$")
FD_DUPLICATE_WORD = re.compile(r"^(\d+|-)$")
GLOB_CHARS = "*?["
GLOB_MATCH_LIMIT = 5000
SHORT_FLAG_LENGTH = len("-x")
HOME_PREFIX = "~/"
# zsh turns a word that starts with `=` into the path of the program of that name.
PROGRAM_PATH_PREFIX = "="
PROGRAM_PATH_WORD = re.compile(r"^=[\w.+-]+$")
# A shell pattern spelled `[^x]` means what Python spells `[!x]`.
SHELL_NEGATED_SET = "[^"
PYTHON_NEGATED_SET = "[!"
HOME_WORD = "~"
FLAGS_END = "--"
# Wrappers that run the command after them unchanged.
WRAPPERS: tuple[tuple[str, ...], ...] = (("rtk", "proxy"), ("rtk",))
GIT_DIR_NAME = ".git"
# Inside a writable folder, these still stay closed: they change what CI or Claude itself runs.
CLOSED_SUBPATHS: tuple[tuple[str, ...], ...] = ((".github", "workflows"), (".claude",))

SECRET_DIRS: tuple[str, ...] = (
    "~/.ssh",
    "~/.aws",
    "~/.gnupg",
    "~/.kube",
    "~/.docker",
    "~/.config/gh",
    "~/.config/anthropic",
    "~/.config/gcloud",
    "~/Library/Keychains",
)
SECRET_FILES: tuple[str, ...] = (
    "~/.netrc",
    "~/.npmrc",
    "~/.pypirc",
    "~/.graphd/token",
    "~/.claude/.credentials.json",
    "~/.git-credentials",
    "~/.config/git/credentials",
)
SECRET_NAME_PATTERNS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.pem",
    "*.p12",
    "*.keychain",
    "*.keychain-db",
    "id_rsa*",
    "id_ed25519*",
    "id_ecdsa*",
    ".envrc",
    ".netrc",
    ".pypirc",
    ".dev.vars",
    "*.tfstate",
    "*.tfstate.*",
    "settings.local.json",
    "credentials*.json",
)
SECRET_NAME_EXCEPTIONS: tuple[str, ...] = (".env.example", ".env.sample", ".env.template")

SIMPLE_READ_COMMANDS = frozenset(
    {
        "ls",
        "pwd",
        "cat",
        "head",
        "tail",
        "wc",
        "sort",
        "uniq",
        "cut",
        "tr",
        "diff",
        "cmp",
        "comm",
        "stat",
        "file",
        "which",
        "echo",
        "printf",
        "true",
        "false",
        "date",
        "basename",
        "dirname",
        "realpath",
        "jq",
        "rg",
        "grep",
        "egrep",
        "fgrep",
        "tree",
        "du",
        "df",
        "nl",
        "column",
        "test",
        "[",
        "md5",
        "md5sum",
        "shasum",
        "sha256sum",
        "uname",
        "find",
        "sed",
    }
)
# Flags that make an otherwise read-only command write a file or run a program.
# Long flags are matched with their abbreviations (`--outp` is `--output`).
REFUSED_LONG_FLAGS: dict[str, tuple[str, ...]] = {
    "sort": ("--output", "--compress-program"),
    "rg": ("--pre", "--pre-glob", "--hostname-bin"),
    "file": ("--compile",),
}
# One-letter flags, refused wherever the letter sits in a `-abc` cluster.
REFUSED_FLAG_LETTERS: dict[str, str] = {"sort": "o", "tree": "o", "file": "C"}
# Single-dash words, refused by prefix (`-exec` also covers `-execdir`).
REFUSED_WORD_PREFIXES: dict[str, tuple[str, ...]] = {
    "find": ("-delete", "-exec", "-ok", "-fprint", "-fls"),
}
SED_ADDRESS = r"(\d+|\$|/[^/]*/)"
SED_PRINT_SCRIPT = re.compile(rf"^{SED_ADDRESS}(,{SED_ADDRESS})?p$")
# Commands that search the folder they are in when given no path.
RECURSIVE_READERS = frozenset({"rg", "grep", "egrep", "fgrep"})
# Commands that show names and sizes, never what a file holds.
NAME_ONLY_COMMANDS = frozenset(
    {
        "ls",
        "find",
        "tree",
        "du",
        "df",
        "stat",
        "test",
        "[",
        "file",
        "which",
        "realpath",
        "basename",
        "dirname",
        "echo",
        "printf",
        "pwd",
    }
)

GIT_READ_SUBCOMMANDS = frozenset(
    {
        "status",
        "log",
        "show",
        "diff",
        "blame",
        "ls-files",
        "grep",
        "rev-parse",
        "rev-list",
        "merge-base",
        "describe",
        "shortlog",
        "cat-file",
        "ls-tree",
        "show-ref",
        "name-rev",
    }
)
# Refused on every git command, abbreviations included: they write a file or run a program.
GIT_REFUSED_LONG_FLAGS: tuple[str, ...] = (
    "--output",
    "--open-files-in-pager",
    "--ext-diff",
    "--upload-pack",
    "--exec",
    "--receive-pack",
    "--no-index",
)
GIT_GREP_PAGER_LETTER = "O"
GIT_FETCH_FLAGS = frozenset({"-q", "--quiet", "--tags", "--no-tags"})
GIT_NAME = re.compile(r"^[A-Za-z0-9._/-]+$")
GIT_NAME_SLOT = "<name>"
GIT_HEAD = "HEAD"
# Subcommands that read only in some forms.
GIT_BRANCH_LIST_FLAGS = frozenset(
    {"-a", "-r", "-v", "-vv", "--all", "--remotes", "--list", "-l", "--show-current"}
)
# With one of these, a name after it is a pattern or a commit, not a branch to create.
GIT_BRANCH_QUERY_FLAGS = frozenset({"--list", "-l", "--contains", "--merged", "--no-merged"})
# The only argument lists these subcommands take; a name slot holds one plain name.
GIT_EXACT_FORMS: dict[str, tuple[tuple[str, ...], ...]] = {
    "worktree": (("list",), ("list", "--porcelain")),
    "stash": (("list",),),
    "remote": ((), ("-v",), ("show", GIT_NAME_SLOT), ("get-url", GIT_NAME_SLOT)),
    "config": (("--get", GIT_NAME_SLOT), ("--get-all", GIT_NAME_SLOT), ("--list",), ("-l",)),
}
GIT_LISTING_SUBCOMMANDS = frozenset({"branch", "tag"})
GIT_ADD_FLAGS = frozenset(
    {"-A", "--all", "-u", "--update", "-N", "--intent-to-add", "-v", "--verbose"}
)
GIT_COMMIT_FLAGS = frozenset(
    {"-a", "--all", "-q", "--quiet", "-s", "--signoff", "--allow-empty", "-v", "--verbose"}
)
GIT_COMMIT_VALUE_FLAGS = frozenset({"-m", "--message", "-am", "-F", "--file"})
GIT_RESET_FLAGS = frozenset({"--soft", "--mixed", "-q", "--quiet"})
# A reset may only step back along its own branch; another ref would bring in its files.
GIT_OWN_HISTORY_REF = re.compile(r"^HEAD([~^]\d*)*$")
GIT_RESTORE_FLAGS = frozenset({"--staged", "-S", "--worktree", "-W", "-q", "--quiet"})
GIT_RESTORE_VALUE_FLAGS = frozenset({"--source", "-s"})
GIT_MV_FLAGS = frozenset({"-k", "-f", "-n", "-v"})
GIT_RM_FLAGS = frozenset({"-r", "-f", "-q", "--cached", "-n", "--dry-run"})
GIT_CHECKOUT_FLAGS = frozenset({"-q", "-f", "--ours", "--theirs", GIT_HEAD})
GIT_MERGE_FLAGS = frozenset({"--abort", "--continue", "--no-edit", "--no-ff", "--ff-only"})
GIT_PUSH_FLAGS = frozenset({"-u", "--set-upstream", "-q", "--quiet", "-v", "--progress"})
GIT_REMOTE = "origin"

GH_READ_FORMS: frozenset[tuple[str, str]] = frozenset(
    {
        ("pr", "view"),
        ("pr", "list"),
        ("pr", "diff"),
        ("pr", "checks"),
        ("pr", "status"),
        ("issue", "view"),
        ("issue", "list"),
        ("issue", "status"),
        ("run", "view"),
        ("run", "list"),
        ("repo", "view"),
    }
)
GH_AUTH_STATUS: tuple[str, ...] = ("auth", "status")
GH_SEARCH = "search"
GH_API = "api"
GH_API_FLAGS = frozenset({"--paginate", "--slurp", "--include", "-i", "--verbose"})
GH_API_VALUE_FLAGS = frozenset(
    {"--jq", "-q", "--template", "-t", "--header", "-H", "--method", "-X", "--cache"}
)
GH_API_METHOD_FLAGS: tuple[str, ...] = ("--method", "-X")
GH_API_READ_METHOD = "GET"
GH_GRAPHQL = "graphql"
GH_PR_CREATE_DRAFT_FLAGS = frozenset({"--draft", "-d"})
GH_PR_CREATE_FLAGS = GH_PR_CREATE_DRAFT_FLAGS | {"--fill", "--fill-first", "--fill-verbose"}
GH_PR_EDIT_FLAGS = frozenset({"--title", "-t", "--body", "-b", "--body-file", "-F"})
GH_PR_HEAD_FLAGS: tuple[str, ...] = ("--head", "-H")
GH_PR_CREATE_VALUE_FLAGS = GH_PR_EDIT_FLAGS | {"--base", "-B", *GH_PR_HEAD_FLAGS}

SPINE_READ_FORMS: frozenset[tuple[str, ...]] = frozenset(
    {("task", "show"), ("task", "list"), ("taskboard",)}
)
SPINE_ID_FLAG = "--id"
# Per verb: the flags that stand alone, and the flags that take a value. Nothing else passes,
# so an abbreviation such as `--ste` is refused instead of being read as `--step`.
SPINE_OWN_TASK_VERBS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "step": (frozenset(), frozenset({SPINE_ID_FLAG, "--result", "--missing"})),
    "ask": (frozenset(), frozenset({SPINE_ID_FLAG, "--question"})),
    "inbox": (frozenset({"--take"}), frozenset({SPINE_ID_FLAG})),
}

FILE_WRITE_COMMANDS = frozenset({"mkdir", "touch", "cp", "mv", "rm", "chmod", "tee"})
FILE_WRITE_FLAG = re.compile(r"^-[A-Za-z]+$")
# `-t <folder>` names the destination first in some versions of cp and mv.
TARGET_FIRST_LETTER = "t"
TARGET_FIRST_COMMANDS = frozenset({"cp", "mv"})
CHMOD_FLAGS = frozenset({"-R", "-h", "-f", "-v"})
CHMOD_MODE = re.compile(r"^([0-7]{3,4}|[ugoa]*[-+=][rwxXst]*(,[ugoa]*[-+=][rwxXst]*)*)$")
# Test, lint and build commands a work run may use in any repository.
DEFAULT_WORK_PREFIXES: tuple[tuple[str, ...], ...] = (
    ("uv", "run", "pytest"),
    ("uv", "run", "ruff"),
    ("uv", "sync"),
    ("uvx", "ruff"),
    ("python", "-m", "pytest"),
    ("python3", "-m", "pytest"),
    ("node", "--test"),
    ("npm", "test"),
    ("npm", "run", "test"),
    ("npm", "run", "lint"),
    ("npm", "ci"),
    ("pnpm", "test"),
    ("pnpm", "lint"),
    ("pnpm", "install", "--frozen-lockfile"),
    ("cargo", "test"),
    ("cargo", "check"),
    ("go", "test"),
    ("go", "vet"),
    ("make", "test"),
    ("make", "lint"),
)
# After an allowed test command, flags that run a program or a file named on the command
# line instead of the repository's own tests.
REFUSED_AFTER_PREFIX: dict[str, tuple[str, ...]] = {
    "go": ("-exec", "-toolexec", "-vettool", "-o", "-overlay", "-modfile"),
    "uv sync": (
        "--python",
        "-p",
        "--directory",
        "--project",
        "--index-url",
        "--extra-index-url",
        "--index",
        "--default-index",
        "--find-links",
        "-f",
        "--config-file",
    ),
    "npm": ("--script-shell", "--prefix", "-C"),
    "pnpm": ("--script-shell", "--prefix", "--dir", "-C"),
    "make": ("--eval", "-f", "--file", "--makefile", "-C", "--directory"),
    "node": (
        "-e",
        "--eval",
        "-p",
        "--print",
        "-r",
        "--require",
        "--import",
        "--loader",
        "--experimental-loader",
    ),
    "cargo": ("--config", "--manifest-path", "--target-dir"),
    "just": (
        "--justfile",
        "-f",
        "--working-directory",
        "-d",
        "--shell",
        "--shell-arg",
        "--set",
        "--command",
        "-c",
        "--evaluate",
        "--edit",
        "-e",
        "--init",
        "--choose",
        "--chooser",
    ),
}
# These read `NAME=value` words as settings that can name a program to run.
ASSIGNMENT_REFUSED_COMMANDS = frozenset({"make"})
# A word shaped like this may point outside the task's folders, so it is resolved.
FAR_PATH_STARTS: tuple[str, ...] = ("/", "~")
PARENT_DIR = ".."
URL_MARK = "://"

ASK_HINT = (
    "If the task needs it, record that with "
    '`spine task ask --id {task_id} --question "<what you need and why>"` '
    "and carry on with what does not depend on it."
)


@dataclass(frozen=True, slots=True)
class RunPolicy:
    """What one background run may do. Written by the runner, read by this guard."""

    task_id: str
    phase: str
    cwd: Path
    roots: tuple[Path, ...] = ()
    branch: str = ""
    bash_allow: tuple[tuple[str, ...], ...] = ()
    mcp_read: tuple[str, ...] = ()
    allow_web_search: bool = False
    trust: str = TRUST_LOCKED
    # Under full trust: the repositories the runner knows, which of them are the owner's own,
    # the hard stops from the settings, and files the run may not change.
    repos: tuple[RepoRule, ...] = ()
    hard_stops: HardStops = field(default_factory=HardStops)
    protected: tuple[str, ...] = ()

    @property
    def is_full_trust(self) -> bool:
        return self.trust == TRUST_FULL

    def as_json(self) -> str:
        return json.dumps(
            {
                "task_id": self.task_id,
                "phase": self.phase,
                "cwd": str(self.cwd),
                "roots": [str(root) for root in self.roots],
                "branch": self.branch,
                "bash_allow": [" ".join(prefix) for prefix in self.bash_allow],
                "mcp_read": list(self.mcp_read),
                "allow_web_search": self.allow_web_search,
                "trust": self.trust,
                "repos": [repo.as_dict() for repo in self.repos],
                "hard_stops": self.hard_stops.as_dict(),
                "protected": list(self.protected),
            },
            indent=2,
        )


class PolicyError(ValueError):
    """The policy file is missing or does not describe a run."""


def _strings(*, value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(item for item in value if isinstance(item, str) and item.strip())


def parse_policy(*, text: str) -> RunPolicy:
    """Read a policy written by `RunPolicy.as_json`. Raises PolicyError when it is unusable."""
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as cause:
        raise PolicyError(f"the run policy is not JSON: {cause}") from cause
    if not isinstance(raw, dict):
        raise PolicyError("the run policy is not an object")
    phase = raw.get("phase")
    task_id = raw.get("task_id")
    cwd = raw.get("cwd")
    if phase not in PHASES or not isinstance(task_id, str) or not isinstance(cwd, str):
        raise PolicyError("the run policy needs task_id, cwd and a phase of card or work")
    trust = raw.get("trust", TRUST_LOCKED)
    if trust not in TRUST_LEVELS:
        raise PolicyError(f"the run policy has an unknown trust level {trust!r}")
    try:
        hard_stops = parse_hard_stops(raw=raw.get("hard_stops"))
    except HardStopsError as cause:
        raise PolicyError(str(cause)) from cause
    return RunPolicy(
        task_id=task_id,
        phase=phase,
        cwd=Path(cwd),
        roots=tuple(Path(root) for root in _strings(value=raw.get("roots"))),
        branch=raw.get("branch") if isinstance(raw.get("branch"), str) else "",
        bash_allow=tuple(tuple(prefix.split()) for prefix in _strings(value=raw.get("bash_allow"))),
        mcp_read=_strings(value=raw.get("mcp_read")),
        allow_web_search=raw.get("allow_web_search") is True,
        trust=trust,
        repos=parse_repo_rules(raw=raw.get("repos")),
        hard_stops=hard_stops,
        protected=_strings(value=raw.get("protected")),
    )


@dataclass(frozen=True, slots=True)
class Verdict:
    allowed: bool
    reason: str = ""
    # What a fully trusted run was stopped from doing; the runner asks the owner about it.
    stopped: str = ""

    @property
    def is_hard_stop(self) -> bool:
        return bool(self.stopped)


ALLOW = Verdict(allowed=True)


HARD_STOP_REASON = (
    "Hard stop: the background run may not {what}. The runner records this as a question for "
    + "the owner, and the task waits for the answer. Do not try another way around it; finish "
    + "what does not depend on it."
)


def _hard_stop(*, what: str) -> Verdict:
    return Verdict(allowed=False, reason=HARD_STOP_REASON.format(what=what), stopped=what)


def _refuse(*, policy: RunPolicy, what: str) -> Verdict:
    return Verdict(
        allowed=False,
        reason=f"The background run may not {what}. " + ASK_HINT.format(task_id=policy.task_id),
    )


# --- paths -------------------------------------------------------------------------------


def _resolved(*, raw: str, cwd: Path) -> Path:
    """Where `raw` really points: relative to `cwd`, with symlinks followed."""
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = cwd / path
    return path.resolve()


def _folded(*, path: Path) -> Path:
    """The path as the file system compares it: without regard to upper and lower case."""
    return Path(str(path).casefold())


def _plain_name(*, part: str) -> str:
    """A folder name as the file system may match it: case and odd characters set aside."""
    return "".join(char for char in part if char.isascii() and char.isprintable()).casefold()


def is_secret_path(*, raw: str, cwd: Path) -> bool:
    """Whether a path names credentials. Best effort: by folder, by file, by name."""
    try:
        path = _resolved(raw=raw, cwd=cwd)
    except (OSError, RuntimeError, ValueError):
        # Too long or malformed to be a path at all (a commit message, say).
        return False
    folded = _folded(path=path)
    for folder in SECRET_DIRS:
        base = _folded(path=Path(folder).expanduser().resolve())
        if folded == base or base in folded.parents:
            return True
    if any(folded == _folded(path=Path(name).expanduser().resolve()) for name in SECRET_FILES):
        return True
    name = folded.name
    if any(fnmatch.fnmatchcase(name, pattern) for pattern in SECRET_NAME_EXCEPTIONS):
        return False
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in SECRET_NAME_PATTERNS)


def is_writable_path(*, raw: str, cwd: Path, policy: RunPolicy) -> bool:
    """Whether a work run may create or change this path."""
    if policy.phase != PHASE_WORK or not raw:
        return False
    try:
        path = _resolved(raw=raw, cwd=cwd)
    except (OSError, RuntimeError, ValueError):
        return False
    for root in policy.roots:
        try:
            base = root.expanduser().resolve()
            relative = path.relative_to(base)
        except (OSError, RuntimeError, ValueError):
            continue
        parts = tuple(_plain_name(part=part) for part in relative.parts)
        if not parts:
            return False
        if GIT_DIR_NAME in parts:
            return False
        return not any(parts[: len(closed)] == closed for closed in CLOSED_SUBPATHS)
    return False


# --- shell -------------------------------------------------------------------------------


@dataclass(slots=True)
class SimpleCommand:
    """One command between separators, with its redirect targets pulled out."""

    text: str = ""
    redirects: list[str] = field(default_factory=list)


class ShellRefusal(ValueError):
    """The command line uses shell syntax the guard will not reason about."""


SEPARATOR_CHARS = ";&|\n"
WORD_END_CHARS = " \t\n;&|<>"
BLANK_CHARS = " \t"


def _read_redirect_target(*, command: str, start: int) -> tuple[str, int]:
    """The word after a `>` and the index just past it; "" when it only joins two outputs.

    The word must be a plain path: with quotes, escapes, patterns or `>(...)` the shell would
    write somewhere other than what is read here.
    """
    index = start
    is_duplicate = index < len(command) and command[index] == "&"
    if is_duplicate:
        index += 1
    while index < len(command) and command[index] in BLANK_CHARS:
        index += 1
    begin = index
    while index < len(command) and command[index] not in WORD_END_CHARS:
        index += 1
    word = command[begin:index]
    if is_duplicate:
        if FD_DUPLICATE_WORD.match(word):
            return "", index
        raise ShellRefusal("`>&` with a file (write `> file 2>&1`)")
    if not PLAIN_PATH_WORD.match(word) or word.startswith(PROGRAM_PATH_PREFIX):
        raise ShellRefusal("a redirect whose target is not a plain path")
    return word, index


def split_command_line(*, command: str) -> list[SimpleCommand]:
    """Split a command line into simple commands.

    Refuses what it cannot check by reading: command substitution, variable expansion,
    subshells, input redirects, here-documents and comments.
    """
    commands = [SimpleCommand()]
    buffer: list[str] = []
    quote = ""
    index = 0

    def flush() -> None:
        commands[-1].text += "".join(buffer)
        buffer.clear()

    while index < len(command):
        char = command[index]
        is_continuation = char == "\\" and command[index + 1 : index + 2] == "\n"
        if quote == "'":
            buffer.append(char)
            if char == "'":
                quote = ""
            index += 1
            continue
        if char == "`":
            raise ShellRefusal("backticks (command substitution)")
        if char == "$":
            raise ShellRefusal("`$` (a variable or command substitution)")
        if is_continuation:
            # The shell deletes a backslash-newline, inside double quotes too.
            index += 2
            continue
        if quote == '"':
            buffer.append(char)
            if char == "\\" and index + 1 < len(command):
                buffer.append(command[index + 1])
                index += 1
            elif char == '"':
                quote = ""
            index += 1
            continue
        if char == "\\" and index + 1 < len(command):
            buffer.append(char)
            buffer.append(command[index + 1])
            index += 2
            continue
        if char in "'\"":
            quote = char
            buffer.append(char)
        elif char == "#" and (not buffer or buffer[-1] in BLANK_CHARS):
            raise ShellRefusal("`#` (a comment; the shell and this check read it differently)")
        elif char in "()":
            raise ShellRefusal("parentheses (a subshell)")
        elif char in "{}":
            raise ShellRefusal("braces (they expand into several paths)")
        elif char == "<":
            raise ShellRefusal("`<` (an input redirect or here-document)")
        elif char == ">":
            # `2>` and `&>`: the file descriptor belongs to the redirect, not the command.
            while buffer and (buffer[-1].isdigit() or buffer[-1] == "&"):
                if len(buffer) > 1 and buffer[-2] not in BLANK_CHARS:
                    break
                buffer.pop()
            flush()
            index += 1
            if index < len(command) and command[index] == ">":
                index += 1
            target, index = _read_redirect_target(command=command, start=index)
            if target:
                commands[-1].redirects.append(target)
            continue
        elif char in SEPARATOR_CHARS:
            flush()
            commands.append(SimpleCommand())
        else:
            buffer.append(char)
        index += 1
    if quote:
        raise ShellRefusal("an unclosed quote")
    flush()
    return [item for item in commands if item.text.strip() or item.redirects]


def _strip_wrappers(*, tokens: list[str]) -> list[str]:
    for wrapper in WRAPPERS:
        if tuple(tokens[: len(wrapper)]) == wrapper:
            return tokens[len(wrapper) :]
    return tokens


# --- flags -------------------------------------------------------------------------------


def _before_flags_end(*, tokens: Sequence[str]) -> Sequence[str]:
    """The tokens before a lone `--`; after it everything is an operand."""
    return tokens[: tokens.index(FLAGS_END)] if FLAGS_END in tokens else tokens


def _is_long_flag(*, token: str, flag: str) -> bool:
    """Whether `token` is `flag`, `flag=value`, or an abbreviation of it such as `--outp`."""
    name = token.partition("=")[0]
    return name.startswith("--") and len(name) > len("--") and flag.startswith(name)


def _refused_flag(
    *,
    tokens: Sequence[str],
    long_flags: Sequence[str] = (),
    letters: str = "",
    word_prefixes: Sequence[str] = (),
) -> str | None:
    """The first token that is a refused flag in any spelling the command accepts."""
    for token in tokens:
        if any(token.startswith(prefix) for prefix in word_prefixes):
            return token
    for token in _before_flags_end(tokens=tokens):
        if not token.startswith("-") or token == "-":
            continue
        if token.startswith("--"):
            if any(_is_long_flag(token=token, flag=flag) for flag in long_flags):
                return token
        elif any(letter in token[1:] for letter in letters):
            return token
    return None


def _positionals(*, tokens: Sequence[str]) -> list[str]:
    return [token for token in tokens if not token.startswith("-")]


def _parse_flags(
    *, tokens: Sequence[str], flags: frozenset[str], value_flags: frozenset[str] = frozenset()
) -> tuple[dict[str, str], list[str]] | None:
    """Split tokens into known flags and operands; None when any other flag is present.

    Flags are matched exactly, so an abbreviation, an attached value (`-XPOST`) or a value
    given to a flag that takes none (`--draft=false`) is refused.
    """
    found: dict[str, str] = {}
    operands: list[str] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        name, has_equals, value = token.partition("=")
        if token == FLAGS_END:
            operands.extend(tokens[index + 1 :])
            break
        if token in flags:
            found[token] = ""
        elif token in value_flags:
            if index + 1 >= len(tokens):
                return None
            found[token] = tokens[index + 1]
            index += 1
        elif has_equals and name.startswith("--") and name in value_flags:
            found[name] = value
        elif token.startswith("-") and token != "-":
            return None
        else:
            operands.append(token)
        index += 1
    return found, operands


# --- paths in a command ------------------------------------------------------------------

CurrentBranch = Callable[[Path], str]


def current_branch(cwd: Path) -> str:
    """The branch checked out in `cwd`, or "" when git cannot say."""
    try:
        done = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


@dataclass(slots=True)
class _Context:
    policy: RunPolicy
    cwd: Path
    branch_of: CurrentBranch
    # Paths a command earlier on the line may have created as a link to somewhere else.
    fresh: list[Path] = field(default_factory=list)

    @property
    def is_work(self) -> bool:
        return self.policy.phase == PHASE_WORK

    # Folders `mkdir` made earlier on the line, which a later `cd` may enter.
    made: list[Path] = field(default_factory=list)

    @property
    def is_in_roots(self) -> bool:
        """Whether the line is now inside one of the task's own folders."""
        for root in self.policy.roots:
            base = root.expanduser().resolve()
            if self.cwd == base or base in self.cwd.parents:
                return True
        return False

    @property
    def is_in_worktree(self) -> bool:
        """Whether the line is inside the worktree of the task's own branch.

        The results folder is one of the task's folders too, but it sits in another
        repository, where a commit or reset would act on work that is not the task's.
        """
        if not self.policy.branch:
            return False
        base = self.policy.cwd.expanduser().resolve()
        return self.cwd == base or base in self.cwd.parents


def _has_glob(*, text: str) -> bool:
    return any(char in text for char in GLOB_CHARS)


def _lexical(*, raw: str, cwd: Path) -> Path:
    """Where `raw` points by its text alone, without following links."""
    return Path(os.path.normpath(cwd / Path(raw).expanduser()))


def _write_problem(*, raw: str, context: _Context) -> str | None:
    """None when a work run may create or change `raw`, else what was refused."""
    if _has_glob(text=raw):
        return f"change {raw}: name the files, a pattern is not checked"
    if not is_writable_path(raw=raw, cwd=context.cwd, policy=context.policy):
        return f"change {raw}: it is outside this task's own folders"
    target = _lexical(raw=raw, cwd=context.cwd)
    if any(target == made or made in target.parents for made in context.fresh):
        return f"change {raw} on the line that creates it; run that as a separate command"
    return None


def _may_be_link(*, raw: str, cwd: Path) -> bool:
    """Whether copying or moving `raw` could leave a link that points somewhere else."""
    source = _lexical(raw=raw, cwd=cwd)
    return source.is_symlink() or source.is_dir()


def _path_words(*, token: str) -> list[str]:
    """The parts of a token that may name a file: itself, a `--flag=value`, a `key=@file`."""
    words = [] if token.startswith("-") else [token]
    _, has_equals, value = token.partition("=")
    if has_equals and value:
        words.append(value)
    return [word.removeprefix("@") for word in words if word.removeprefix("@")]


def _expanded(*, word: str, cwd: Path) -> list[str]:
    """The word, plus every existing path the shell would expand it to when it is a pattern."""
    if not _has_glob(text=word):
        return [word]
    pattern = Path(word.replace(SHELL_NEGATED_SET, PYTHON_NEGATED_SET)).expanduser()
    full = str(pattern if pattern.is_absolute() else cwd / pattern)
    try:
        matches = glob.iglob(full, include_hidden=True)
        found = [match for _, match in zip(range(GLOB_MATCH_LIMIT + 1), matches, strict=False)]
    except (OSError, ValueError, re.error) as problem:
        raise ValueError(f"cannot expand {word}") from problem
    if len(found) > GLOB_MATCH_LIMIT:
        raise ValueError(f"{word} matches too many paths to check")
    return [word, *found]


def _pattern_folder(*, word: str) -> str:
    """The folder a pattern starts from: the path before its first pattern character."""
    cut = min(word.index(char) for char in GLOB_CHARS if char in word)
    return os.path.dirname(word[:cut]) or "."


def _holds_secrets(*, raw: str, cwd: Path) -> bool:
    """Whether reading everything under `raw` would read a credentials folder or file."""
    try:
        folder = _resolved(raw=raw, cwd=cwd)
    except (OSError, RuntimeError, ValueError):
        return False
    folder = _folded(path=folder)
    for name in (*SECRET_DIRS, *SECRET_FILES):
        secret = _folded(path=Path(name).expanduser().resolve())
        if folder == secret or folder in secret.parents:
            return True
    return False


def _token_problem(*, token: str, context: _Context) -> str | None:
    """None unless the token names credentials or a path only the shell can work out."""
    for word in _path_words(token=token):
        if word.startswith(HOME_WORD) and word != HOME_WORD and not word.startswith(HOME_PREFIX):
            return f"use {word}: write the path out in full"
        if PROGRAM_PATH_WORD.match(token):
            return f"use {token}: the shell reads a leading `=` as a program's path"
        if _has_glob(text=word) and _holds_secrets(raw=_pattern_folder(word=word), cwd=context.cwd):
            return f"use the pattern {word}: credentials are kept under that folder"
        for path in _expanded(word=word, cwd=context.cwd):
            if is_secret_path(raw=path, cwd=context.cwd):
                return f"touch {word}: it holds credentials"
    return None


def _folder_read_problem(*, tokens: list[str], context: _Context) -> str | None:
    """None unless a command that shows file contents is pointed at a folder above credentials.

    Any folder counts, with or without a recursive flag: some commands, and the wrappers a
    user's own hooks put in front of them, search subfolders without being asked.
    A name with nothing behind it counts too, so the answer is the same whether or not the disk
    tells upper from lower case.
    """
    refusal = "search all of {path}: credentials are kept under it; name a narrower folder"
    names_folder = False
    for token in _positionals(tokens=tokens[1:]):
        for path in _expanded(word=token, cwd=context.cwd):
            place = _lexical(raw=path, cwd=context.cwd)
            is_folder = place.is_dir()
            names_folder = names_folder or is_folder
            may_be_folder = is_folder or not os.path.exists(place)
            if may_be_folder and _holds_secrets(raw=path, cwd=context.cwd):
                return refusal.format(path=path)
    is_default_search = not names_folder and tokens[0] in RECURSIVE_READERS
    if is_default_search and _holds_secrets(raw=".", cwd=context.cwd):
        return refusal.format(path=".")
    return None


# --- command rules -----------------------------------------------------------------------


def _check_git_push(*, arguments: list[str], context: _Context) -> str | None:
    policy = context.policy
    if not policy.branch or policy.branch in PROTECTED_BRANCHES:
        return "push: this run has no branch of its own"
    flags = [token for token in arguments if token.startswith("-")]
    unknown = [flag for flag in flags if flag not in GIT_PUSH_FLAGS]
    if unknown:
        return f"push with {unknown[0]}"
    positionals = _positionals(tokens=arguments)
    if positionals[:1] not in ([], [GIT_REMOTE]):
        return f"push to {positionals[0]}"
    refs = positionals[1:]
    if len(refs) > 1 or any(ref not in (policy.branch, GIT_HEAD) for ref in refs):
        return "push anything but its own branch"
    if context.branch_of(context.cwd) != policy.branch:
        return f"push while {policy.branch} is not the branch checked out"
    return None


def _git_paths_problem(
    *, paths: Sequence[str], context: _Context, is_root_allowed: bool = False
) -> str | None:
    """None when git may rewrite these paths: each is one the run could edit itself."""
    for raw in paths:
        is_root = any(
            _resolved(raw=raw, cwd=context.cwd) == root.expanduser().resolve()
            for root in context.policy.roots
        )
        if is_root and is_root_allowed:
            continue
        problem = _write_problem(raw=raw, context=context)
        if problem:
            return problem
    context.fresh.extend(_lexical(raw=raw, cwd=context.cwd) for raw in paths)
    return None


def _check_git_checkout(*, arguments: list[str], context: _Context) -> str | None:
    """Only `git checkout -- <paths>`: discarding its own edits, never switching branch."""
    if FLAGS_END not in arguments:
        return "switch branches (only `git checkout -- <paths>`)"
    cut = arguments.index(FLAGS_END)
    if any(token not in GIT_CHECKOUT_FLAGS for token in arguments[:cut]):
        return "switch branches (only `git checkout -- <paths>`)"
    return _git_paths_problem(paths=arguments[cut + 1 :], context=context, is_root_allowed=True)


def _check_git_restore(*, arguments: list[str], context: _Context) -> str | None:
    parsed = _parse_flags(
        tokens=arguments, flags=GIT_RESTORE_FLAGS, value_flags=GIT_RESTORE_VALUE_FLAGS
    )
    if parsed is None:
        return "run git restore with those flags"
    found, paths = parsed
    has_source = bool(GIT_RESTORE_VALUE_FLAGS.intersection(found))
    return _git_paths_problem(paths=paths, context=context, is_root_allowed=not has_source)


def _check_git_plain_write(*, sub: str, arguments: list[str], context: _Context) -> str | None:
    """add, commit, reset, mv and rm: known flags only, and paths the run could edit itself."""
    flags, value_flags, checks_paths = GIT_WRITE_FORMS[sub]
    parsed = _parse_flags(tokens=arguments, flags=flags, value_flags=value_flags)
    if parsed is None:
        return f"run git {sub} with those flags"
    if checks_paths:
        return _git_paths_problem(paths=parsed[1], context=context)
    if sub == "reset":
        return _git_reset_problem(operands=parsed[1], context=context)
    return None


def _git_reset_problem(*, operands: list[str], context: _Context) -> str | None:
    """A reset takes one thing: a step back on its own branch, or one path it may edit."""
    if len(operands) > 1:
        return "reset more than one path or commit at a time"
    for operand in operands:
        if GIT_OWN_HISTORY_REF.match(operand):
            continue
        if not _lexical(raw=operand, cwd=context.cwd).exists():
            return f"reset to {operand} (only HEAD~N, or a file that exists here)"
        return _write_problem(raw=operand, context=context)
    return None


# Per subcommand: flags that stand alone, flags that take a value, whether paths are checked.
GIT_WRITE_FORMS: dict[str, tuple[frozenset[str], frozenset[str], bool]] = {
    "add": (GIT_ADD_FLAGS, frozenset(), False),
    "commit": (GIT_COMMIT_FLAGS, GIT_COMMIT_VALUE_FLAGS, False),
    "reset": (GIT_RESET_FLAGS, frozenset(), False),
    "mv": (GIT_MV_FLAGS, frozenset(), True),
    "rm": (GIT_RM_FLAGS, frozenset(), True),
}


def _check_git_merge(*, arguments: list[str]) -> str | None:
    for token in arguments:
        if token not in GIT_MERGE_FLAGS and not token.startswith(f"{GIT_REMOTE}/"):
            return f"merge {token} (only {GIT_REMOTE}/<branch>)"
    return None


def _check_git_write(*, sub: str, arguments: list[str], context: _Context) -> str | None:
    if not context.is_work:
        return f"run git {sub} (this run only reads)"
    if not context.is_in_worktree:
        return f"run git {sub} outside this task's own worktree"
    if sub == "push":
        return _check_git_push(arguments=arguments, context=context)
    if sub == "checkout":
        return _check_git_checkout(arguments=arguments, context=context)
    if sub == "restore":
        return _check_git_restore(arguments=arguments, context=context)
    if sub == "merge":
        return _check_git_merge(arguments=arguments)
    if sub in GIT_WRITE_FORMS:
        return _check_git_plain_write(sub=sub, arguments=arguments, context=context)
    return f"run git {sub}"


def _is_exact_form(*, sub: str, arguments: list[str]) -> bool:
    """Whether the arguments are one of the few read-only forms the subcommand has."""
    for form in GIT_EXACT_FORMS[sub]:
        if len(form) == len(arguments) and all(
            (GIT_NAME.match(given) is not None and not given.startswith("-"))
            if expected == GIT_NAME_SLOT
            else given == expected
            for expected, given in zip(form, arguments, strict=True)
        ):
            return True
    return False


def _is_git_listing(*, arguments: list[str]) -> bool:
    """Whether `git branch` or `git tag` with these arguments only lists."""
    flags = [token for token in arguments if token.startswith("-")]
    if any(flag not in GIT_BRANCH_LIST_FLAGS | GIT_BRANCH_QUERY_FLAGS for flag in flags):
        return False
    has_query = bool(GIT_BRANCH_QUERY_FLAGS.intersection(flags))
    return has_query or not _positionals(tokens=arguments)


def _is_plain_fetch(*, arguments: list[str]) -> bool:
    """`git fetch [origin [names]]`: nothing that writes or deletes a local branch."""
    if any(token.startswith("-") and token not in GIT_FETCH_FLAGS for token in arguments):
        return False
    positionals = _positionals(tokens=arguments)
    if positionals[:1] not in ([], [GIT_REMOTE]):
        return False
    return all(GIT_NAME.match(name) for name in positionals[1:])


def _check_git(*, tokens: list[str], context: _Context) -> str | None:
    """None when allowed, else what was refused."""
    if len(tokens) < 2 or tokens[1].startswith("-"):
        return "run git with global options"
    sub, arguments = tokens[1], tokens[2:]
    letters = GIT_GREP_PAGER_LETTER if sub == "grep" else ""
    refused = _refused_flag(tokens=arguments, long_flags=GIT_REFUSED_LONG_FLAGS, letters=letters)
    if refused:
        return f"run git {sub} with {refused}"
    if sub in GIT_READ_SUBCOMMANDS:
        return None
    shown = f"run git {sub} {' '.join(arguments)}".rstrip()
    if sub == "fetch":
        return None if _is_plain_fetch(arguments=arguments) else shown
    if sub in GIT_EXACT_FORMS:
        return None if _is_exact_form(sub=sub, arguments=arguments) else shown
    if sub in GIT_LISTING_SUBCOMMANDS:
        return None if _is_git_listing(arguments=arguments) else shown
    return _check_git_write(sub=sub, arguments=arguments, context=context)


def _check_gh_api(*, arguments: list[str]) -> str | None:
    refusal = "call the GitHub API with anything but a plain read"
    parsed = _parse_flags(tokens=arguments, flags=GH_API_FLAGS, value_flags=GH_API_VALUE_FLAGS)
    if parsed is None:
        return refusal
    found, operands = parsed
    methods = [found[flag] for flag in GH_API_METHOD_FLAGS if flag in found]
    if any(method.upper() != GH_API_READ_METHOD for method in methods):
        return refusal
    if len(operands) != 1 or GH_GRAPHQL in operands[0]:
        return refusal
    return None


def _check_gh_pr_write(*, verb: str, rest: list[str], context: _Context) -> str | None:
    """`gh pr create` as a draft and `gh pr edit` of title and body, for its own branch."""
    if not context.is_in_worktree:
        return f"run gh pr {verb} outside this task's own worktree"
    if verb == "edit":
        parsed = _parse_flags(tokens=rest, flags=frozenset(), value_flags=GH_PR_EDIT_FLAGS)
        if parsed is None or parsed[1]:
            return "edit anything but the title and body of its own branch's pull request"
        return None
    parsed = _parse_flags(
        tokens=rest, flags=GH_PR_CREATE_FLAGS, value_flags=GH_PR_CREATE_VALUE_FLAGS
    )
    if parsed is None or parsed[1]:
        return "run gh pr create with anything but a title, a body, a base and --draft"
    found = parsed[0]
    if not GH_PR_CREATE_DRAFT_FLAGS.intersection(found):
        return "open a pull request that is not a draft (add --draft)"
    heads = [found[flag] for flag in GH_PR_HEAD_FLAGS if flag in found]
    if any(head != context.policy.branch for head in heads):
        return "open a pull request from a branch other than its own"
    return None


def _check_gh(*, tokens: list[str], context: _Context) -> str | None:
    arguments = tokens[1:]
    if not arguments:
        return "run gh with no command"
    if arguments[0] == GH_SEARCH:
        return None
    if arguments[0] == GH_API:
        return _check_gh_api(arguments=arguments[1:])
    if tuple(arguments) == GH_AUTH_STATUS:
        return None
    form = (arguments[0], arguments[1]) if len(arguments) > 1 else (arguments[0], "")
    if form in GH_READ_FORMS:
        return None
    if form[0] == "pr" and form[1] in ("create", "edit") and context.is_work:
        return _check_gh_pr_write(verb=form[1], rest=arguments[2:], context=context)
    return f"run gh {' '.join(form).strip()}"


def _check_spine(*, tokens: list[str], context: _Context) -> str | None:
    arguments = tokens[1:]
    if tuple(arguments[:2]) in SPINE_READ_FORMS or tuple(arguments[:1]) in SPINE_READ_FORMS:
        return None
    if len(arguments) >= 2 and arguments[0] == "task" and arguments[1] in SPINE_OWN_TASK_VERBS:
        flags, value_flags = SPINE_OWN_TASK_VERBS[arguments[1]]
        parsed = _parse_flags(tokens=arguments[2:], flags=flags, value_flags=value_flags)
        if parsed is None or parsed[1]:
            return f"run spine task {arguments[1]} with those arguments"
        if parsed[0].get(SPINE_ID_FLAG) != context.policy.task_id:
            return f"write to a task other than {context.policy.task_id}"
        return None
    return f"run spine {' '.join(arguments[:2])}".rstrip()


def _check_sed(*, tokens: list[str], context: _Context) -> str | None:
    arguments = tokens[1:]
    is_print = (
        len(arguments) >= 2
        and arguments[0] == "-n"
        and SED_PRINT_SCRIPT.match(arguments[1]) is not None
        and not any(token.startswith("-") for token in arguments[2:])
    )
    return None if is_print else "run sed except to print lines (`sed -n '10,20p' file`)"


def _file_write_flag_problem(*, name: str, flags: Sequence[str]) -> str | None:
    for flag in flags:
        if name == "chmod":
            is_known = flag in CHMOD_FLAGS
        else:
            is_target_first = name in TARGET_FIRST_COMMANDS and TARGET_FIRST_LETTER in flag
            is_known = FILE_WRITE_FLAG.match(flag) is not None and not is_target_first
        if not is_known:
            return f"run {name} with {flag}"
    return None


def _check_file_write(*, tokens: list[str], context: _Context) -> str | None:
    name = tokens[0]
    if not context.is_work:
        return f"run {name} (this run only reads)"
    head = _before_flags_end(tokens=tokens[1:])
    flags = [token for token in head if token.startswith("-")]
    targets = _positionals(tokens=head) + list(tokens[1 + len(head) + 1 :])
    problem = _file_write_flag_problem(name=name, flags=flags)
    if problem:
        return problem
    if name == "chmod":
        if not targets or not CHMOD_MODE.match(targets[0]):
            return "run chmod without a plain mode first (`chmod u+x file`)"
        targets = targets[1:]
    sources: list[str] = []
    if name in TARGET_FIRST_COMMANDS and len(targets) >= 2:
        sources = targets[:-1]
        if name == "cp":
            # Sources may sit anywhere readable; only the destination is written.
            targets = targets[-1:]
    if not targets:
        return f"run {name} with no target"
    for target in targets:
        problem = _write_problem(raw=target, context=context)
        if problem:
            return problem
    if any(_may_be_link(raw=source, cwd=context.cwd) for source in sources):
        context.fresh.append(_lexical(raw=targets[-1], cwd=context.cwd))
    if name == "mkdir":
        context.made.extend(_lexical(raw=target, cwd=context.cwd) for target in targets)
    return None


def _matches_prefix(*, tokens: list[str], prefixes: Sequence[tuple[str, ...]]) -> bool:
    return any(prefix and tuple(tokens[: len(prefix)]) == prefix for prefix in prefixes)


def _check_work_command(*, tokens: list[str], context: _Context) -> str | None:
    """A test, lint or build command from the list, without flags that run something else."""
    shown = " ".join(tokens[:3])
    prefixes = (*DEFAULT_WORK_PREFIXES, *context.policy.bash_allow)
    if not context.is_work or not _matches_prefix(tokens=tokens, prefixes=prefixes):
        return f"run `{shown}`: it is not on the list for this run"
    if not context.is_in_roots:
        return f"run `{shown}` outside this task's own folders"
    name = tokens[0]
    refused_flags = (
        *REFUSED_AFTER_PREFIX.get(name, ()),
        *REFUSED_AFTER_PREFIX.get(" ".join(tokens[:2]), ()),
    )
    for token in tokens[1:]:
        if _is_refused_after_prefix(
            name=name, token=token, refused_flags=refused_flags
        ) or _reaches_outside(token=token, context=context):
            return f"run `{shown}` with {token}"
    return None


def _is_refused_after_prefix(*, name: str, token: str, refused_flags: Sequence[str]) -> bool:
    """Whether the token makes an allowed test command run or fetch something else."""
    flag = token.partition("=")[0]
    for refused in refused_flags:
        is_short = len(refused) == SHORT_FLAG_LENGTH
        if flag == refused or (is_short and token.startswith(refused)):
            return True
        if _is_long_flag(token=token, flag=refused):
            return True
    return name in ASSIGNMENT_REFUSED_COMMANDS and "=" in token


def _reaches_outside(*, token: str, context: _Context) -> bool:
    """Whether the token names a web address or a path outside the task's folders."""
    for word in _path_words(token=token) or [token]:
        if URL_MARK in word:
            return True
        is_far = word.startswith(FAR_PATH_STARTS) or PARENT_DIR in Path(word).parts
        if not is_far:
            continue
        landing = _resolved(raw=word, cwd=context.cwd)
        is_inside = any(
            landing == root.expanduser().resolve() or root.expanduser().resolve() in landing.parents
            for root in context.policy.roots
        )
        if not is_inside:
            return True
    return False


def _check_redirects(*, command: SimpleCommand, context: _Context) -> str | None:
    for target in command.redirects:
        if target in HARMLESS_REDIRECT_TARGETS:
            continue
        problem = _token_problem(token=target, context=context)
        if problem is None and not context.is_work:
            problem = f"write to {target} (this run only reads)"
        problem = problem or _write_problem(raw=target, context=context)
        if problem:
            return problem
    return None


def _check_cd(*, tokens: list[str], context: _Context) -> str | None:
    """`cd <one existing folder>`; later paths on the line are read from where it lands."""
    arguments = tokens[1:]
    if len(arguments) > 1 or any(token.startswith("-") for token in arguments):
        return "run cd with anything but one folder"
    target = arguments[0] if arguments else HOME_WORD
    if _has_glob(text=target):
        return f"cd to {target}: name the folder, a pattern is not checked"
    landing = _resolved(raw=target, cwd=context.cwd)
    if not landing.is_dir() and _lexical(raw=target, cwd=context.cwd) not in context.made:
        return f"cd to {target}: it is not a folder that exists yet"
    context.cwd = landing
    return None


def _check_plain_read(*, tokens: list[str], context: _Context) -> str | None:
    name = tokens[0]
    refused = _refused_flag(
        tokens=tokens[1:],
        long_flags=REFUSED_LONG_FLAGS.get(name, ()),
        letters=REFUSED_FLAG_LETTERS.get(name, ""),
        word_prefixes=REFUSED_WORD_PREFIXES.get(name, ()),
    )
    if refused:
        return f"run {name} with {refused}"
    if name == "uniq":
        named = [word for word in _positionals(tokens=tokens[1:]) if not word.isdigit()]
        if len(named) > 1:
            return "run uniq with an output file"
    if name not in NAME_ONLY_COMMANDS:
        return _folder_read_problem(tokens=tokens, context=context)
    return None


CommandCheck = Callable[..., "str | None"]
COMMAND_CHECKS: dict[str, CommandCheck] = {
    "cd": _check_cd,
    "git": _check_git,
    "gh": _check_gh,
    "spine": _check_spine,
    "sed": _check_sed,
    **{name: _check_file_write for name in FILE_WRITE_COMMANDS},
    **{name: _check_plain_read for name in SIMPLE_READ_COMMANDS - {"sed"}},
}


def _check_simple(*, command: SimpleCommand, context: _Context) -> str | None:
    """None when this one command is allowed, else what was refused."""
    problem = _check_redirects(command=command, context=context)
    if problem:
        return problem
    try:
        tokens = _strip_wrappers(tokens=shlex.split(command.text, posix=True))
    except ValueError:
        return "run a command with quoting it cannot read"
    if not tokens:
        return None
    name = tokens[0]
    if "=" in name and not name.startswith(("-", "/", ".")):
        return "set a variable in front of a command"
    for token in tokens[1:]:
        problem = _token_problem(token=token, context=context)
        if problem:
            return problem
    check = COMMAND_CHECKS.get(name, _check_work_command)
    return check(tokens=tokens, context=context)


def check_bash(
    *, command: str, policy: RunPolicy, cwd: Path, branch_of: CurrentBranch = current_branch
) -> Verdict:
    """Check every command on the line; the first refusal refuses the whole line."""
    try:
        commands = split_command_line(command=command)
    except ShellRefusal as refusal:
        return _refuse(policy=policy, what=f"use {refusal} in a shell command")
    try:
        context = _Context(policy=policy, cwd=cwd.expanduser().resolve(), branch_of=branch_of)
    except (OSError, RuntimeError):
        return _refuse(policy=policy, what="run a command from a folder it cannot read")
    for simple in commands:
        try:
            problem = _check_simple(command=simple, context=context)
        except (OSError, RuntimeError, ValueError, re.error):
            problem = "run a command it could not read"
        if problem:
            return _refuse(policy=policy, what=problem)
    return ALLOW


# --- tools -------------------------------------------------------------------------------


def _text(*, tool_input: dict[str, object], key: str) -> str:
    value = tool_input.get(key)
    return value if isinstance(value, str) else ""


def _read_tool_problem(*, tool_name: str, tool_input: dict[str, object], cwd: Path) -> str:
    """Empty unless a Read, Grep or Glob call would read credentials."""
    target = _text(tool_input=tool_input, key="file_path") or _text(
        tool_input=tool_input, key="path"
    )
    pattern = _text(tool_input=tool_input, key="pattern") if tool_name == GLOB_TOOL else ""
    # A pattern may carry its own folder: `/somewhere/*` searches there, not in `path`.
    folder = _pattern_folder(word=pattern) if _has_glob(text=pattern) else ""
    for raw in (target, folder):
        if raw and is_secret_path(raw=raw, cwd=cwd):
            return f"read {raw}: it holds credentials"
    if tool_name == GREP_TOOL and _holds_secrets(raw=target or ".", cwd=cwd):
        return (
            f"search all of {target or cwd}: credentials are kept under it; name a narrower folder"
        )
    return ""


def _decide_full_trust(
    *,
    tool_name: str,
    tool_input: dict[str, object],
    policy: RunPolicy,
    cwd: Path,
    branch_of: CurrentBranch,
    find_repo: RepoOf,
) -> Verdict:
    """Under full trust every call is allowed except a hard stop."""
    try:
        problem = hard_stop_problem(
            tool_name=tool_name,
            tool_input=tool_input,
            cwd=cwd.expanduser(),
            hard_stops=policy.hard_stops,
            repos=policy.repos,
            protected=policy.protected,
            branch_of=branch_of,
            find_repo=find_repo,
        )
    except (OSError, RuntimeError, ValueError, re.error):
        problem = "run a call the guard could not read"
    if problem:
        return _hard_stop(what=problem)
    if tool_name in AGENT_TOOLS and tool_input.get(AGENT_ISOLATION_KEY) == REMOTE_ISOLATION:
        return _hard_stop(what="start an agent on another machine, where the guard cannot see it")
    return ALLOW


def decide(
    *,
    tool_name: str,
    tool_input: dict[str, object],
    policy: RunPolicy,
    cwd: Path | None = None,
    branch_of: CurrentBranch = current_branch,
    find_repo: RepoOf = repo_of,
) -> Verdict:
    """Whether this background run may make this tool call."""
    here = cwd or policy.cwd
    if policy.is_full_trust:
        return _decide_full_trust(
            tool_name=tool_name,
            tool_input=tool_input,
            policy=policy,
            cwd=here,
            branch_of=branch_of,
            find_repo=find_repo,
        )
    if tool_name == BASH_TOOL:
        command = _text(tool_input=tool_input, key="command")
        if not command.strip():
            return _refuse(policy=policy, what="run an empty command")
        return check_bash(command=command, policy=policy, cwd=here, branch_of=branch_of)
    if tool_name in EDIT_TOOLS:
        target = _text(tool_input=tool_input, key="file_path") or _text(
            tool_input=tool_input, key="notebook_path"
        )
        if policy.phase != PHASE_WORK:
            return _refuse(policy=policy, what="change files while it prepares a card")
        if not is_writable_path(raw=target, cwd=here, policy=policy):
            return _refuse(
                policy=policy,
                what=f"change {target or 'that file'}: it is outside this task's own folders",
            )
        return ALLOW
    if tool_name == READ_TOOL or tool_name in SEARCH_TOOLS:
        problem = _read_tool_problem(tool_name=tool_name, tool_input=tool_input, cwd=here)
        return _refuse(policy=policy, what=problem) if problem else ALLOW
    if tool_name in HARMLESS_TOOLS:
        return ALLOW
    if tool_name in AGENT_TOOLS:
        # A remote or worktree agent works where this guard cannot see it.
        if tool_input.get(AGENT_ISOLATION_KEY):
            return _refuse(policy=policy, what="start an agent outside this run's folder")
        return ALLOW
    if tool_name in WEB_TOOLS:
        if policy.allow_web_search:
            return ALLOW
        return _refuse(policy=policy, what=f"use {tool_name}")
    if tool_name.startswith(MCP_PREFIX):
        if any(fnmatch.fnmatchcase(tool_name, pattern) for pattern in policy.mcp_read):
            return ALLOW
        return _refuse(policy=policy, what=f"call {tool_name}: it is not on this run's read list")
    return _refuse(policy=policy, what=f"use the {tool_name or 'unnamed'} tool")


def decide_from_hook(*, payload_text: str, environ: dict[str, str] | None = None) -> Verdict:
    """The verdict for one PreToolUse payload. Any problem reading it is a refusal."""
    env = os.environ if environ is None else environ
    policy_path = env.get(POLICY_ENV_VAR, "")
    if not policy_path:
        return Verdict(allowed=False, reason="The background guard has no policy; refusing.")
    try:
        policy = parse_policy(text=Path(policy_path).read_text(encoding="utf-8"))
        payload = json.loads(payload_text)
    except (OSError, PolicyError, json.JSONDecodeError) as problem:
        return Verdict(allowed=False, reason=f"The background guard could not start: {problem}")
    if not isinstance(payload, dict):
        return Verdict(allowed=False, reason="The background guard got no tool call; refusing.")
    tool_input = payload.get("tool_input")
    hook_cwd = payload.get("cwd")
    verdict = decide(
        tool_name=str(payload.get("tool_name") or ""),
        tool_input=tool_input if isinstance(tool_input, dict) else {},
        policy=policy,
        cwd=Path(hook_cwd) if isinstance(hook_cwd, str) and hook_cwd else None,
    )
    log_path = env.get(GUARD_LOG_ENV_VAR, "")
    if log_path:
        try:
            with Path(log_path).open("a", encoding="utf-8") as log:
                log.write(_log_line(tool_name=str(payload.get("tool_name")), verdict=verdict))
        except OSError:
            pass
    return verdict


def _log_line(*, tool_name: str, verdict: Verdict) -> str:
    """One guard log line. A hard stop also says what was stopped, on the same line."""
    if verdict.is_hard_stop:
        what = " ".join(verdict.stopped.split())
        return f"{HARD_STOP_LOG_MARK}\t{tool_name}\t{what}\n"
    mark = "allow" if verdict.allowed else "refuse"
    return f"{mark}\t{tool_name}\n"


def hard_stops_logged(*, log_path: Path) -> list[str]:
    """What the hard stops a run hit said, in order, each once."""
    try:
        lines = log_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    found = [
        line.split("\t", 2)[2]
        for line in lines
        if line.startswith(f"{HARD_STOP_LOG_MARK}\t") and line.count("\t") >= 2
    ]
    return list(dict.fromkeys(found))
