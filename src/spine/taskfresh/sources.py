"""Where taskfresh reads facts: the worktree registry and GitHub (through `gh`).

The registry is `~/dev/.worktree-notes.json`, written by the `wt` shell function: a map from
worktree path to `{branch, pr, note, created_at}`. GitHub is asked with the same `gh` binary
and subprocess helper that `spine facts` uses, injected as a runner so tests never call it.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from ..constants import GITHUB_CLI_PATH, TICKET_KEY_PATTERN
from ..facts.observe import _run

# Constants local to this unit; listed for the lead to move into constants.py.
WORKTREE_NOTES_ENV_VAR = "SPINE_WORKTREE_NOTES"
DEFAULT_WORKTREE_NOTES_PATH = "~/dev/.worktree-notes.json"
GH_PR_JSON_FIELDS = "number,state,url,title,mergedAt"
PR_STATE_OPEN = "OPEN"
PR_STATE_MERGED = "MERGED"
PR_STATE_CLOSED = "CLOSED"
URL_PREFIXES = ("https://", "http://")
GIT_DIR_NAME = ".git"
# A Linear branch name such as `chris/cop-212-title` carries the key in lower case at the start
# of a path segment. Anywhere else a lower-case `word-123` is too often not a ticket.
LOWER_CASE_BRANCH_TICKET_PATTERN = re.compile(r"(?:^|/)([a-z]{2,6})-(\d+)(?=$|[-/_.])")
PR_NUMBER_PATTERN = re.compile(r"(?:/pull/|#|^)(\d+)/?\s*$")
# Prefixes that look like a ticket key (`UTF-8`, `SHA-256`, `ISO-8601`) but name a standard.
NOT_TICKET_PREFIXES = frozenset(
    {"AES", "CVE", "GPT", "HTTP", "IEEE", "ISO", "MD", "PEP", "RFC", "RSA", "SHA", "SSL", "TLS", "UTF"}
)


class GhRunner(Protocol):
    """Runs `gh <arguments>` in `cwd`; returns stdout, or None when gh is missing or fails."""

    def __call__(self, *, arguments: Sequence[str], cwd: Path | None) -> str | None: ...


def default_gh_runner(*, arguments: Sequence[str], cwd: Path | None) -> str | None:
    """The real `gh`, through the helper `spine facts` already uses."""
    return _run(command=(GITHUB_CLI_PATH, *arguments), cwd=cwd)


class GitHubLookupError(RuntimeError):
    """gh was missing, failed, or printed something that is not the expected JSON."""


@dataclass(frozen=True, slots=True)
class WorktreeEntry:
    """One row of the worktree registry."""

    path: str
    branch: str
    pr_number: int | None


@dataclass(frozen=True, slots=True)
class PullRequest:
    """The fields of one pull request that taskfresh reads."""

    number: int
    state: str
    url: str
    title: str
    merged_at: str

    @property
    def is_merged(self) -> bool:
        return self.state == PR_STATE_MERGED or bool(self.merged_at)

    @property
    def is_open(self) -> bool:
        return self.state == PR_STATE_OPEN

    @property
    def label(self) -> str:
        return f"#{self.number}"


def worktree_notes_path() -> Path:
    """The registry file: `$SPINE_WORKTREE_NOTES`, else ~/dev/.worktree-notes.json."""
    override = os.environ.get(WORKTREE_NOTES_ENV_VAR)
    return Path(override or DEFAULT_WORKTREE_NOTES_PATH).expanduser()


def normalize_path(*, value: str) -> str:
    """A path string comparable with another: `~` expanded, no trailing slash, no `..`."""
    if not value:
        return ""
    return os.path.normpath(os.path.expanduser(value))


def load_worktree_registry(*, path: Path) -> tuple[tuple[WorktreeEntry, ...], str | None]:
    """Every registry row, and a one-line problem when the file is missing or unreadable."""
    if not path.is_file():
        return (), f"worktree registry {path} not found"
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as failure:
        return (), f"worktree registry {path} unreadable: {failure}"
    if not isinstance(loaded, dict):
        return (), f"worktree registry {path} is not a JSON object"
    entries: list[WorktreeEntry] = []
    for worktree_path, row in loaded.items():
        if not isinstance(row, dict):
            continue
        raw_pr = row.get("pr")
        entries.append(
            WorktreeEntry(
                path=normalize_path(value=str(worktree_path)),
                branch=str(row.get("branch") or "").strip(),
                pr_number=pr_number_from_value(value=str(raw_pr)) if raw_pr else None,
            )
        )
    return tuple(entries), None


def pr_number_from_value(*, value: str) -> int | None:
    """`https://github.com/o/r/pull/12`, `#12` or `12` -> 12; None for anything else."""
    match = PR_NUMBER_PATTERN.search(value.strip())
    return int(match.group(1)) if match is not None else None


def is_pull_request_url(*, value: str) -> bool:
    return value.startswith(URL_PREFIXES) and pr_number_from_value(value=value) is not None


def _first_ticket(*, pattern: str | re.Pattern[str], text: str) -> str:
    """The first `PREFIX-123` match whose prefix is not a standard's name, upper-cased."""
    for match in re.finditer(pattern, text):
        prefix = match.group(1).upper()
        if prefix not in NOT_TICKET_PREFIXES:
            number = match.group(0).rsplit("-", 1)[1]
            return f"{prefix}-{number}"
    return ""


