"""The guard for a background run: a tool call is refused unless it is on the list.

A background run has nobody to ask, and Claude's own allow rules come from the user's settings,
which are far wider than an unattended run should have. So this hook is the gate, and it fails
closed: a tool, command or path it does not recognise is refused with a reason the worker can
act on.

Two phases. `card` may only read. `work` may also write inside the task's own folders, commit,
push the task's branch and open a draft pull request. Neither may merge, deploy, post to other
people, or call a tool that writes to another system.

It is a guardrail for an honest worker, not a sandbox: an allowed test command runs the
repository's own code.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shlex
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

PHASE_CARD = "card"
PHASE_WORK = "work"
PHASES = (PHASE_CARD, PHASE_WORK)
POLICY_ENV_VAR = "SPINE_RUNNER_POLICY"
GUARD_LOG_ENV_VAR = "SPINE_RUNNER_GUARD_LOG"

BASH_TOOL = "Bash"
EDIT_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
READ_TOOL = "Read"
SEARCH_TOOLS = frozenset({"Grep", "Glob"})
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

PROTECTED_BRANCHES = frozenset({"main", "master", "develop", "production", "staging", "release"})
HARMLESS_REDIRECT_TARGETS = frozenset({"/dev/null", "&1", "&2"})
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
# A flag that makes an otherwise read-only command write a file or run a program.
REFUSED_FLAGS: dict[str, tuple[str, ...]] = {
    "sort": ("-o", "--output"),
    "tree": ("-o",),
    "rg": ("--pre", "--pre-glob"),
    "find": ("-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprintf", "-fls"),
    "date": ("-s", "--set"),
}
SED_PRINT_SCRIPT = re.compile(r"^\d+(,(\d+|\$))?p$")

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
        "fetch",
    }
)
GIT_REFUSED_FLAG_PREFIXES: tuple[str, ...] = (
    "--output",
    "--open-files-in-pager",
    "-O",
    "--ext-diff",
    "--upload-pack",
    "--exec",
    "--receive-pack",
)
# Subcommands that read only in some forms.
GIT_BRANCH_LIST_FLAGS = frozenset(
    {"-a", "-r", "-v", "-vv", "--all", "--remotes", "--list", "-l", "--show-current"}
)
# With one of these, a name after it is a pattern or a commit, not a branch to create.
GIT_BRANCH_QUERY_FLAGS = frozenset({"--list", "-l", "--contains", "--merged", "--no-merged"})
GIT_FIRST_WORD_FORMS: dict[str, frozenset[str]] = {
    "worktree": frozenset({"list"}),
    "stash": frozenset({"list"}),
    "remote": frozenset({"-v", "show", "get-url"}),
    "config": frozenset({"--get", "--get-all", "--list", "-l"}),
}
# With no arguments these change something (`git stash` saves) or mean nothing.
GIT_BARE_FORM_WRITES = frozenset({"stash", "config"})
GIT_LISTING_SUBCOMMANDS = frozenset({"branch", "tag", *GIT_FIRST_WORD_FORMS})
GIT_WRITE_SUBCOMMANDS = frozenset({"add", "commit", "restore", "mv", "rm", "reset", "merge"})
GIT_COMMIT_REFUSED = frozenset({"--amend", "--no-verify", "-n"})
GIT_RESET_REFUSED = frozenset({"--hard", "--merge", "--keep"})
GIT_MERGE_FLAGS = frozenset({"--abort", "--continue", "--no-edit", "--no-ff", "--ff-only"})
GIT_PUSH_FLAGS = frozenset({"-u", "--set-upstream", "-q", "--quiet", "-v", "--progress"})
GIT_REMOTE = "origin"
GIT_HEAD = "HEAD"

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
        ("auth", "status"),
    }
)
GH_SEARCH = "search"
GH_API = "api"
GH_API_WRITE_FLAGS: tuple[str, ...] = (
    "-X",
    "--method",
    "-f",
    "-F",
    "--field",
    "--raw-field",
    "--input",
)
GH_GRAPHQL = "graphql"
GH_PR_CREATE_DRAFT_FLAGS = frozenset({"--draft", "-d"})
GH_PR_CREATE_REFUSED = frozenset({"--web", "-w", "--repo", "-R"})
GH_PR_EDIT_FLAGS = frozenset({"--title", "-t", "--body", "-b", "--body-file", "-F"})

SPINE_READ_FORMS: frozenset[tuple[str, ...]] = frozenset(
    {("task", "show"), ("task", "list"), ("taskboard",)}
)
SPINE_OWN_TASK_VERBS = frozenset({"step", "ask", "inbox"})
SPINE_STEP_FLAG = "--step"

FILE_WRITE_COMMANDS = frozenset({"mkdir", "touch", "cp", "mv", "rm", "chmod", "tee"})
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
    return RunPolicy(
        task_id=task_id,
        phase=phase,
        cwd=Path(cwd),
        roots=tuple(Path(root) for root in _strings(value=raw.get("roots"))),
        branch=raw.get("branch") if isinstance(raw.get("branch"), str) else "",
        bash_allow=tuple(tuple(prefix.split()) for prefix in _strings(value=raw.get("bash_allow"))),
        mcp_read=_strings(value=raw.get("mcp_read")),
        allow_web_search=raw.get("allow_web_search") is True,
    )


@dataclass(frozen=True, slots=True)
class Verdict:
    allowed: bool
    reason: str = ""


ALLOW = Verdict(allowed=True)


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


def is_secret_path(*, raw: str, cwd: Path) -> bool:
    """Whether a path names credentials. Best effort: by folder, by file, by name."""
    try:
        path = _resolved(raw=raw, cwd=cwd)
    except (OSError, RuntimeError, ValueError):
        # Too long or malformed to be a path at all (a commit message, say).
        return False
    for folder in SECRET_DIRS:
        base = Path(folder).expanduser().resolve()
        if path == base or base in path.parents:
            return True
    if any(path == Path(name).expanduser().resolve() for name in SECRET_FILES):
        return True
    name = path.name
    if any(fnmatch.fnmatch(name, pattern) for pattern in SECRET_NAME_EXCEPTIONS):
        return False
    return any(fnmatch.fnmatch(name, pattern) for pattern in SECRET_NAME_PATTERNS)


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
        parts = relative.parts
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


def _read_redirect_target(*, command: str, start: int) -> tuple[str, int]:
    """The word after a `>`: returns it and the index just past it."""
    index = start
    while index < len(command) and command[index] in " \t":
        index += 1
    begin = index
    quote = ""
    while index < len(command):
        char = command[index]
        if quote:
            if char == quote:
                quote = ""
        elif char in "'\"":
            quote = char
        elif char in WORD_END_CHARS and not (char == "&" and index == begin):
            break
        index += 1
    if quote or index == begin:
        raise ShellRefusal("a redirect with no clear target")
    return command[begin:index].strip("'\""), index


def split_command_line(*, command: str) -> list[SimpleCommand]:
    """Split a command line into simple commands.

    Refuses what it cannot check by reading: command substitution, variable expansion,
    subshells, input redirects and here-documents.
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
            if command[index + 1] == "\n":
                index += 2
                continue
            buffer.append(char)
            buffer.append(command[index + 1])
            index += 2
            continue
        if char in "'\"":
            quote = char
            buffer.append(char)
        elif char in "()":
            raise ShellRefusal("parentheses (a subshell)")
        elif char in "{}":
            raise ShellRefusal("braces (they expand into several paths)")
        elif char == "<":
            raise ShellRefusal("`<` (an input redirect or here-document)")
        elif char == ">":
            # `2>` and `&>`: the file descriptor belongs to the redirect, not the command.
            while buffer and (buffer[-1].isdigit() or buffer[-1] == "&"):
                if len(buffer) > 1 and buffer[-2] not in " \t":
                    break
                buffer.pop()
            flush()
            index += 1
            if index < len(command) and command[index] == ">":
                index += 1
            target, index = _read_redirect_target(command=command, start=index)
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


