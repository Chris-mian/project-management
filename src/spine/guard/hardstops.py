"""The few things a fully trusted background run may still never do.

Under `"trust": "full"` a run gets every tool and an unsandboxed shell, and the worker guard
checks only these hard stops:

- merging a pull request, or pushing to the base branch, in a repository that is not marked
  as the owner's own;
- deploying or publishing;
- posting to other people (chat, email, comments and reviews on someone else's pull request);
- changing a feature gate, experiment or dynamic config (tools named in the settings);
- writing to production data, and any production database query without a short statement
  timeout;
- changing the guard's own wiring: the run's policy and log, the runner's settings, Claude's
  settings.

Generic rules that name no real product of any one company live here. Everything that names a
real tool comes from the private settings file as `hard_stops`.

Commands are read word by word, one simple command at a time, so a deploy verb inside a commit
message or a search pattern is not a deploy. Like the rest of the guard, this stops an honest
worker's mistake; a run set on getting around it (writing a script, then running it) could.
"""

from __future__ import annotations

import fnmatch
import re
import shlex
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

TRUST_LOCKED = "locked"
TRUST_FULL = "full"

# Branches no run may push to in a repository that is not the owner's, besides its base.
PROTECTED_BRANCHES = frozenset({"main", "master", "develop", "production", "staging", "release"})
HEADS_PREFIX = "refs/heads/"
HEAD_NAMES = frozenset({"HEAD", "@"})
FORCE_MARK = "+"
REFSPEC_SEPARATOR = ":"
GLOB_CHARS = "*?["
# A word the shell works out when it runs: a variable or a command's output.
SHELL_WORKED_OUT = ("$", "`", "(")

# Shell words that only come before the command they run.
SHELL_KEYWORDS = frozenset(
    {"then", "do", "else", "if", "elif", "while", "until", "!", "{", "}", "time", "exec"}
)
# Programs that run the command after them. Per program: its flags that take a value, and how
# many plain words (such as `timeout`'s duration) come before the command.
WRAPPER_PROGRAMS: dict[str, tuple[frozenset[str], int]] = {
    "sudo": (frozenset({"-u", "-g", "-C", "-h", "-p", "-U", "-r", "-t"}), 0),
    "env": (frozenset({"-u", "-C", "-S", "--unset", "--chdir"}), 0),
    "command": (frozenset(), 0),
    "builtin": (frozenset(), 0),
    "nohup": (frozenset(), 0),
    "nice": (frozenset({"-n", "--adjustment"}), 0),
    "ionice": (frozenset({"-c", "-n", "-p", "--class", "--classdata"}), 0),
    "timeout": (frozenset({"-s", "-k", "--signal", "--kill-after"}), 1),
    "caffeinate": (frozenset({"-t", "-w"}), 0),
    "stdbuf": (frozenset({"-i", "-o", "-e"}), 0),
    "npx": (frozenset({"-p", "--package"}), 0),
    "bunx": (frozenset(), 0),
    "uvx": (frozenset({"--from", "--with", "-p", "--python"}), 0),
    "xargs": (frozenset({"-n", "-I", "-L", "-P", "-d", "-a", "-E", "-s"}), 0),
    "rtk": (frozenset(), 0),
    "proxy": (frozenset(), 0),
}
# Package runners that run a named tool: `pnpm exec cdk deploy`, `uv run cdk deploy`.
TOOL_RUNNERS: dict[str, frozenset[str]] = {
    "pnpm": frozenset({"exec", "dlx"}),
    "yarn": frozenset({"exec", "dlx"}),
    "uv": frozenset({"run"}),
    "bun": frozenset({"x"}),
    "npm": frozenset({"exec"}),
}
FEEDS_ARGUMENTS = "xargs"
SHELL_PROGRAMS = frozenset({"bash", "sh", "zsh", "dash", "ksh"})
EVAL = "eval"
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
REDIRECT_START = "<>"
SHELL_PUNCTUATION = "();<>|&"
SUBSHELL_OPEN = "("
BACKTICK = "`"
# How deep a command quoted inside a shell's `-c` is looked into.
MAX_NESTING = 3

