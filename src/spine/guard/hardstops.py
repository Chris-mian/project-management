"""The few things a fully trusted background run may still never do.

Under `"trust": "full"` a run gets every tool and an unsandboxed shell, and the worker guard
checks only these hard stops:

- merging a pull request, or pushing to the base branch, in a repository that is not marked
  as the owner's own;
- deploying;
- posting to other people (chat, email, comments and reviews on someone else's pull request);
- changing a feature gate, experiment or dynamic config;
- writing to production data, and any production database query without a short statement
  timeout;
- changing the guard's own wiring: the run's policy, the runner's settings, Claude's settings.

Generic patterns that name no real product of any one company live here. Everything that
names a real tool comes from the private settings file as `hard_stops`.

Like the rest of the guard, this stops an honest worker from a mistake. It reads command
text; a run set on getting around it (writing a script, then running it) could.
"""

from __future__ import annotations

import fnmatch
import re
import shlex
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

TRUST_LOCKED = "locked"
TRUST_FULL = "full"

# Branches no run may push to in a repository that is not the owner's, besides its base.
PROTECTED_BRANCHES = frozenset({"main", "master", "develop", "production", "staging", "release"})
HEADS_PREFIX = "refs/heads/"
HEAD = "HEAD"
FORCE_MARK = "+"
REFSPEC_SEPARATOR = ":"
GLOB_CHARS = "*?["

# Shell words that only come before the command they run.
LEADING_WORDS = frozenset(
    {
        "then",
        "do",
        "else",
        "if",
        "elif",
        "while",
        "until",
        "!",
        "{",
        "}",
        "time",
        "exec",
        "nohup",
        "command",
        "builtin",
        "sudo",
        "xargs",
        "env",
    }
)
WRAPPERS: tuple[tuple[str, ...], ...] = (("rtk", "proxy"), ("rtk",))
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
REDIRECT_START = "<>"
SHELL_PUNCTUATION = "();<>|&"
# Command substitution with backticks: read as a separate command.
BACKTICK = "`"
# How deep a command inside a quoted string (`bash -c "..."`) is looked into.
MAX_NESTING = 3

GIT_GLOBAL_VALUE_FLAGS = frozenset({"-c", "--namespace", "--exec-path", "--config-env"})
GIT_ELSEWHERE_FLAGS = ("--git-dir", "--work-tree")
GIT_CHDIR_FLAG = "-C"
GIT_PUSH_VALUE_FLAGS = frozenset({"-o", "--push-option", "--repo", "--receive-pack", "--exec"})
GIT_PUSH_EVERYTHING_FLAGS = frozenset({"--all", "--mirror", "--branches"})

GH_REPO_FLAGS = ("-R", "--repo")
# On a pull request in a repository that is not the owner's: merging is a hard stop, and so
# is commenting or reviewing, because that posts to other people.
GH_PR_STOPS: dict[str, str] = {
    "merge": "merge a pull request in a repository that is not the owner's own",
    "comment": "comment on a pull request in a repository that is not the owner's own",
    "review": "review a pull request in a repository that is not the owner's own",
}
GH_API = "api"
GH_API_MERGE = re.compile(
    r"/pulls/[^/\s]+/merge\b|/merges\b|mergePullRequest|enablePullRequestAutoMerge"
    + r"|mergeBranch|/auto-merge\b"
)

# One simple command's text: up to the next separator.
_REST = r"[^;&|\n]*\s"
DEPLOY_PATTERNS: tuple[str, ...] = (
    r"\bkubectl\b" + _REST + r"(apply|create|delete|replace|patch|edit|scale|rollout|set"
    r"|annotate|label|drain|cordon|taint|expose|run)\b",
    r"\bhelm\b" + _REST + r"(install|upgrade|uninstall|rollback|delete)\b",
    r"\b(terraform|tofu)\b" + _REST + r"(apply|destroy|import)\b",
    r"\bcdk\b" + _REST + r"(deploy|destroy)\b",
    r"\bpulumi\b" + _REST + r"(up|destroy)\b",
    r"\b(serverless|sls|sam|fly|flyctl|vercel|netlify|wrangler|firebase|amplify|copilot)\b"
    + _REST
    + r"(deploy|publish)\b",
    r"\bvercel\b" + _REST + r"--prod\b",
    r"\bgcloud\b" + _REST + r"deploy\b",
    r"\baws\b" + _REST + r"(deploy|update-service|create-deployment|start-pipeline-execution"
    r"|update-function-code)\b",
    r"\bargocd\b" + _REST + r"(sync|rollback)\b",
    r"\bkargo\b" + _REST + r"promote\b",
    r"\bdocker\b" + _REST + r"push\b",
    r"\b(npm|pnpm|yarn|cargo|uv|poetry|gem)\b" + _REST + r"publish\b",
    r"\btwine\s+upload\b",
    r"\bgh\s+(workflow\s+run|release\s+create)\b",
)
POSTING_PATTERNS: tuple[str, ...] = (
    r"(?:^|[;&|(\n])\s*(sendmail|mail|mailx|mutt|msmtp|swaks)\b",
    r"hooks\.slack\.com|discord(?:app)?\.com/api/webhooks|api\.telegram\.org/bot",
)

