"""Push a finished run's branch and open its draft pull request.

This runs after the run has ended, outside its sandbox, with the user's login, so it treats
everything the run could write as data: git never runs inside the worktree, a pointer planted
in the git folder stops the push, commits are named by hash, the base comes from the remote,
and the push goes to the address in the repository's own settings file, which a run cannot
write. A run that forges git's object files is not defended against.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from ..guard.worker import CLOSED_SUBPATHS
from .constants import GIT_TIMEOUT_SECONDS
from .launch import PATH_ENV_VAR, shell_path

GIT = "git"
GH = "gh"
ENV = "/usr/bin/env"
# Git reads a `commondir` file in any git folder and takes its settings from where it points.
# Naming the folder keeps the settings coming from the real one; branches still follow the
# file, so finding one also stops the push.
COMMON_DIR_ENV_VAR = "GIT_COMMON_DIR"
COMMON_DIR_FILE_NAME = "commondir"
SHORT_HASH_CHARS = 12
REMOTE_PREFIX = "origin/"
URL_PREFIX = "https://"
HEADS = "refs/heads/"
NUL = "\0"
COMMIT_HASH = re.compile(r"^[0-9a-f]{40,64}$")
# owner/name out of git@host:owner/name.git, ssh://git@host/owner/name and https://host/owner/name
HOSTED_REPOSITORY = re.compile(
    r"^(?:git@|ssh://git@|https://)github\.com[:/]([\w.-]+/[\w.-]+?)(?:\.git)?/?$"
)
# Settings a repository could carry that run a program; none of them may apply here.
SAFE_SETTINGS: tuple[str, ...] = (
    "core.hooksPath=/dev/null",
    "core.fsmonitor=false",
    "protocol.ext.allow=never",
)
GIT_ENVIRONMENT = {"GIT_NO_REPLACE_OBJECTS": "1", "GIT_TERMINAL_PROMPT": "0"}
ATTRIBUTION = "🤖 Generated with [Claude Code](https://claude.com/claude-code)"
NOT_PUSHED = "The branch was not pushed: {reason}"
PUSHED = "The runner pushed branch `{branch}` ({count} commit(s) ahead of `{base}`)."
NO_PULL_REQUEST = " No pull request was opened: {reason}"
NOT_HOSTED = "the repository's remote is not on GitHub."
REDIRECTED = "the repository's git folder holds a `commondir` file, which only a worktree has."
MOVED = "the branch moved after it was held (held at {held}, now at {now})."


@dataclass(frozen=True, slots=True)
class PublishRequest:
    """One branch of `repo` to push, and the pull request to open when `open_pr` is set."""

    repo: Path
    branch: str
    base: str
    title: str
    body: str
    body_path: Path
    open_pr: bool
    remote: str = ""
    # The only commit that may be pushed; empty means whatever the branch names.
    tip: str = ""


@dataclass(frozen=True, slots=True)
class Published:
    """What happened: the pull request's address when there is one, and a line for the task."""

    pr_url: str = ""
    note: str = ""
    is_pushed: bool = False


@dataclass(frozen=True, slots=True)
class Ran:
    """How one command ended."""

    code: int
    out: str
    err: str

    @property
    def last_line(self) -> str:
        lines = (self.err or self.out).strip().splitlines()
        return lines[-1] if lines else "no output"


class NotPublished(Exception):
    """Why the branch stays where it is."""


Execute = Callable[[Sequence[str], Path], Ran]
Publisher = Callable[[PublishRequest], Published]


def execute(arguments: Sequence[str], cwd: Path) -> Ran:
    """Run one command with the tools a terminal would find."""
    try:
        done = subprocess.run(
            list(arguments),
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_SECONDS,
            check=False,
            stdin=subprocess.DEVNULL,
            env={**os.environ, **GIT_ENVIRONMENT, PATH_ENV_VAR: shell_path()},
        )
    except (OSError, ValueError, subprocess.SubprocessError) as problem:
        return Ran(code=1, out="", err=str(problem))
    return Ran(code=done.returncode, out=done.stdout, err=done.stderr)


def _plain(*, text: str) -> str:
    """`text` without what a command line or a file cannot carry."""
    return text.replace(NUL, "").encode("utf-8", errors="replace").decode("utf-8")


class _Repository:
    """Git, pointed at the repository's own git folder and never at a worktree."""

    def __init__(self, *, request: PublishRequest, run: Execute) -> None:
        self.git_dir = request.repo / ".git"
        self.run = run
        # A folder no run can write: git must not pick anything up from where it stands.
        self.cwd = request.body_path.parent

    def git(self, *arguments: str) -> Ran:
        settings = [part for setting in SAFE_SETTINGS for part in ("-c", setting)]
        pinned = [ENV, f"{COMMON_DIR_ENV_VAR}={self.git_dir}"]
        return self.run(
            [*pinned, GIT, f"--git-dir={self.git_dir}", *settings, *arguments], self.cwd
        )

    def tip(self, *, branch: str) -> str:
        """The commit `branch` names."""
        return _commit(
            text=self.must(
                "rev-parse", "--verify", f"{HEADS}{branch}^{{commit}}", failure="no branch"
            ),
            failure="the branch does not name a commit.",
        )

    def must(self, *arguments: str, failure: str) -> str:
        done = self.git(*arguments)
        if done.code != 0:
            raise NotPublished(f"{failure} ({done.last_line}).")
        return done.out.strip()

    def remote(self, *, request: PublishRequest) -> str:
        """Where to push: the settings' address, else the one in the repository's own file."""
        if request.remote:
            return request.remote
        read = self.run(
            [GIT, "config", "--file", str(self.git_dir / "config"), "--get", "remote.origin.url"],
            self.cwd,
        )
        if read.code != 0 or not read.out.strip():
            raise NotPublished("the repository names no remote to push to.")
        return read.out.strip()