GIT_GLOBAL_VALUE_FLAGS = frozenset({"-c", "--namespace", "--exec-path", "--config-env"})
GIT_ELSEWHERE_FLAGS = ("--git-dir", "--work-tree")
GIT_CHDIR_FLAG = "-C"
GIT_PUSH_VALUE_FLAGS = frozenset({"-o", "--push-option", "--repo", "--receive-pack", "--exec"})
GIT_PUSH_EVERYTHING_FLAGS = frozenset({"--all", "--mirror", "--branches"})
GIT_TAGS_ONLY_FLAG = "--tags"
# Subcommands after which the branch checked out may no longer be the one the hook saw.
GIT_BRANCH_MOVERS = frozenset({"checkout", "switch", "rebase", "reset"})
GIT_BRANCH_RENAME_FLAGS = frozenset({"-m", "-M", "--move"})
# Subcommands that change a named file; any other git command only reads it.
GIT_FILE_WRITERS = frozenset({"checkout", "restore", "mv", "rm", "apply", "reset"})

GH_REPO_FLAGS = ("-R", "--repo")
GH_REPO_ENV = "GH_REPO="
PULL_REQUEST_URL = re.compile(r"://[^/\s]+/[^/\s]+/[^/\s]+/pull/\d+")
# On a pull request outside the owner's repositories: merging is a hard stop, and so is
# commenting or reviewing, because that posts to other people.
GH_PR_STOPS: dict[str, str] = {
    "merge": "merge a pull request in a repository that is not the owner's own",
    "comment": "comment on a pull request in a repository that is not the owner's own",
    "review": "review a pull request in a repository that is not the owner's own",
}
GH_DEPLOY_FORMS = frozenset({("workflow", "run"), ("release", "create")})
GH_API = "api"
GH_API_MERGE = re.compile(
    r"/pulls/[^/\s]+/merge\b|/merges\b|mergePullRequest|enablePullRequestAutoMerge"
    + r"|mergeBranch|/auto-merge\b"
)
GH_API_PR_POSTS = re.compile(
    r"/pulls/\d+/(comments|reviews)\b|/pulls/comments/\d+/replies\b|/comments/\d+/replies\b"
    + r"|addPullRequestReview|submitPullRequestReview|addPullRequestReviewComment"
)
GH_API_WRITE_FLAGS = frozenset({"-f", "-F", "--field", "--raw-field", "--input"})
GH_API_METHOD_FLAGS = frozenset({"-X", "--method"})
GH_API_READ_METHOD = "GET"

# Deploy and publish commands: the tool, and the words that make it a deploy. The first set
# checks the tool's first plain word (`helm upgrade`), the second any plain word
# (`gcloud run deploy`).
DEPLOY_FIRST_WORD: dict[str, frozenset[str]] = {
    "kubectl": frozenset(
        {
            "apply",
            "create",
            "delete",
            "replace",
            "patch",
            "edit",
            "scale",
            "set",
            "annotate",
            "label",
            "drain",
            "cordon",
            "taint",
            "expose",
            "run",
        }
    ),
    "helm": frozenset({"install", "upgrade", "uninstall", "rollback", "delete"}),
    "terraform": frozenset({"apply", "destroy", "import"}),
    "tofu": frozenset({"apply", "destroy", "import"}),
    "cdk": frozenset({"deploy", "destroy"}),
    "pulumi": frozenset({"up", "destroy", "update"}),
    "docker": frozenset({"push"}),
    "podman": frozenset({"push"}),
    "npm": frozenset({"publish"}),
    "pnpm": frozenset({"publish"}),
    "yarn": frozenset({"publish"}),
    "bun": frozenset({"publish"}),
    "cargo": frozenset({"publish"}),
    "uv": frozenset({"publish"}),
    "poetry": frozenset({"publish"}),
    "gem": frozenset({"push"}),
    "twine": frozenset({"upload"}),
    "serverless": frozenset({"deploy"}),
    "sls": frozenset({"deploy"}),
    "sam": frozenset({"deploy"}),
    "fly": frozenset({"deploy"}),
    "flyctl": frozenset({"deploy"}),
    "netlify": frozenset({"deploy"}),
    "vercel": frozenset({"deploy"}),
    "wrangler": frozenset({"deploy", "publish"}),
    "firebase": frozenset({"deploy"}),
    "amplify": frozenset({"publish"}),
}
DEPLOY_ANY_WORD: dict[str, frozenset[str]] = {
    "gcloud": frozenset({"deploy"}),
    "argocd": frozenset({"sync", "rollback"}),
    "kargo": frozenset({"promote"}),
    "copilot": frozenset({"deploy"}),
    "aws": frozenset(
        {
            "update-service",
            "create-deployment",
            "start-pipeline-execution",
            "update-function-code",
            "execute-change-set",
        }
    ),
}
KUBECTL_ROLLOUT = "rollout"
KUBECTL_ROLLOUT_CHANGES = frozenset({"restart", "undo", "pause", "resume"})
AWS_DEPLOY_SECOND_WORD = "deploy"
VERCEL_PRODUCTION_FLAG = "--prod"
DRY_RUN_FLAG = "--dry-run"
# Flags whose value is a separate word, so it is not taken for the tool's first plain word.
DEPLOY_VALUE_FLAGS = frozenset(
    {
        "-n",
        "--namespace",
        "--context",
        "--kubeconfig",
        "--cluster",
        "--profile",
        "--region",
        "--project",
        "-C",
        "--chdir",
        "--stack",
        "-s",
        "--app",
        "-a",
        "--config",
    }
)
# Task runners whose target named like this is a deploy: `make deploy`, `just release-prod`.
TARGET_RUNNERS: dict[str, int] = {"make": 0, "just": 0, "task": 0, "npm": 1, "pnpm": 1, "yarn": 1}
SCRIPT_RUN_WORD = "run"
DEPLOY_TARGET = re.compile(r"^(deploy|release|publish|promote|rollout)([-_:.].*)?$")