def _has_flag(*, tokens: Sequence[str], flags: Sequence[str]) -> str | None:
    """The first token that is one of `flags`, or starts with one followed by `=`."""
    for token in tokens:
        for flag in flags:
            if token == flag or token.startswith(f"{flag}="):
                return token
    return None


def _positionals(*, tokens: Sequence[str]) -> list[str]:
    return [token for token in tokens if not token.startswith("-")]


def _is_only_flags_with_values(*, tokens: Sequence[str], flags: frozenset[str]) -> bool:
    """Whether the tokens are nothing but `--flag value` or `--flag=value` from `flags`.

    A bare word that is not a flag's value would name something else to act on.
    """
    index = 0
    while index < len(tokens):
        name, has_value, _ = tokens[index].partition("=")
        if name not in flags:
            return False
        index += 1 if has_value else 2
    return index == len(tokens)


# --- command rules -----------------------------------------------------------------------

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

    @property
    def is_work(self) -> bool:
        return self.policy.phase == PHASE_WORK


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


def _check_git_write(*, sub: str, arguments: list[str], context: _Context) -> str | None:
    if sub == "commit" and GIT_COMMIT_REFUSED.intersection(arguments):
        return "commit with --amend or --no-verify"
    if sub == "reset" and GIT_RESET_REFUSED.intersection(arguments):
        return "reset --hard"
    if sub == "merge":
        for token in arguments:
            if token not in GIT_MERGE_FLAGS and not token.startswith(f"{GIT_REMOTE}/"):
                return f"merge {token} (only {GIT_REMOTE}/<branch>)"
    return None


