"""Push a finished run's branch and open its draft pull request.

A run's shell has no login for the code host, so nothing it runs can push, merge or comment.
This step happens after the run has ended, outside it, with a fixed set of commands: one
push of the task's own branch, never forced, and one draft pull request.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from ..guard.worker import CLOSED_SUBPATHS
from .constants import GIT_TIMEOUT_SECONDS
from .launch import PATH_ENV_VAR, shell_path

GIT = "git"
GH = "gh"
REMOTE = "origin"
REMOTE_PREFIX = f"{REMOTE}/"
URL_PREFIX = "https://"
ATTRIBUTION = "🤖 Generated with [Claude Code](https://claude.com/claude-code)"
NOT_PUSHED = "The branch was not pushed: {reason}"
PUSHED = "The runner pushed branch `{branch}` ({count} commit(s))."
NO_PULL_REQUEST = " No pull request was opened: {reason}"


@dataclass(frozen=True, slots=True)
class PublishRequest:
    """One branch to push, and the pull request to open for it when `open_pr` is set."""

    worktree: Path
    branch: str
    base: str
    title: str
    body: str
    body_path: Path
    open_pr: bool


@dataclass(frozen=True, slots=True)
class Published:
    """What happened: the pull request's address when there is one, and a line for the task."""

    pr_url: str = ""
    note: str = ""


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
            env={**os.environ, PATH_ENV_VAR: shell_path()},
        )
    except (OSError, subprocess.SubprocessError) as problem:
        return Ran(code=1, out="", err=str(problem))
    return Ran(code=done.returncode, out=done.stdout, err=done.stderr)


def _closed_path(*, paths: Sequence[str]) -> str:
    """The first changed path a background run may never change, or empty."""
    for path in paths:
        parts = Path(path).parts
        if any(parts[: len(closed)] == closed for closed in CLOSED_SUBPATHS):
            return path
    return ""


def _push_problem(*, request: PublishRequest, run: Execute) -> tuple[int, str]:
    """How many commits the branch adds, and why they cannot be pushed (empty when they can)."""
    span = f"{request.base}..refs/heads/{request.branch}"
    counted = run([GIT, "rev-list", "--count", span], request.worktree)
    if counted.code != 0 or not counted.out.strip().isdigit():
        return 0, f"its commits could not be counted ({counted.last_line})."
    count = int(counted.out.strip())
    if count == 0:
        return 0, ""
    changed = run(
        [GIT, "diff", "--name-only", f"{request.base}...refs/heads/{request.branch}"],
        request.worktree,
    )
    if changed.code != 0:
        return count, f"its changes could not be listed ({changed.last_line})."
    closed = _closed_path(paths=changed.out.splitlines())
    if closed:
        return count, f"it changes {closed}, which a background run may not change."
    return count, ""


def _existing_pull_request(*, request: PublishRequest, run: Execute) -> str:
    listed = run(
        [GH, "pr", "list", "--head", request.branch, "--state", "open", "--json", "url"]
        + ["--jq", ".[0].url"],
        request.worktree,
    )
    address = listed.out.strip()
    return address if listed.code == 0 and address.startswith(URL_PREFIX) else ""


def _body(*, request: PublishRequest) -> str:
    body = request.body.strip() or request.title
    return body if ATTRIBUTION in body else f"{body}\n\n{ATTRIBUTION}"


def _open_pull_request(*, request: PublishRequest, run: Execute) -> tuple[str, str]:
    """The new draft pull request's address, or why there is none."""
    request.body_path.write_text(_body(request=request) + "\n", encoding="utf-8")
    created = run(
        [GH, "pr", "create", "--draft", "--title", request.title]
        + ["--body-file", str(request.body_path)]
        + ["--head", request.branch, "--base", request.base.removeprefix(REMOTE_PREFIX)],
        request.worktree,
    )
    address = next(
        (line.strip() for line in created.out.splitlines() if line.startswith(URL_PREFIX)), ""
    )
    if created.code != 0 or not address:
        return "", created.last_line
    return address, ""


def publish(request: PublishRequest, *, run: Execute = execute) -> Published:
    """Push the branch when it has commits; open a draft pull request when asked to."""
    count, problem = _push_problem(request=request, run=run)
    if problem:
        return Published(note=NOT_PUSHED.format(reason=problem))
    if count == 0:
        return Published()
    ref = f"refs/heads/{request.branch}"
    # No hooks: a hook is code from the repository, and this runs outside the sandbox.
    pushed = run([GIT, "push", "--no-verify", "-u", REMOTE, f"{ref}:{ref}"], request.worktree)
    if pushed.code != 0:
        return Published(note=NOT_PUSHED.format(reason=pushed.last_line))
    note = PUSHED.format(branch=request.branch, count=count)
    address = _existing_pull_request(request=request, run=run)
    if address or not request.open_pr:
        return Published(pr_url=address, note=note)
    address, problem = _open_pull_request(request=request, run=run)
    if problem:
        note += NO_PULL_REQUEST.format(reason=problem)
    return Published(pr_url=address, note=note)