MAIL_PROGRAMS = frozenset({"sendmail", "mail", "mailx", "mutt", "msmtp", "swaks"})
WEB_CLIENTS = frozenset({"curl", "wget", "http", "https", "xh"})
CHAT_POST = re.compile(
    r"hooks\.slack\.com|slack\.com/api/chat\.|discord(?:app)?\.com/api/webhooks"
    + r"|api\.telegram\.org/bot|outlook\.office\.com/webhook|webhook\.office\.com"
)

# SQL that changes data, the schema, or other sessions. Column names such as `updated_at` do
# not match.
WRITE_SQL = re.compile(
    r"(?i)\b(insert\s+into|update\s+[\w.\"]+(\s+(as\s+)?\w+)?\s+set|delete\s+from|truncate"
    + r"|upsert|merge\s+into|drop\s+\w+|alter\s+\w+|create\s+\w+|grant|revoke"
    + r"|copy\s+\S+\s+from|vacuum|reindex|cluster|refresh\s+materialized|comment\s+on"
    + r"|lock\s+table|for\s+(no\s+key\s+)?update|for\s+share|call\s+\w+"
    + r"|pg_(terminate|cancel)_backend|pg_reload_conf|set_config|nextval|setval)\b"
)
STATEMENT_TIMEOUT = re.compile(
    r"(?i)statement_timeout(?P<seconds>_in_seconds)?\s*(?:=|\bto\b|\s)\s*['\"]?\s*"
    + r"(?P<amount>\d+)\s*(?P<unit>ms|min|s|h)?(?![a-z])"
)
UNIT_MS: dict[str, int] = {"ms": 1, "s": 1000, "min": 60_000, "h": 3_600_000}
MAX_STATEMENT_TIMEOUT_MS = 5 * 60_000

# Files that wire the guard in or decide what it allows, beyond those the runner names.
CLAUDE_SETTINGS_MARK = ".claude/settings"
GUARD_WIRING_FILES: tuple[str, ...] = ("~/.claude/settings.json", "~/.claude/settings.local.json")
# Commands that only show a file, so naming a wiring file with them is fine.
READ_PROGRAMS = frozenset(
    {
        "cat",
        "less",
        "more",
        "head",
        "tail",
        "jq",
        "grep",
        "egrep",
        "fgrep",
        "rg",
        "ls",
        "stat",
        "wc",
        "diff",
        "file",
        "bat",
        "echo",
        "printf",
        "test",
        "[",
    }
)
REDIRECT_MARK = ">"

BASH_TOOL = "Bash"
EDIT_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
EDIT_PATH_KEYS = ("file_path", "notebook_path")


@dataclass(frozen=True, slots=True)
class HardStops:
    """The hard stops that name real tools, from the private settings.

    `tools`: glob patterns of tool names (an MCP tool that posts, deploys or flips a gate).
    `bash`: regular expressions searched for anywhere in a shell command.
    `prod_db_hosts`: text that marks a shell command as reaching a production database.
    `prod_db_tools`: glob patterns of tools that query a production database.
    """

    tools: tuple[str, ...] = ()
    bash: tuple[str, ...] = ()
    prod_db_hosts: tuple[str, ...] = ()
    prod_db_tools: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, list[str]]:
        return {
            "tools": list(self.tools),
            "bash": list(self.bash),
            "prod_db_hosts": list(self.prod_db_hosts),
            "prod_db_tools": list(self.prod_db_tools),
        }