# SQL that changes data or the schema. Column names such as `updated_at` do not match.
WRITE_SQL = re.compile(
    r"(?i)\b(insert\s+into|update\s+[\w.\"]+\s+set|delete\s+from|truncate|upsert"
    + r"|drop\s+(table|schema|database|index|view|role|user)"
    + r"|alter\s+(table|schema|database|system|role|user|index|view)"
    + r"|create\s+(table|schema|database|index|role|user|extension|function|view)"
    + r"|grant|revoke|copy\s+\S+\s+from|merge\s+into|vacuum|reindex|refresh\s+materialized)\b"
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


def _rule_for(*, cwd: Path, repos: Sequence[RepoRule], find_repo: RepoOf) -> RepoRule | None:
    root = find_repo(cwd)
    if root is None:
        return None
    for rule in repos:
        try:
            if rule.path.expanduser().resolve() == root:
                return rule
        except (OSError, RuntimeError):
            continue
    return None


# --- reading a command line ----------------------------------------------------------------


def _segments(*, command: str) -> list[list[str]] | None:
    """The simple commands on a line, as words; None when the quoting cannot be read."""
    lexer = shlex.shlex(command.replace(BACKTICK, " ; "), posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        return None
    segments: list[list[str]] = []
    current: list[str] = []
    skip_next = False
    for token in tokens:
        if skip_next:
            skip_next = False
            continue
        if token and all(char in SHELL_PUNCTUATION for char in token):
            if token[0] in REDIRECT_START:
                # `2>&1` and `> file`: the number and the file are not the command's words.
                if current and current[-1].isdigit():
                    current.pop()
                skip_next = True
                continue
            if current:
                segments.append(current)
            current = []
            continue
        current.append(token)
    if current:
        segments.append(current)
    return segments


def _command_words(*, words: list[str]) -> list[str]:
    """The words from the command itself on: assignments, `sudo`, `env` and wrappers removed."""
    index = 0
    while index < len(words):
        word = words[index]
        if word in LEADING_WORDS or ASSIGNMENT.match(word):
            index += 1
            continue
        if words[index - 1 : index] == ["env"] and word.startswith("-"):
            index += 1
            continue
        break
    rest = words[index:]
    for wrapper in WRAPPERS:
        if tuple(rest[: len(wrapper)]) == wrapper:
            return rest[len(wrapper) :]
    return rest


def _program(*, word: str) -> str:
    return word.rsplit("/", 1)[-1]


def _resolved(*, raw: str, cwd: Path) -> Path:
    path = Path(raw).expanduser()
    return (path if path.is_absolute() else cwd / path).resolve()


@dataclass(slots=True)
class _Line:
    """What the checks of one command line share."""

    repos: Sequence[RepoRule]
    branch_of: CurrentBranch
    find_repo: RepoOf


def _push_destinations(*, arguments: list[str]) -> tuple[list[str], str]:
    """The refspecs a `git push` names, and a problem when it pushes every branch."""
    refspecs: list[str] = []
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
    return refspecs, ""


def _destination(*, refspec: str, current: str) -> str:
    """The branch a refspec writes on the remote."""
    spec = refspec.removeprefix(FORCE_MARK)
    source, has_separator, target = spec.partition(REFSPEC_SEPARATOR)
    named = target if has_separator and target else source
    if named == HEAD:
        named = current
    return named.removeprefix(HEADS_PREFIX)


def _git_problem(*, words: list[str], cwd: Path, line: _Line) -> str | None:
    """A push to the base branch of a repository that is not the owner's, or None."""
    index = 1
    here = cwd
    is_elsewhere = False
    while index < len(words) and words[index].startswith("-"):
        flag = words[index]
        if flag == GIT_CHDIR_FLAG and index + 1 < len(words):
            here = _resolved(raw=words[index + 1], cwd=here)
            index += 2
            continue
        if flag in GIT_GLOBAL_VALUE_FLAGS:
            index += 2
            continue
        if flag.startswith(GIT_ELSEWHERE_FLAGS):
            is_elsewhere = True
            index += 1 if "=" in flag else 2
            continue
        index += 1
    if index >= len(words) or words[index] != "push":
        return None
    rule = None if is_elsewhere else _rule_for(cwd=here, repos=line.repos, find_repo=line.find_repo)
    if rule is not None and rule.own:
        return None
    refspecs, problem = _push_destinations(arguments=words[index + 1 :])
    if problem:
        return problem
    current = "" if is_elsewhere else line.branch_of(here)
    protected = PROTECTED_BRANCHES | ({rule.base} if rule is not None and rule.base else set())
    targets = [_destination(refspec=spec, current=current) for spec in refspecs] or [current]
    for target in targets:
        if not target:
            return "push without naming the branch, from a checkout whose branch it cannot tell"
        if any(char in target for char in GLOB_CHARS):
            return f"push to {target}: a pattern may include the base branch"
        if target in protected:
            return f"push to {target}, the base branch of a repository that is not the owner's own"
    return None


def _gh_problem(*, words: list[str], cwd: Path, line: _Line) -> str | None:
    """Merging, commenting or reviewing a pull request outside the owner's repositories."""
    arguments = words[1:]
    names_repo = False
    plain: list[str] = []
    index = 0
    while index < len(arguments):
        token = arguments[index]
        if token in GH_REPO_FLAGS:
            names_repo = True
            index += 2
            continue
        if token.startswith(("--repo=", "-R")) and token not in GH_REPO_FLAGS:
            names_repo = True
        elif not token.startswith("-"):
            plain.append(token)
        index += 1
    if plain[:1] == [GH_API]:
        if GH_API_MERGE.search(" ".join(arguments)):
            return "merge or turn on auto-merge through the GitHub API (use `gh pr merge`)"
        return None
    if len(plain) < 2 or plain[0] != "pr" or plain[1] not in GH_PR_STOPS:
        return None
    rule = _rule_for(cwd=cwd, repos=line.repos, find_repo=line.find_repo)
    if rule is not None and rule.own and not names_repo:
        return None
    return GH_PR_STOPS[plain[1]]


def _structured_problem(*, command: str, cwd: Path, line: _Line, depth: int = 0) -> str | None:
    """Pushes and pull request actions, read word by word, following `cd` along the line and
    into commands quoted inside others (`bash -c "..."`)."""
    segments = _segments(command=command)
    if segments is None:
        if re.search(r"\bgit\b.*\bpush\b|\bgh\b.*\b(merge|comment|review)\b", command):
            return "run a push or pull request command whose quoting it cannot read"
        return None
    here = cwd
    for segment in segments:
        words = _command_words(words=segment)
        if not words:
            continue
        program = _program(word=words[0])
        if program in ("cd", "pushd") and len(words) == 2 and words[1] != "-":
            here = _resolved(raw=words[1], cwd=here)
            continue
        if program == "git":
            problem = _git_problem(words=words, cwd=here, line=line)
        elif program == "gh":
            problem = _gh_problem(words=words, cwd=here, line=line)
        else:
            problem = None
        if problem:
            return problem
        if depth < MAX_NESTING:
            for word in words[1:]:
                if any(char.isspace() for char in word) or ";" in word:
                    nested = _structured_problem(command=word, cwd=here, line=line, depth=depth + 1)
                    if nested:
                        return nested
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
    for raw in (*protected, *GUARD_WIRING_FILES):
        marks.append(raw)
        expanded = str(Path(raw).expanduser())
        marks.append(expanded)
        home = str(Path.home())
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
    command = value if isinstance(value, str) else ""
    return bash_hard_stop_problem(
        command=command,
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
    for pattern in DEPLOY_PATTERNS:
        if re.search(pattern, command):
            return "deploy or publish anything"
    for pattern in POSTING_PATTERNS:
        if re.search(pattern, command):
            return "post or send a message to other people"
    lowered = command.casefold()
    if any(host.casefold() in lowered for host in hard_stops.prod_db_hosts):
        problem = prod_query_problem(text=command)
        if problem:
            return problem
    if any(mark in command for mark in _wiring_marks(protected=protected)):
        return "touch the files that decide what the guard allows"
    line = _Line(repos=repos, branch_of=branch_of, find_repo=find_repo)
    return _structured_problem(command=command, cwd=cwd, line=line)