def _commit(*, text: str, failure: str) -> str:
    """The commit hash at the start of `text`; anything else stops the push."""
    found = text.split()[0] if text.split() else ""
    if not COMMIT_HASH.match(found):
        raise NotPublished(failure)
    return found


def _listed(*, text: str, ref: str) -> str:
    """What a remote's listing says `ref` is. A ref that only ends in the same name is another."""
    for line in text.splitlines():
        found, _, name = line.partition("\t")
        if name.strip() == ref:
            return found.strip()
    return ""


def _closed_path(*, paths: Sequence[str]) -> str:
    """The first changed path a background run may never change, or empty."""
    closed = [tuple(part.casefold() for part in subpath) for subpath in CLOSED_SUBPATHS]
    for path in paths:
        parts = tuple(part.casefold() for part in Path(path).parts)
        if any(parts[: len(subpath)] == subpath for subpath in closed):
            return path
    return ""


def _ahead(*, repository: _Repository, request: PublishRequest, remote: str) -> tuple[str, int]:
    """The branch's commit and how many commits it adds to the base as the code host has it."""
    base_branch = request.base.removeprefix(REMOTE_PREFIX)
    tip = repository.tip(branch=request.branch)
    if request.tip and tip != request.tip:
        held, now = request.tip[:SHORT_HASH_CHARS], tip[:SHORT_HASH_CHARS]
        raise NotPublished(MOVED.format(held=held, now=now))
    listed = repository.must(
        "ls-remote", remote, f"{HEADS}{base_branch}", failure="the remote did not answer"
    )
    base = _commit(
        text=_listed(text=listed, ref=f"{HEADS}{base_branch}"),
        failure=f"the remote has no `{base_branch}` branch.",
    )
    repository.must(
        "fetch", "--no-tags", "--no-write-fetch-head", remote, f"{HEADS}{base_branch}",
        failure="the base could not be fetched",
    )  # fmt: skip
    count = repository.must(
        "rev-list", "--count", f"{base}..{tip}", failure="its commits could not be counted"
    )
    if not count.isdigit():
        raise NotPublished("its commits could not be counted.")
    if int(count):
        fork = _commit(
            text=repository.must("merge-base", base, tip, failure="it shares no history"),
            failure="it shares no history with the base.",
        )
        changed = repository.must(
            "diff", "--name-only", "-z", "--no-renames", fork, tip,
            failure="its changes could not be listed",
        )  # fmt: skip
        closed = _closed_path(paths=[path for path in changed.split(NUL) if path])
        if closed:
            raise NotPublished(f"it changes {closed}, which a background run may not change.")
    return tip, int(count)


def _hosted(*, remote: str) -> str:
    """`owner/name` when the remote is on the code host this can open pull requests on."""
    found = HOSTED_REPOSITORY.match(remote)
    return found.group(1) if found else ""


def _body(*, request: PublishRequest) -> str:
    body = _plain(text=request.body).strip() or _plain(text=request.title)
    return body if ATTRIBUTION in body else f"{body}\n\n{ATTRIBUTION}"


def _pull_request(*, request: PublishRequest, hosted: str, run: Execute) -> tuple[str, str]:
    """The branch's draft pull request, opened when there is none yet; or why there is none."""
    listed = run(
        [GH, "pr", "list", "--repo", hosted, "--head", request.branch, "--state", "open"]
        + ["--json", "url", "--jq", ".[0].url"],
        request.repo,
    )
    existing = listed.out.strip()
    if listed.code == 0 and existing.startswith(URL_PREFIX):
        return existing, ""
    if not request.open_pr:
        return "", ""
    request.body_path.write_text(_body(request=request) + "\n", encoding="utf-8")
    created = run(
        [GH, "pr", "create", "--repo", hosted, "--draft", "--title", _plain(text=request.title)]
        + ["--body-file", str(request.body_path), "--head", request.branch]
        + ["--base", request.base.removeprefix(REMOTE_PREFIX)],
        request.repo,
    )
    address = next(
        (line.strip() for line in created.out.splitlines() if line.startswith(URL_PREFIX)), ""
    )
    return (address, "") if created.code == 0 and address else ("", created.last_line)


def branch_tip(request: PublishRequest, *, run: Execute = execute) -> str:
    """The commit the request's branch names now, or empty when it names none."""
    try:
        return _Repository(request=request, run=run).tip(branch=request.branch)
    except NotPublished:
        return ""


def publish(request: PublishRequest, *, run: Execute = execute) -> Published:
    """Push the branch when it has commits; open a draft pull request when asked to."""
    repository = _Repository(request=request, run=run)
    try:
        if os.path.lexists(repository.git_dir / COMMON_DIR_FILE_NAME):
            raise NotPublished(REDIRECTED)
        remote = repository.remote(request=request)
        tip, count = _ahead(repository=repository, request=request, remote=remote)
        if count == 0:
            return Published()
        # By hash, so a ref moved after the check changes nothing. Never forced, no hooks.
        repository.must(
            "push", "--no-verify", remote, f"{tip}:{HEADS}{request.branch}", failure="refused"
        )
    except NotPublished as problem:
        return Published(note=NOT_PUSHED.format(reason=problem))
    note = PUSHED.format(branch=request.branch, count=count, base=request.base)
    hosted = _hosted(remote=remote)
    if not hosted:
        return Published(
            note=note + (NO_PULL_REQUEST.format(reason=NOT_HOSTED) if request.open_pr else ""),
            is_pushed=True,
        )
    address, problem = _pull_request(request=request, hosted=hosted, run=run)
    if problem:
        note += NO_PULL_REQUEST.format(reason=problem)
    return Published(pr_url=address, note=note, is_pushed=True)
