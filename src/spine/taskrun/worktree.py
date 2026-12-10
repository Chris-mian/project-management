"""A fresh worktree and branch for a code task."""

from __future__ import annotations

import functools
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
GIT_DIR_NAME = ".git"
GIT_POINTER_PREFIX = "gitdir:"
WORKTREES_DIR_NAME = "worktrees"
# What decides which git settings and programs apply. A commit writes none of them.
COMMON_DIR_FILE_NAME = "commondir"
REPOSITORY_INTERNALS = ("config", "hooks", "info", "config.worktree", COMMON_DIR_FILE_NAME)
WORKTREE_INTERNALS = ("commondir", "gitdir", "config.worktree")
# What changes the tools and hooks Claude itself loads in a folder the next time it starts.
SETTINGS_NAMES = (".claude", ".mcp.json")
INCLUDED_SETTINGS_PATTERN = r"^include(if\..*)?\.path$"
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


def settings_paths(*, folder: Path) -> tuple[str, ...]:
    """In `folder`, the files a run must not write: Claude would load them on its next start."""
    return tuple(str(folder / name) for name in SETTINGS_NAMES)


def git_internals(*, worktree: Path, repo: Path) -> tuple[str, ...]:
    """The files a run in `worktree` must not write: they choose git's settings and hooks."""
    pointer = worktree / GIT_DIR_NAME
    try:
        text = pointer.read_text(encoding="utf-8").strip()
    except OSError as cause:
        raise WorktreeError(f"{worktree} is not a git worktree: {cause}") from cause
    own = Path(text.removeprefix(GIT_POINTER_PREFIX).strip())
    shared = repo / GIT_DIR_NAME
    if not text.startswith(GIT_POINTER_PREFIX) or (
        own.parent.resolve() != (shared / WORKTREES_DIR_NAME).resolve()
    ):
        raise WorktreeError(f"{worktree} is not a worktree of {repo}")
    return (
        str(pointer),
        *(str(shared / name) for name in REPOSITORY_INTERNALS),
        *(str(own / name) for name in WORKTREE_INTERNALS),
        *_other_worktrees(shared=shared, own=own),
    )


def _other_worktrees(*, shared: Path, own: Path) -> list[str]:
    """Git's folders for the repository's other worktrees: someone else's work in progress."""
    try:
        entries = sorted((shared / WORKTREES_DIR_NAME).iterdir())
    except OSError:
        return []
    return [str(entry) for entry in entries if entry.resolve() != own.resolve()]


@functools.lru_cache(maxsize=1)
def included_settings_files() -> tuple[str, ...]:
    """Files the user's git settings pull in, such as a per-folder name and email. A commit
    made without them would carry the wrong author."""
    try:
        listed = subprocess.run(
            [GIT, "config", "--global", "--get-regexp", INCLUDED_SETTINGS_PATTERN],
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ()
    values = [line.split(maxsplit=1)[1] for line in listed.stdout.splitlines() if " " in line]
    return tuple(str(Path.home() / Path(value).expanduser()) for value in values)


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
    if os.path.lexists(repo.path / GIT_DIR_NAME / COMMON_DIR_FILE_NAME):
        raise WorktreeError(f"{repo.path} has a `commondir` file in its git folder; not used")
    _run(arguments=[GIT, "fetch", REMOTE], cwd=repo.path, timeout=GIT_TIMEOUT_SECONDS)
    _run(
        arguments=[GIT, "worktree", "add", str(path), "-b", branch, repo.base],
        cwd=repo.path,
        timeout=GIT_TIMEOUT_SECONDS,
    )
    for command in repo.setup:
        _run(arguments=shlex.split(command), cwd=path, timeout=SETUP_TIMEOUT_SECONDS)
    return path, branch
