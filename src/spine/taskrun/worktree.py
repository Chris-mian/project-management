"""A fresh worktree and branch for a code task."""

from __future__ import annotations

import os
import re
import shlex
import subprocess
from pathlib import Path

from ..task.model import Task
from .config import RepoConfig
from .constants import GIT_TIMEOUT_SECONDS, SETUP_TIMEOUT_SECONDS, SLUG_MAX_CHARS
from .launch import PATH_ENV_VAR, shell_path

GIT = "git"
REMOTE = "origin"
NON_SLUG_CHARS = re.compile(r"[^a-z0-9]+")


class WorktreeError(RuntimeError):
    """The worktree could not be created or set up."""


def branch_name(*, task: Task, prefix: str) -> str:
    """`<prefix>/<task id>-<title words>`, lower case, safe as a branch and a folder name."""
    slug = NON_SLUG_CHARS.sub("-", task.title.lower()).strip("-")[:SLUG_MAX_CHARS].strip("-")
    name = f"{task.task_id.lower()}-{slug}" if slug else task.task_id.lower()
    return f"{prefix.strip('/')}/{name}"


def worktree_path(*, repo: RepoConfig, branch: str) -> Path:
    return repo.path.parent / f"{repo.path.name}-{branch.replace('/', '-')}"


def _run(*, arguments: list[str], cwd: Path, timeout: int) -> None:
    shown = " ".join(arguments)
    try:
        done = subprocess.run(
            arguments,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            # A scheduled pass has a bare PATH; setup needs the tools a terminal finds.
            env={**os.environ, PATH_ENV_VAR: shell_path()},
        )
    except (OSError, subprocess.SubprocessError) as cause:
        raise WorktreeError(f"`{shown}` could not run: {cause}") from cause
    if done.returncode != 0:
        lines = (done.stderr or done.stdout).strip().splitlines()
        raise WorktreeError(f"`{shown}` failed: {lines[-1] if lines else 'no output'}")


def ensure_worktree(*, repo: RepoConfig, task: Task, prefix: str) -> tuple[Path, str]:
    """The task's worktree and branch, created from the repo's base when missing."""
    if task.worktree and task.branch and Path(task.worktree).is_dir():
        return Path(task.worktree), task.branch
    if not repo.path.is_dir():
        raise WorktreeError(f"{repo.path} is not a folder on this machine")
    branch = branch_name(task=task, prefix=prefix)
    path = worktree_path(repo=repo, branch=branch)
    if path.exists():
        raise WorktreeError(f"{path} already exists")
    _run(arguments=[GIT, "fetch", REMOTE], cwd=repo.path, timeout=GIT_TIMEOUT_SECONDS)
    _run(
        arguments=[GIT, "worktree", "add", str(path), "-b", branch, repo.base],
        cwd=repo.path,
        timeout=GIT_TIMEOUT_SECONDS,
    )
    for command in repo.setup:
        _run(arguments=shlex.split(command), cwd=path, timeout=SETUP_TIMEOUT_SECONDS)
    return path, branch
