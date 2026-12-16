"""A detached checkout of a pull request's head, and the lines its diff lets GitHub anchor."""

from __future__ import annotations

import re
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from ..paths import spine_home
from .constants import (
    CHECKOUTS_DIR_NAME,
    COMMITS_FILE_NAME,
    DIFF_CONTEXT_LINES,
    DIFF_FILE_NAME,
    DIFF_HUNK_PATTERN,
    DIFF_NEW_FILE_PREFIX,
    GIT_TIMEOUT_SECONDS,
    INPUTS_DIR_SUFFIX,
    SAFE_DIFF_OPTIONS,
    STAT_FILE_NAME,
    STATE_DIR_NAME,
)
from .shell import CommandError, CommandRunner

NO_HOOKS = ("-c", "core.hooksPath=/dev/null")
CommentableLines = dict[str, set[int]]


@dataclass(frozen=True)
class Checkout:
    """Where the head commit is checked out, and the commit the diff starts from."""

    path: Path
    merge_base: str
    head_sha: str
    inputs_path: Path


def checkouts_root() -> Path:
    return spine_home() / STATE_DIR_NAME / CHECKOUTS_DIR_NAME


def _git(*, run: CommandRunner, repo_path: Path, arguments: list[str]) -> str:
    return run(
        ["git", *NO_HOOKS, "-C", str(repo_path), *arguments], timeout_seconds=GIT_TIMEOUT_SECONDS
    ).strip()


def _fetch(*, run: CommandRunner, repo_path: Path, number: int, base_sha: str) -> None:
    _git(
        run=run,
        repo_path=repo_path,
        arguments=["fetch", "--quiet", "--no-tags", "origin", f"refs/pull/{number}/head", base_sha],
    )


@contextmanager
def review_checkout(
    *, run: CommandRunner, repo_path: Path, number: int, head_sha: str, base_sha: str, name: str
) -> Iterator[Checkout]:
    """Check out `head_sha` in its own worktree for the length of the block, then remove it."""
    _fetch(run=run, repo_path=repo_path, number=number, base_sha=base_sha)
    merge_base = _git(run=run, repo_path=repo_path, arguments=["merge-base", base_sha, head_sha])
    target = checkouts_root() / name
    inputs = checkouts_root() / (name + INPUTS_DIR_SUFFIX)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        _remove(run=run, repo_path=repo_path, target=target)
    shutil.rmtree(inputs, ignore_errors=True)
    inputs.mkdir()
    _git(
        run=run,
        repo_path=repo_path,
        arguments=["worktree", "add", "--quiet", "--detach", str(target), head_sha],
    )
    try:
        yield Checkout(path=target, merge_base=merge_base, head_sha=head_sha, inputs_path=inputs)
    finally:
        _remove(run=run, repo_path=repo_path, target=target)
        shutil.rmtree(inputs, ignore_errors=True)


def _remove(*, run: CommandRunner, repo_path: Path, target: Path) -> None:
    """Remove the checkout; a failure here must not discard a finished review."""
    for arguments in (["worktree", "remove", "--force", str(target)], ["worktree", "prune"]):
        try:
            _git(run=run, repo_path=repo_path, arguments=arguments)
            return
        except CommandError:
            continue


def _git_in(*, run: CommandRunner, checkout: Checkout, arguments: list[str]) -> str:
    return run(
        ["git", *NO_HOOKS, "-C", str(checkout.path), *arguments],
        timeout_seconds=GIT_TIMEOUT_SECONDS,
    )


def diff_text(*, run: CommandRunner, checkout: Checkout) -> str:
    """The diff as GitHub shows it, whatever the local git settings say."""
    return _git_in(
        run=run,
        checkout=checkout,
        arguments=[
            "diff",
            *SAFE_DIFF_OPTIONS,
            f"-U{DIFF_CONTEXT_LINES}",
            checkout.merge_base,
            checkout.head_sha,
        ],
    )


def write_agent_inputs(*, run: CommandRunner, checkout: Checkout, diff: str) -> None:
    """Write the diff, its stat and the commit list outside the checkout, where the agent reads
    them."""
    inputs = checkout.inputs_path
    span = [checkout.merge_base, checkout.head_sha]
    stat = _git_in(
        run=run, checkout=checkout, arguments=["diff", *SAFE_DIFF_OPTIONS, "--stat", *span]
    )
    commits = _git_in(
        run=run,
        checkout=checkout,
        arguments=["log", "--no-color", "--format=%h %an%n%B", f"{span[0]}..{span[1]}"],
    )
    (inputs / DIFF_FILE_NAME).write_text(diff, encoding="utf-8")
    (inputs / STAT_FILE_NAME).write_text(stat, encoding="utf-8")
    (inputs / COMMITS_FILE_NAME).write_text(commits, encoding="utf-8")


def commentable_lines(*, diff: str) -> CommentableLines:
    """New-side line numbers per file that a review comment may anchor to."""
    lines: CommentableLines = {}
    current_path = ""
    hunk_pattern = re.compile(DIFF_HUNK_PATTERN)
    for text in diff.splitlines():
        if text.startswith(DIFF_NEW_FILE_PREFIX):
            current_path = text[len(DIFF_NEW_FILE_PREFIX) :]
            continue
        matched = hunk_pattern.match(text)
        if matched and current_path:
            start = int(matched.group(1))
            length = int(matched.group(2)) if matched.group(2) is not None else 1
            lines.setdefault(current_path, set()).update(range(start, start + length))
    return lines