def _is_git_listing(*, sub: str, arguments: list[str]) -> bool:
    """Whether `git <sub> <arguments>` only lists: no branch, tag or setting is changed."""
    if not arguments:
        return sub not in GIT_BARE_FORM_WRITES
    if sub in GIT_FIRST_WORD_FORMS:
        return arguments[0] in GIT_FIRST_WORD_FORMS[sub] and not any(
            token.startswith("-") and token not in GIT_FIRST_WORD_FORMS[sub]
            for token in arguments[1:]
        )
    flags = [token for token in arguments if token.startswith("-")]
    if any(flag not in GIT_BRANCH_LIST_FLAGS | GIT_BRANCH_QUERY_FLAGS for flag in flags):
        return False
    has_query = bool(GIT_BRANCH_QUERY_FLAGS.intersection(flags))
    return has_query or not _positionals(tokens=arguments)


def _check_git(*, tokens: list[str], context: _Context) -> str | None:
    """None when allowed, else what was refused."""
    if len(tokens) < 2 or tokens[1].startswith("-"):
        return "run git with global options"
    sub, arguments = tokens[1], tokens[2:]
    refused = _has_flag(tokens=arguments, flags=GIT_REFUSED_FLAG_PREFIXES)
    if refused or any(token.startswith("-O") for token in arguments):
        return f"run git {sub} with {refused or '-O'}"
    if sub in GIT_READ_SUBCOMMANDS:
        return None
    if sub in GIT_LISTING_SUBCOMMANDS:
        if _is_git_listing(sub=sub, arguments=arguments):
            return None
        return f"run git {sub} {' '.join(arguments)}".rstrip()
    if not context.is_work:
        return f"run git {sub} (this run only reads)"
    if sub == "push":
        return _check_git_push(arguments=arguments, context=context)
    if sub == "checkout":
        # Only `git checkout -- <paths>`: discarding its own edits, never switching branch.
        if "--" in arguments and not _positionals(tokens=arguments[: arguments.index("--")]):
            return None
        return "switch branches (only `git checkout -- <paths>`)"
    if sub in GIT_WRITE_SUBCOMMANDS:
        return _check_git_write(sub=sub, arguments=arguments, context=context)
    return f"run git {sub}"


def _check_gh(*, tokens: list[str], context: _Context) -> str | None:
    arguments = tokens[1:]
    if not arguments:
        return "run gh with no command"
    if arguments[0] == GH_SEARCH:
        return None
    if arguments[0] == GH_API:
        refused = _has_flag(tokens=arguments, flags=GH_API_WRITE_FLAGS)
        if refused or any(GH_GRAPHQL in token for token in arguments):
            return "call the GitHub API with anything but a plain read"
        return None
    form = (arguments[0], arguments[1]) if len(arguments) > 1 else (arguments[0], "")
    if form in GH_READ_FORMS:
        return None
    rest = arguments[2:]
    if form == ("pr", "create") and context.is_work:
        if not GH_PR_CREATE_DRAFT_FLAGS.intersection(rest):
            return "open a pull request that is not a draft (add --draft)"
        refused = _has_flag(tokens=rest, flags=tuple(GH_PR_CREATE_REFUSED))
        return f"run gh pr create with {refused}" if refused else None
    if form == ("pr", "edit") and context.is_work:
        if not _is_only_flags_with_values(tokens=rest, flags=GH_PR_EDIT_FLAGS):
            return "edit anything but the title and body of its own branch's pull request"
        return None
    return f"run gh {' '.join(form).strip()}"


def _check_spine(*, tokens: list[str], context: _Context) -> str | None:
    arguments = tokens[1:]
    if tuple(arguments[:2]) in SPINE_READ_FORMS or tuple(arguments[:1]) in SPINE_READ_FORMS:
        return None
    if len(arguments) >= 2 and arguments[0] == "task" and arguments[1] in SPINE_OWN_TASK_VERBS:
        rest = arguments[2:]
        named = [rest[index + 1] for index, token in enumerate(rest[:-1]) if token == "--id"] + [
            token.split("=", 1)[1] for token in rest if token.startswith("--id=")
        ]
        if named != [context.policy.task_id]:
            return f"write to a task other than {context.policy.task_id}"
        if _has_flag(tokens=rest, flags=(SPINE_STEP_FLAG,)):
            return "move the task to another step (the runner does that)"
        return None
    return f"run spine {' '.join(arguments[:2])}".rstrip()