def ticket_from_title(*, title: str) -> str:
    """The first ticket key such as `COP-212` in a pull request title, or ""."""
    return _first_ticket(pattern=TICKET_KEY_PATTERN, text=title)


def ticket_from_branch(*, branch: str) -> str:
    """The first ticket key in a branch name, upper-cased, or ""."""
    return _first_ticket(pattern=TICKET_KEY_PATTERN, text=branch) or _first_ticket(
        pattern=LOWER_CASE_BRANCH_TICKET_PATTERN, text=branch
    )


def parse_stamp(*, value: str) -> datetime | None:
    """A timestamp (task or GitHub, `Z` allowed) as an aware datetime; naive reads as local."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.astimezone()


def gh_directory(*, worktree: str) -> Path | None:
    """Where to run `gh` for a worktree: the worktree itself, or, once it has been removed,
    the checkout it was cut from (`~/dev/<repo>` for `~/dev/<repo>-<branch>`)."""
    if not worktree:
        return None
    path = Path(normalize_path(value=worktree))
    if path.is_dir():
        return path
    parent = path.parent
    if not parent.is_dir():
        return None
    candidates = [
        sibling
        for sibling in parent.iterdir()
        if path.name.startswith(f"{sibling.name}-")
        and sibling.is_dir()
        and (sibling / GIT_DIR_NAME).exists()
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda sibling: len(sibling.name))


def _pull_request_from_entry(*, entry: object) -> PullRequest | None:
    if not isinstance(entry, dict):
        return None
    number = entry.get("number")
    if not isinstance(number, int):
        return None
    return PullRequest(
        number=number,
        state=str(entry.get("state") or "").upper(),
        url=str(entry.get("url") or ""),
        title=str(entry.get("title") or ""),
        merged_at=str(entry.get("mergedAt") or ""),
    )


def _parse_json(*, output: str | None, what: str) -> object:
    if output is None:
        raise GitHubLookupError(f"gh failed or is missing ({what})")
    try:
        return json.loads(output)
    except json.JSONDecodeError as failure:
        raise GitHubLookupError(f"gh printed something that is not JSON ({what})") from failure


def pull_requests_for_branch(
    *, branch: str, cwd: Path, runner: GhRunner
) -> tuple[PullRequest, ...]:
    """Every pull request, in any state, whose head is `branch`, asked from `cwd`."""
    what = f"pr list --head {branch}"
    listed = _parse_json(
        output=runner(
            arguments=(
                "pr",
                "list",
                "--head",
                branch,
                "--state",
                "all",
                "--json",
                GH_PR_JSON_FIELDS,
            ),
            cwd=cwd,
        ),
        what=what,
    )
    if not isinstance(listed, list):
        raise GitHubLookupError(f"gh did not print a list ({what})")
    found = (_pull_request_from_entry(entry=entry) for entry in listed)
    return tuple(pull_request for pull_request in found if pull_request is not None)


def pull_request_by_url(*, url: str, runner: GhRunner) -> PullRequest:
    """One pull request by its URL; works from any directory."""
    what = f"pr view {url}"
    viewed = _parse_json(
        output=runner(arguments=("pr", "view", url, "--json", GH_PR_JSON_FIELDS), cwd=None),
        what=what,
    )
    pull_request = _pull_request_from_entry(entry=viewed)
    if pull_request is None:
        raise GitHubLookupError(f"gh printed no pull request number ({what})")
    return pull_request
