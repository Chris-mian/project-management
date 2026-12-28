"""Commit a task file to the git repo it lives in, then push it.

It stages and commits only the given paths, so other people's staged or dirty files in
the same repo are left exactly as they were. It never rebases, stashes, resets or runs
`add -A` itself. push.py does the push, and what follows a refused one.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from ..constants import (
    TASK_LOCK_POLL_SECONDS,
    TASK_REBASE_WAIT_SECONDS,
    TASK_SYNC_GIT_TIMEOUT_SECONDS,
    TASK_SYNC_INDEX_LOCK_RETRIES,
    TASK_SYNC_INDEX_LOCK_RETRY_SECONDS,
)

GIT = "git"
PUSH_MODULE = "spine.task.push"
INDEX_LOCK_MARKER = "index.lock"
IN_PROGRESS_MARKERS = ("rebase-merge", "rebase-apply", "MERGE_HEAD")
# Inherited from a git hook, these would point git at some other repository.
GIT_LOCATION_ENV_VARS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX")
NO_PROMPT_ENV = {"GIT_TERMINAL_PROMPT": "0"}


@dataclass(frozen=True, slots=True)
class SyncResult:
    """What sync did. `pushed` is True only when a push returned 0 while we waited."""

    committed: bool
    pushed: bool
    reason: str
    in_repo: bool = True
    push_started: bool = False


@dataclass(frozen=True, slots=True)
class _GitOutcome:
    returncode: int
    stderr: str

    @property
    def is_ok(self) -> bool:
        return self.returncode == 0

    @property
    def first_error_line(self) -> str:
        lines = [line.strip() for line in self.stderr.splitlines() if line.strip()]
        return lines[0] if lines else f"git exited {self.returncode}"


def git_env() -> dict[str, str]:
    """This process's environment, less what points git at another repository, and with
    git's login prompt off."""
    environment = {
        key: value for key, value in os.environ.items() if key not in GIT_LOCATION_ENV_VARS
    }
    environment.update(NO_PROMPT_ENV)
    return environment