@dataclass(frozen=True, slots=True)
class RepoRule:
    """A repository the runner knows: where it is, its base branch, and whether it is the
    owner's own (where pushing anywhere and merging are allowed)."""

    path: Path
    base: str
    own: bool = False

    def as_dict(self) -> dict[str, object]:
        return {"path": str(self.path), "base": self.base, "own": self.own}


class HardStopsError(ValueError):
    """The hard stops in the settings cannot be used."""


def _strings(*, value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(item.strip() for item in value if isinstance(item, str) and item.strip())


def parse_hard_stops(*, raw: object) -> HardStops:
    """Read `hard_stops` from settings or a policy. A pattern that is not a valid regular
    expression raises, because dropping it would quietly let through what it was to stop."""
    values = raw if isinstance(raw, dict) else {}
    bash = _strings(value=values.get("bash"))
    for pattern in bash:
        try:
            re.compile(pattern)
        except re.error as cause:
            raise HardStopsError(f"hard stop {pattern!r} is not a regular expression") from cause
    return HardStops(
        tools=_strings(value=values.get("tools")),
        bash=bash,
        prod_db_hosts=_strings(value=values.get("prod_db_hosts")),
        prod_db_tools=_strings(value=values.get("prod_db_tools")),
    )


def parse_repo_rules(*, raw: object) -> tuple[RepoRule, ...]:
    """Read the repositories a policy names; anything malformed is left out (it then counts
    as a repository that is not the owner's, the stricter reading)."""
    if not isinstance(raw, list):
        return ()
    rules = []
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            continue
        base = item.get("base")
        rules.append(
            RepoRule(
                path=Path(item["path"]),
                base=base if isinstance(base, str) else "",
                own=item.get("own") is True,
            )
        )
    return tuple(rules)


# --- which repository a folder belongs to --------------------------------------------------

RepoOf = Callable[[Path], "Path | None"]
CurrentBranch = Callable[[Path], str]


def repo_of(cwd: Path) -> Path | None:
    """The main checkout that `cwd` belongs to, worktrees included, or None outside git."""
    try:
        done = subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0 or not done.stdout.strip():
        return None
    common = Path(done.stdout.strip())
    return (common.parent if common.name == ".git" else common).resolve()


@dataclass(slots=True)
class _Line:
    """What the checks of one command line share, and what earlier commands on it changed."""

    repos: Sequence[RepoRule]
    branch_of: CurrentBranch
    find_repo: RepoOf
    # A subshell or `popd` makes it unclear which folder a later command runs in.
    is_tangled: bool = False
    # A command earlier on the line may have switched the branch checked out.
    is_branch_moved: bool = False
    marks: list[str] = field(default_factory=list)

    def rule_for(self, *, cwd: Path) -> RepoRule | None:
        """The repository `cwd` is in, or None when it is unknown or unclear."""
        if self.is_tangled:
            return None
        root = self.find_repo(cwd)
        if root is None:
            return None
        for rule in self.repos:
            try:
                if rule.path.expanduser().resolve() == root:
                    return rule
            except (OSError, RuntimeError):
                continue
        return None

    def is_own(self, *, cwd: Path) -> bool:
        rule = self.rule_for(cwd=cwd)
        return rule is not None and rule.own


# --- reading a command line ----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Segment:
    """One simple command: all its words, and those from the command itself on."""

    words: list[str]
    command: list[str]
    is_fed_arguments: bool


def _segments(*, command: str) -> tuple[list[list[str]], bool] | None:
    """The simple commands on a line as words, and whether it opens a subshell; None when the
    quoting cannot be read."""
    # A newline ends a command, as `;` does; the lexer would read it as a space.
    separated = command.replace(BACKTICK, " ; ").replace("\n", " ; ")
    lexer = shlex.shlex(separated, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        return None
    segments: list[list[str]] = []
    current: list[str] = []
    is_skipping = False
    has_subshell = False
    for token in tokens:
        if is_skipping:
            is_skipping = False
            continue
        if token and all(char in SHELL_PUNCTUATION for char in token):
            if token[0] in REDIRECT_START:
                # `2>&1` and `> file`: the number and the file are not the command's words.
                if current and current[-1].isdigit():
                    current.pop()
                is_skipping = True
                continue
            has_subshell = has_subshell or SUBSHELL_OPEN in token
            if current:
                segments.append(current)
            current = []
            continue
        current.append(token)
    if current:
        segments.append(current)
    return segments, has_subshell


def _program(*, word: str) -> str:
    return word.rsplit("/", 1)[-1]


def _skip_wrapper(*, words: list[str], index: int) -> int:
    """The index just past a wrapper program, its flags and its leading plain words."""
    value_flags, plain_count = WRAPPER_PROGRAMS[_program(word=words[index])]
    index += 1
    while index < len(words) and (words[index].startswith("-") or ASSIGNMENT.match(words[index])):
        index += 2 if words[index] in value_flags else 1
    return min(index + plain_count, len(words))


def _command_part(*, words: list[str]) -> tuple[list[str], bool]:
    """The words from the command itself on, without assignments, keywords and wrappers; and
    whether `xargs` adds words to it."""
    index = 0
    is_fed = False
    while index < len(words):
        word = words[index]
        if word in SHELL_KEYWORDS or ASSIGNMENT.match(word):
            index += 1
        elif _program(word=word) in WRAPPER_PROGRAMS:
            is_fed = is_fed or _program(word=word) == FEEDS_ARGUMENTS
            index = _skip_wrapper(words=words, index=index)
        else:
            break
    rest = words[index:]
    runner = _program(word=rest[0]) if rest else ""
    if runner in TOOL_RUNNERS and len(rest) > 2 and rest[1] in TOOL_RUNNERS[runner]:
        rest = rest[2:]
    return rest, is_fed


def _resolved(*, raw: str, cwd: Path) -> Path:
    path = Path(raw).expanduser()
    return (path if path.is_absolute() else cwd / path).resolve()


def _plain_words(*, words: Sequence[str], value_flags: frozenset[str]) -> list[str]:
    """The words that are not flags or a flag's value."""
    plain: list[str] = []
    index = 0
    while index < len(words):
        word = words[index]
        if word in value_flags:
            index += 2
            continue
        if not word.startswith("-"):
            plain.append(word)
        index += 1
    return plain


# --- git and gh --------------------------------------------------------------------------------


def _push_targets(*, arguments: list[str]) -> tuple[list[str], str]:
    """The refspecs a `git push` names: none for a push of tags only, `[""]` for the branch
    checked out. Also a problem when it pushes every branch."""
    positionals: list[str] = []
    index = 0
    while index < len(arguments):
        token = arguments[index]
        if token in GIT_PUSH_EVERYTHING_FLAGS:
            return [], "push every branch at once in a repository that is not the owner's own"
        if token in GIT_PUSH_VALUE_FLAGS:
            index += 2
            continue
        if token == "--":
            positionals.extend(arguments[index + 1 :])
            break
        if not token.startswith("-"):
            positionals.append(token)
        index += 1
    refspecs = positionals[1:]
    if not refspecs and GIT_TAGS_ONLY_FLAG in arguments:
        return [], ""
    return refspecs or [""], ""


def _destination(*, refspec: str, current: str) -> str:
    """The branch a refspec writes on the remote; empty when it cannot be told."""
    if any(mark in refspec for mark in SHELL_WORKED_OUT):
        return ""
    spec = refspec.removeprefix(FORCE_MARK)
    source, has_separator, target = spec.partition(REFSPEC_SEPARATOR)
    named = (target if has_separator and target else source) if spec else ""
    if not named or named in HEAD_NAMES:
        named = current
    return named.removeprefix(HEADS_PREFIX)


def _git_place(*, words: list[str], cwd: Path) -> tuple[int, Path, bool]:
    """Where git's subcommand starts, the folder it runs in, and whether it is pointed at
    another git folder."""
    index = 1
    here = cwd
    is_elsewhere = False
    while index < len(words) and words[index].startswith("-"):
        flag = words[index]
        if flag == GIT_CHDIR_FLAG and index + 1 < len(words):
            here = _resolved(raw=words[index + 1], cwd=here)
            index += 2
        elif flag in GIT_GLOBAL_VALUE_FLAGS:
            index += 2
        elif flag.startswith(GIT_ELSEWHERE_FLAGS):
            is_elsewhere = True
            index += 1 if "=" in flag else 2
        else:
            index += 1
    return index, here, is_elsewhere


def _git_problem(*, segment: _Segment, cwd: Path, line: _Line) -> str | None:
    """A push to the base branch of a repository that is not the owner's, or None."""
    words = segment.command
    index, here, is_elsewhere = _git_place(words=words, cwd=cwd)
    sub = words[index] if index < len(words) else ""
    is_rename = sub == "branch" and bool(GIT_BRANCH_RENAME_FLAGS.intersection(words))
    if sub in GIT_BRANCH_MOVERS or is_rename:
        line.is_branch_moved = True
    if sub != "push":
        return None
    rule = None if is_elsewhere else line.rule_for(cwd=here)
    if rule is not None and rule.own:
        return None
    if segment.is_fed_arguments:
        return "push a branch that xargs names, in a repository that is not the owner's own"
    refspecs, problem = _push_targets(arguments=words[index + 1 :])
    if problem:
        return problem
    current = "" if is_elsewhere or line.is_branch_moved else line.branch_of(here)
    protected = PROTECTED_BRANCHES | ({rule.base} if rule is not None and rule.base else set())
    for refspec in refspecs:
        target = _destination(refspec=refspec, current=current)
        if not target:
            return (
                "push to a branch it cannot tell from the command, in a repository that is not "
                + "the owner's own"
            )
        if any(char in target for char in GLOB_CHARS):
            return f"push to {target}: a pattern may include the base branch"
        if target in protected:
            return f"push to {target}, the base branch of a repository that is not the owner's own"
    return None


def _gh_names_repo(*, segment: _Segment) -> bool:
    """Whether a gh command names its repository itself, so the folder it runs in says
    nothing about whose it is."""
    if any(word.startswith(GH_REPO_ENV) for word in segment.words):
        return True
    for word in segment.command[1:]:
        if word in GH_REPO_FLAGS or word.startswith(("--repo=", "-R")):
            return True
        if PULL_REQUEST_URL.search(word):
            return True
    return False


def _gh_api_problem(*, arguments: list[str]) -> str | None:
    text = " ".join(arguments)
    if GH_API_MERGE.search(text):
        return "merge or turn on auto-merge through the GitHub API (use `gh pr merge`)"
    methods = [
        arguments[index + 1].upper()
        for index, word in enumerate(arguments[:-1])
        if word in GH_API_METHOD_FLAGS
    ]
    is_write = any(word in GH_API_WRITE_FLAGS for word in arguments) or any(
        method != GH_API_READ_METHOD for method in methods
    )
    if is_write and GH_API_PR_POSTS.search(text):
        return "comment on or review a pull request through the GitHub API"
    return None


def _gh_problem(*, segment: _Segment, cwd: Path, line: _Line) -> str | None:
    """Merging, commenting or reviewing a pull request outside the owner's repositories, or a
    workflow run or release that deploys."""
    arguments = segment.command[1:]
    plain = _plain_words(words=arguments, value_flags=frozenset(GH_REPO_FLAGS))
    if plain[:1] == [GH_API]:
        return _gh_api_problem(arguments=arguments)
    if tuple(plain[:2]) in GH_DEPLOY_FORMS:
        return "deploy or publish anything"
    if len(plain) < 2 or plain[0] != "pr" or plain[1] not in GH_PR_STOPS:
        return None
    if line.is_own(cwd=cwd) and not _gh_names_repo(segment=segment):
        return None
    return GH_PR_STOPS[plain[1]]


# --- deploys and posting -------------------------------------------------------------------------


def _deploy_problem(*, words: list[str]) -> str | None:
    """None unless the command deploys or publishes. A dry run never does."""
    program, arguments = _program(word=words[0]), words[1:]
    if any(word.startswith(DRY_RUN_FLAG) for word in arguments):
        return None
    plain = _plain_words(words=arguments, value_flags=DEPLOY_VALUE_FLAGS)
    first = plain[0] if plain else ""
    is_rollout = program == "kubectl" and first == KUBECTL_ROLLOUT
    is_deploy = (
        first in DEPLOY_FIRST_WORD.get(program, frozenset())
        or any(word in DEPLOY_ANY_WORD.get(program, frozenset()) for word in plain)
        or (is_rollout and bool(KUBECTL_ROLLOUT_CHANGES.intersection(plain[1:2])))
        or (program == "aws" and plain[1:2] == [AWS_DEPLOY_SECOND_WORD])
        or (program == "vercel" and VERCEL_PRODUCTION_FLAG in arguments)
        or _is_deploy_target(program=program, plain=plain)
    )
    return "deploy or publish anything" if is_deploy else None


def _is_deploy_target(*, program: str, plain: list[str]) -> bool:
    """`make deploy`, `just release-prod`, `npm run deploy:staging`."""
    if program not in TARGET_RUNNERS:
        return False
    targets = plain
    if TARGET_RUNNERS[program]:
        if plain[:1] != [SCRIPT_RUN_WORD]:
            return False
        targets = plain[1:2]
    return any(DEPLOY_TARGET.match(target) for target in targets)


def _posting_problem(*, words: list[str]) -> str | None:
    program = _program(word=words[0])
    is_posting = program in MAIL_PROGRAMS or (
        program in WEB_CLIENTS and any(CHAT_POST.search(word) for word in words[1:])
    )
    return "post or send a message to other people" if is_posting else None


def _wiring_problem(*, words: list[str], line: _Line) -> str | None:
    """A command other than a plain read that names a file wiring the guard in."""
    if not any(mark in word for word in words for mark in line.marks):
        return None
    program = _program(word=words[0])
    if program in READ_PROGRAMS:
        return None
    if program == "git" and not GIT_FILE_WRITERS.intersection(words[1:]):
        return None
    return "touch the files that decide what the guard allows"


def _segment_problem(*, segment: _Segment, cwd: Path, line: _Line) -> str | None:
    words = segment.command
    program = _program(word=words[0])
    if program == "git":
        problem = _git_problem(segment=segment, cwd=cwd, line=line)
    elif program == "gh":
        problem = _gh_problem(segment=segment, cwd=cwd, line=line)
    else:
        problem = _deploy_problem(words=words) or _posting_problem(words=words)
    return problem or _wiring_problem(words=words, line=line)


def _nested_command(*, words: list[str]) -> str:
    """The command a shell's `-c` or `eval` runs, or empty."""
    program = _program(word=words[0])
    if program == EVAL:
        return " ".join(words[1:])
    if program not in SHELL_PROGRAMS:
        return ""
    for index, word in enumerate(words[1:-1], start=1):
        if word.startswith("-") and not word.startswith("--") and "c" in word[1:]:
            return words[index + 1]
    return ""


def _line_problem(*, command: str, cwd: Path, line: _Line, depth: int = 0) -> str | None:
    """Each simple command on the line in turn, following `cd` along it and into commands a
    shell's `-c` runs."""
    parsed = _segments(command=command)
    if parsed is None:
        if re.search(r"\bgit\b.*\bpush\b|\bgh\b.*\b(merge|comment|review)\b", command):
            return "run a push or pull request command whose quoting it cannot read"
        return None
    segments, has_subshell = parsed
    line.is_tangled = line.is_tangled or has_subshell
    here = cwd
    for words in segments:
        command_words, is_fed = _command_part(words=words)
        if not command_words:
            continue
        program = _program(word=command_words[0])
        if program in ("cd", "pushd") and len(command_words) == 2 and command_words[1] != "-":
            here = _resolved(raw=command_words[1], cwd=here)
            continue
        if program == "popd":
            line.is_tangled = True
            continue
        segment = _Segment(words=words, command=command_words, is_fed_arguments=is_fed)
        problem = _segment_problem(segment=segment, cwd=here, line=line)
        if problem:
            return problem
        nested = _nested_command(words=command_words)
        if nested and depth < MAX_NESTING:
            problem = _line_problem(command=nested, cwd=here, line=line, depth=depth + 1)
            if problem:
                return problem
    return None


# --- production data -------------------------------------------------------------------------


def statement_timeout_ms(*, text: str) -> int | None:
    """The longest statement timeout `text` sets, in milliseconds, or None when it sets none.
    A plain number is milliseconds, as Postgres reads it; `_in_seconds` is seconds."""
    found: list[int] = []
    for match in STATEMENT_TIMEOUT.finditer(text):
        unit = (match.group("unit") or "").lower()
        if not unit:
            unit = "s" if match.group("seconds") else "ms"
        found.append(int(match.group("amount")) * UNIT_MS[unit])
    if not found:
        return None
    # Zero turns the timeout off.
    return max(found) if all(found) else 0


def prod_query_problem(*, text: str) -> str | None:
    """None when `text`, a production query, only reads and stops itself within five minutes."""
    if WRITE_SQL.search(text):
        return "write to production data (read-only queries only)"
    timeout = statement_timeout_ms(text=text)
    if timeout is None:
        return (
            "query a production database without a statement timeout "
            + "(set statement_timeout to at most 5 minutes)"
        )
    if timeout == 0 or timeout > MAX_STATEMENT_TIMEOUT_MS:
        return "query a production database with a statement timeout over 5 minutes"
    return None


def _input_text(*, tool_input: dict[str, object]) -> str:
    """Every piece of text in a tool's input, one per line, nested values included. A plain
    setting reads as `key = value`, so a timeout given as a parameter counts."""
    pieces: list[str] = []

    def collect(value: object) -> None:
        if isinstance(value, str):
            pieces.append(value)
        elif isinstance(value, dict):
            for key, item in value.items():
                if isinstance(item, (str, int)) and not isinstance(item, bool):
                    pieces.append(f"{key} = {item}")
                else:
                    collect(item)
        elif isinstance(value, list):
            for item in value:
                collect(item)

    collect(tool_input)
    return "\n".join(pieces)


# --- the guard's own wiring --------------------------------------------------------------------


def _wiring_marks(*, protected: Sequence[str]) -> list[str]:
    """Text that names a file wiring the guard in, as a command could spell it."""
    marks = [CLAUDE_SETTINGS_MARK]
    home = str(Path.home())
    for raw in (*protected, *GUARD_WIRING_FILES):
        expanded = str(Path(raw).expanduser())
        marks.extend([raw, expanded])
        if expanded.startswith(home + "/"):
            marks.append("~" + expanded[len(home) :])
    return [mark for mark in dict.fromkeys(marks) if mark]


def _is_wiring_path(*, raw: str, cwd: Path, protected: Sequence[str]) -> bool:
    if not raw:
        return False
    try:
        target = _resolved(raw=raw, cwd=cwd)
    except (OSError, RuntimeError, ValueError):
        return True
    if CLAUDE_SETTINGS_MARK in target.as_posix():
        return True
    for place in (*protected, *GUARD_WIRING_FILES):
        try:
            base = Path(place).expanduser().resolve()
        except (OSError, RuntimeError):
            continue
        if target == base or base in target.parents:
            return True
    return False


# --- the decision ------------------------------------------------------------------------------


def hard_stop_problem(
    *,
    tool_name: str,
    tool_input: dict[str, object],
    cwd: Path,
    hard_stops: HardStops,
    repos: Sequence[RepoRule] = (),
    protected: Sequence[str] = (),
    branch_of: CurrentBranch,
    find_repo: RepoOf = repo_of,
) -> str | None:
    """What this call would do that a fully trusted run may never do, or None."""
    if any(fnmatch.fnmatchcase(tool_name, pattern) for pattern in hard_stops.tools):
        return f"call {tool_name}: the settings list it as a hard stop"
    if any(fnmatch.fnmatchcase(tool_name, pattern) for pattern in hard_stops.prod_db_tools):
        problem = prod_query_problem(text=_input_text(tool_input=tool_input))
        if problem:
            return problem
    if tool_name in EDIT_TOOLS:
        for key in EDIT_PATH_KEYS:
            value = tool_input.get(key)
            raw = value if isinstance(value, str) else ""
            if _is_wiring_path(raw=raw, cwd=cwd, protected=protected):
                return f"change {raw}: it decides what the guard allows"
        return None
    if tool_name != BASH_TOOL:
        return None
    value = tool_input.get("command")
    return bash_hard_stop_problem(
        command=value if isinstance(value, str) else "",
        cwd=cwd,
        hard_stops=hard_stops,
        repos=repos,
        protected=protected,
        branch_of=branch_of,
        find_repo=find_repo,
    )


def bash_hard_stop_problem(
    *,
    command: str,
    cwd: Path,
    hard_stops: HardStops,
    repos: Sequence[RepoRule] = (),
    protected: Sequence[str] = (),
    branch_of: CurrentBranch,
    find_repo: RepoOf = repo_of,
) -> str | None:
    """What this shell command would do that a fully trusted run may never do, or None."""
    for pattern in hard_stops.bash:
        if re.search(pattern, command):
            return f"run a command the settings list as a hard stop ({pattern})"
    lowered = command.casefold()
    if any(host.casefold() in lowered for host in hard_stops.prod_db_hosts):
        problem = prod_query_problem(text=command)
        if problem:
            return problem
    marks = _wiring_marks(protected=protected)
    if REDIRECT_MARK in command and any(mark in command for mark in marks):
        return "write to the files that decide what the guard allows"
    line = _Line(repos=repos, branch_of=branch_of, find_repo=find_repo, marks=marks)
    return _line_problem(command=command, cwd=cwd, line=line)