def _check_sed(*, tokens: list[str]) -> str | None:
    arguments = tokens[1:]
    if len(arguments) >= 2 and arguments[0] == "-n" and SED_PRINT_SCRIPT.match(arguments[1]):
        return None
    return "run sed except to print lines (`sed -n '10,20p' file`)"


def _check_file_write(*, tokens: list[str], context: _Context) -> str | None:
    name = tokens[0]
    if not context.is_work:
        return f"run {name} (this run only reads)"
    targets = _positionals(tokens=tokens[1:])
    if name == "chmod":
        targets = targets[1:]
    if name == "cp" and len(targets) >= 2:
        # Sources may sit anywhere readable; only the destination is written.
        targets = targets[-1:]
    if not targets:
        return f"run {name} with no target"
    for target in targets:
        if not is_writable_path(raw=target, cwd=context.cwd, policy=context.policy):
            return f"change {target}: it is outside this task's own folders"
    return None


def _matches_prefix(*, tokens: list[str], prefixes: Sequence[tuple[str, ...]]) -> bool:
    return any(prefix and tuple(tokens[: len(prefix)]) == prefix for prefix in prefixes)


def _check_redirects(*, command: SimpleCommand, context: _Context) -> str | None:
    for target in command.redirects:
        if target in HARMLESS_REDIRECT_TARGETS:
            continue
        if not is_writable_path(raw=target, cwd=context.cwd, policy=context.policy):
            return f"write to {target}"
    return None


def _check_cd(*, tokens: list[str], context: _Context) -> str | None:
    """`cd` is always allowed; later paths on the line are read from where it lands."""
    context.cwd = _resolved(raw=tokens[1] if len(tokens) > 1 else "~", cwd=context.cwd)
    return None


def _check_plain_read(*, tokens: list[str], context: _Context) -> str | None:
    refused = _has_flag(tokens=tokens[1:], flags=REFUSED_FLAGS.get(tokens[0], ()))
    return f"run {tokens[0]} with {refused}" if refused else None


def _check_sed_tokens(*, tokens: list[str], context: _Context) -> str | None:
    return _check_sed(tokens=tokens)


CommandCheck = Callable[..., "str | None"]
COMMAND_CHECKS: dict[str, CommandCheck] = {
    "cd": _check_cd,
    "git": _check_git,
    "gh": _check_gh,
    "spine": _check_spine,
    "sed": _check_sed_tokens,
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
        if not token.startswith("-") and is_secret_path(raw=token, cwd=context.cwd):
            return f"touch {token}: it holds credentials"
    check = COMMAND_CHECKS.get(name)
    if check is not None:
        return check(tokens=tokens, context=context)
    if context.is_work and _matches_prefix(
        tokens=tokens, prefixes=(*DEFAULT_WORK_PREFIXES, *context.policy.bash_allow)
    ):
        return None
    return f"run `{' '.join(tokens[:3])}`: it is not on the list for this run"


def check_bash(
    *, command: str, policy: RunPolicy, cwd: Path, branch_of: CurrentBranch = current_branch
) -> Verdict:
    """Check every command on the line; the first refusal refuses the whole line."""
    try:
        commands = split_command_line(command=command)
    except ShellRefusal as refusal:
        return _refuse(policy=policy, what=f"use {refusal} in a shell command")
    context = _Context(policy=policy, cwd=cwd, branch_of=branch_of)
    for simple in commands:
        try:
            problem = _check_simple(command=simple, context=context)
        except (OSError, RuntimeError, ValueError):
            problem = "run a command it could not read"
        if problem:
            return _refuse(policy=policy, what=problem)
    return ALLOW


# --- tools -------------------------------------------------------------------------------


def _text(*, tool_input: dict[str, object], key: str) -> str:
    value = tool_input.get(key)
    return value if isinstance(value, str) else ""


def decide(
    *,
    tool_name: str,
    tool_input: dict[str, object],
    policy: RunPolicy,
    cwd: Path | None = None,
    branch_of: CurrentBranch = current_branch,
) -> Verdict:
    """Whether this background run may make this tool call."""
    here = cwd or policy.cwd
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
        target = _text(tool_input=tool_input, key="file_path") or _text(
            tool_input=tool_input, key="path"
        )
        if target and is_secret_path(raw=target, cwd=here):
            return _refuse(policy=policy, what=f"read {target}: it holds credentials")
        return ALLOW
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
                mark = "allow" if verdict.allowed else "refuse"
                log.write(f"{mark}\t{payload.get('tool_name')}\n")
        except OSError:
            pass
    return verdict