def _run_git(*, cwd: Path, arguments: Sequence[str]) -> tuple[_GitOutcome, str]:
    try:
        completed = subprocess.run(
            [GIT, "-C", str(cwd), *arguments],
            capture_output=True,
            text=True,
            timeout=TASK_SYNC_GIT_TIMEOUT_SECONDS,
            env=git_env(),
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as failure:
        return _GitOutcome(returncode=-1, stderr=str(failure)), ""
    return _GitOutcome(returncode=completed.returncode, stderr=completed.stderr), completed.stdout


def _run_git_retrying_lock(*, cwd: Path, arguments: Sequence[str]) -> _GitOutcome:
    """Run git, retrying while another process holds index.lock."""
    outcome, _ = _run_git(cwd=cwd, arguments=arguments)
    for _ in range(TASK_SYNC_INDEX_LOCK_RETRIES):
        if outcome.is_ok or INDEX_LOCK_MARKER not in outcome.stderr:
            return outcome
        time.sleep(TASK_SYNC_INDEX_LOCK_RETRY_SECONDS)
        outcome, _ = _run_git(cwd=cwd, arguments=arguments)
    return outcome


def _repo_root(*, start: Path) -> tuple[Path, Path] | None:
    """(work tree root, absolute git dir) for the repo holding `start`, or None."""
    outcome, stdout = _run_git(
        cwd=start, arguments=("rev-parse", "--show-toplevel", "--absolute-git-dir")
    )
    lines = stdout.splitlines()
    if not outcome.is_ok or len(lines) < 2:
        return None
    return Path(lines[0]), Path(lines[1])


def _operation_in_progress(*, git_dir: Path) -> str | None:
    for marker in IN_PROGRESS_MARKERS:
        if (git_dir / marker).exists():
            return marker
    return None


def _push_failed(*, failure: OSError) -> SyncResult:
    return SyncResult(committed=True, pushed=False, reason=f"committed; push failed: {failure}")


def _start_push(*, root: Path, error_log: IO[str] | None) -> subprocess.Popen[str]:
    """Start the push in its own session so it outlives this process. `-P` keeps the
    current folder off the import path."""
    return subprocess.Popen(
        [sys.executable, "-P", "-m", PUSH_MODULE, str(root)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=error_log if error_log is not None else subprocess.DEVNULL,
        env=git_env(),
        start_new_session=True,
        text=True,
    )


def _push(*, root: Path, wait_seconds: float) -> SyncResult:
    """One push attempt. Its stderr goes to a file, not a pipe, so a push left running
    after a timeout never dies on a closed pipe."""
    if wait_seconds <= 0:
        try:
            _start_push(root=root, error_log=None)
        except OSError as failure:
            return _push_failed(failure=failure)
        return SyncResult(
            committed=True,
            pushed=False,
            push_started=True,
            reason="committed; push running in the background",
        )
    with tempfile.TemporaryFile(mode="w+") as error_log:
        try:
            process = _start_push(root=root, error_log=error_log)
            returncode = process.wait(timeout=wait_seconds)
        except OSError as failure:
            return _push_failed(failure=failure)
        except subprocess.TimeoutExpired:
            return SyncResult(
                committed=True,
                pushed=False,
                push_started=True,
                reason=f"committed; push still running after {wait_seconds:g}s",
            )
        error_log.seek(0)
        stderr = error_log.read()
    if returncode == 0:
        return SyncResult(committed=True, pushed=True, reason="committed and pushed")
    detail = _GitOutcome(returncode=returncode, stderr=stderr).first_error_line
    return SyncResult(
        committed=True,
        pushed=False,
        reason=f"committed locally; push failed ({detail}); the next autosave will carry it",
    )


def wait_while_in_progress(*, git_dir: Path) -> str | None:
    """The marker of a rebase or merge that outlasts TASK_REBASE_WAIT_SECONDS, or None. The
    autosave's rebase is over sooner, and the write is then committed now, not by the next one."""
    deadline = time.monotonic() + TASK_REBASE_WAIT_SECONDS
    marker = _operation_in_progress(git_dir=git_dir)
    while marker is not None and time.monotonic() < deadline:
        time.sleep(TASK_LOCK_POLL_SECONDS)
        marker = _operation_in_progress(git_dir=git_dir)
    return marker


def sync(*, paths: Sequence[Path], message: str, wait_seconds: float) -> SyncResult:
    """Commit exactly `paths` and push, waiting up to `wait_seconds` (0: detached).

    Does nothing, and says why, when the paths are not in a git repo or a rebase or merge
    is in progress. Never raises for a git problem; the reason carries it.
    """
    if not paths:
        return SyncResult(committed=False, pushed=False, reason="nothing to sync")
    resolved = [Path(path).expanduser().resolve() for path in paths]
    found = _repo_root(start=resolved[0].parent)
    if found is None:
        return SyncResult(
            committed=False,
            pushed=False,
            in_repo=False,
            reason="not inside a git repo; saved on this Mac only",
        )
    root, git_dir = found
    marker = wait_while_in_progress(git_dir=git_dir)
    if marker is not None:
        return SyncResult(
            committed=False,
            pushed=False,
            reason=f"{marker} in progress in {root}; commit skipped",
        )
    relative = [os.path.relpath(path, root) for path in resolved]
    added = _run_git_retrying_lock(cwd=root, arguments=("add", "--", *relative))
    if not added.is_ok:
        return SyncResult(
            committed=False, pushed=False, reason=f"git add failed: {added.first_error_line}"
        )
    staged, _ = _run_git(cwd=root, arguments=("diff", "--cached", "--quiet", "--", *relative))
    if staged.is_ok:
        return SyncResult(committed=False, pushed=False, reason="no change to commit")
    committed = _run_git_retrying_lock(
        cwd=root, arguments=("commit", "--quiet", "-m", message, "--", *relative)
    )
    if not committed.is_ok:
        return SyncResult(
            committed=False,
            pushed=False,
            reason=f"git commit failed: {committed.first_error_line}",
        )
    return _push(root=root, wait_seconds=wait_seconds)
