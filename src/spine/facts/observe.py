"""Reads commits and pull requests from what already exists."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import sys
from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass, field
from fnmatch import fnmatch
from functools import lru_cache
from pathlib import Path

from .. import relevance as relevance_module
from ..classify.client import ModelUnavailableError
from ..constants import (
    CACHED_PULL_REQUEST_QUERIES,
    FACTS_AUTHOR_PR_LIMIT,
    FACTS_COMMIT_LIMIT,
    FACTS_MAIN_LINE_BRANCHES,
    FACTS_PR_LIMIT,
    GIT_FIELD_SEPARATOR,
    GIT_LOG_FORMAT,
    GITHUB_CLI_PATH,
    SUBPROCESS_TIMEOUT_SECONDS,
)
from ..model import Project
from ..paths import spine_home
from ..relevance import CatalogEntry, RelevanceJudge
from .model import Fact, FactKind, PullRequestState

COMMIT_FIELD_COUNT = 4
PR_JSON_FIELDS = "number,title,body,author,state,createdAt,mergedAt,url,headRefName,files"
HEAD_REF_FIELD = "headRefName"
MERGED_AT_FIELD = "mergedAt"
FILES_FIELD = "files"
FILE_PATH_KEY = "path"
TITLE_FIELD = "title"
BODY_FIELD = "body"
NUMBER_FIELD = "number"
PATHSPEC_SEPARATOR = "--"

PR_RELEVANCE_DB_FILE_NAME = "pr_relevance.sqlite3"
PR_RELEVANCE_DB_BUSY_TIMEOUT_SECONDS = 5.0
# Model calls one sweep of one project may spend; the rest wait for the next sweep.
PR_RELEVANCE_JUDGE_CALLS_PER_SWEEP = 30
# How much of a pull request's description the model reads.
PR_RELEVANCE_BODY_MAX_CHARACTERS = 2000
PR_RELEVANCE_SLUG_SEPARATOR = ","
PR_RELEVANCE_ENTRY_DOC_GLOB = "*.md"
CREATE_RELEVANCE_TABLE_SQL = (
    "CREATE TABLE IF NOT EXISTS pr_relevance ("
    + "cache_key TEXT PRIMARY KEY, "
    + "chosen_slugs TEXT NOT NULL)"
)
SELECT_RELEVANCE_SQL = "SELECT chosen_slugs FROM pr_relevance WHERE cache_key = ?"
UPSERT_RELEVANCE_SQL = (
    "INSERT INTO pr_relevance (cache_key, chosen_slugs) VALUES (?, ?) "
    + "ON CONFLICT(cache_key) DO UPDATE SET chosen_slugs = excluded.chosen_slugs"
)


def _run(*, command: tuple[str, ...], cwd: Path | None = None) -> str | None:
    try:
        finished = subprocess.run(
            command,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=SUBPROCESS_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return finished.stdout if finished.returncode == 0 else None


def _commit_fact(*, line: str, project_slug: str) -> Fact | None:
    parts = line.split(GIT_FIELD_SEPARATOR)
    if len(parts) != COMMIT_FIELD_COUNT:
        return None
    sha, author, occurred_at, subject = parts
    return Fact(
        fact_id=f"{project_slug}:commit:{sha}",
        project_slug=project_slug,
        kind=FactKind.COMMIT,
        reference=sha[:12],
        title=subject,
        author=author,
        occurred_at=occurred_at,
    )


def observe_commits(*, project: Project, repo_dir: Path, branch: str) -> tuple[Fact, ...]:
    """Recent commits touching the project's declared paths.

    A project that declares none gets nothing: every commit on the branch is the
    wrong answer in a repository that holds several projects.
    """
    if not project.code_path_globs:
        return ()
    output = _run(
        command=(
            "git",
            "log",
            branch,
            f"--pretty=format:{GIT_LOG_FORMAT}",
            f"--max-count={FACTS_COMMIT_LIMIT}",
            PATHSPEC_SEPARATOR,
            *project.code_path_globs,
        ),
        cwd=repo_dir,
    )
    if output is None:
        return ()
    found = (
        _commit_fact(line=line, project_slug=project.slug)
        for line in output.splitlines()
        if line.strip()
    )
    return tuple(fact for fact in found if fact is not None)


def _pr_state(*, entry: dict) -> PullRequestState:
    if entry.get(MERGED_AT_FIELD):
        return PullRequestState.MERGED
    return PullRequestState(str(entry.get("state", "open")).lower())


def _pr_fact(*, entry: dict, project_slug: str) -> Fact | None:
    number = entry.get("number")
    if number is None:
        return None
    author = entry.get("author") or {}
    return Fact(
        fact_id=f"{project_slug}:pr:{number}",
        project_slug=project_slug,
        kind=FactKind.PULL_REQUEST,
        reference=f"#{number}",
        title=str(entry.get("title", "")),
        author=str(author.get("login", "")),
        occurred_at=str(entry.get(MERGED_AT_FIELD) or entry.get("createdAt", "")),
        state=str(_pr_state(entry=entry)),
        url=str(entry.get("url", "")),
    )


def get_changed_paths_from_entry(*, entry: dict) -> tuple[str, ...]:
    """The repository-relative paths a pull request changed."""
    listed = entry.get(FILES_FIELD)
    if not isinstance(listed, list):
        return ()
    return tuple(
        str(changed[FILE_PATH_KEY])
        for changed in listed
        if isinstance(changed, dict) and FILE_PATH_KEY in changed
    )


def check_touches_code_paths(*, entry: dict, globs: tuple[str, ...]) -> bool:
    """Whether the pull request changed a file the project claims as its own."""
    return any(
        fnmatch(path, glob) for path in get_changed_paths_from_entry(entry=entry) for glob in globs
    )


def pr_relevance_db_path() -> Path:
    """Where model verdicts on pull requests are kept between sweeps."""
    return spine_home() / PR_RELEVANCE_DB_FILE_NAME


class PullRequestRelevanceCache:
    """Model verdicts keyed by pull request, title and candidate set.

    The hourly refresh sees the same pull requests again and again; a verdict only goes
    stale when the title or the set of projects it was chosen from changes.
    """

    def __init__(self, *, db_path: Path | None = None) -> None:
        self._db_path = db_path if db_path is not None else pr_relevance_db_path()

    def _connect(self) -> sqlite3.Connection:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self._db_path, timeout=PR_RELEVANCE_DB_BUSY_TIMEOUT_SECONDS)
        connection.execute(CREATE_RELEVANCE_TABLE_SQL)
        return connection

    def get(self, *, key: str) -> frozenset[str] | None:
        """The slugs chosen for this key, or None when it was never answered or is unreadable."""
        try:
            with closing(self._connect()) as connection:
                row = connection.execute(SELECT_RELEVANCE_SQL, (key,)).fetchone()
        except (sqlite3.Error, OSError) as error:
            _warn_cache_problem(error=error)
            return None
        if row is None:
            return None
        return frozenset(slug for slug in str(row[0]).split(PR_RELEVANCE_SLUG_SEPARATOR) if slug)

    def put(self, *, key: str, chosen: frozenset[str]) -> None:
        """Remember a verdict; an empty set records the answer "none". A write failure is skipped."""
        try:
            with closing(self._connect()) as connection, connection:
                connection.execute(
                    UPSERT_RELEVANCE_SQL,
                    (key, PR_RELEVANCE_SLUG_SEPARATOR.join(sorted(chosen))),
                )
        except (sqlite3.Error, OSError) as error:
            _warn_cache_problem(error=error)


def _warn_cache_problem(*, error: Exception) -> None:
    """A cache problem costs a repeated question, never a project's refresh."""
    print(
        f"spine: pull request relevance cache unavailable ({error}); asking without it",
        file=sys.stderr,
    )


@dataclass(slots=True)
class RelevanceSweep:
    """What one sweep shares while it asks the model about pull requests.

    `candidates` are the projects a pull request may be assigned to by the model: those
    with no declared code paths, since a project with code paths is decided by its files.
    """

    repo: str
    candidates: tuple[Project, ...]
    cache: PullRequestRelevanceCache
    judge: RelevanceJudge
    calls_left: int = PR_RELEVANCE_JUDGE_CALLS_PER_SWEEP
    catalog: tuple[CatalogEntry, ...] = field(default=())

    def __post_init__(self) -> None:
        if not self.catalog:
            self.catalog = tuple(
                _catalog_entry_for_project(project=project) for project in self.candidates
            )


def _catalog_entry_for_project(*, project: Project) -> CatalogEntry:
    return CatalogEntry(
        key=project.slug,
        project_name=project.name,
        title=project.name,
        brief=get_brief_for_project(project=project),
    )


def get_brief_for_project(*, project: Project) -> str:
    """The project's own one-line account of itself, from its entry document, else its name."""
    from ..docs.briefs import get_fallback_brief_from_body
    from ..docs.loader import check_is_entry_point_filename

    docs_dir = project.docs_dir
    if not docs_dir.is_dir():
        return project.name
    entry_docs = sorted(
        path
        for path in docs_dir.glob(PR_RELEVANCE_ENTRY_DOC_GLOB)
        if check_is_entry_point_filename(stem=path.stem.lower())
    )
    for path in entry_docs:
        try:
            body = path.read_text(encoding="utf-8")
        except OSError:
            continue
        brief = get_fallback_brief_from_body(body=body)
        if brief:
            return brief
    return project.name


def get_relevance_cache_key(*, repo: str, entry: dict, candidates: Sequence[Project]) -> str | None:
    """repo#number, the title's hash and the sorted candidate slugs; None without a number."""
    number = entry.get(NUMBER_FIELD)
    if number is None:
        return None
    title_hash = hashlib.sha256(str(entry.get(TITLE_FIELD, "")).encode("utf-8")).hexdigest()
    slugs = PR_RELEVANCE_SLUG_SEPARATOR.join(sorted(project.slug for project in candidates))
    return f"{repo}#{number}:{title_hash}:{slugs}"


def projects_for_entry(*, entry: dict, sweep: RelevanceSweep) -> frozenset[str]:
    """The candidate slugs the model says this pull request is work on.

    One call covers every candidate. A failed call, or one past the sweep's budget, answers
    "none" without caching, so the next sweep asks again; a failure also ends asking for
    the rest of this sweep, since the next call would most likely fail the same way.
    """
    if not sweep.candidates:
        return frozenset()
    key = get_relevance_cache_key(repo=sweep.repo, entry=entry, candidates=sweep.candidates)
    if key is not None:
        cached = sweep.cache.get(key=key)
        if cached is not None:
            return cached
    if sweep.calls_left <= 0:
        return frozenset()
    sweep.calls_left -= 1
    try:
        answered = sweep.judge.projects_for_change(
            title=str(entry.get(TITLE_FIELD, "")),
            body=str(entry.get(BODY_FIELD) or "")[:PR_RELEVANCE_BODY_MAX_CHARACTERS],
            paths=get_changed_paths_from_entry(entry=entry),
            projects=sweep.catalog,
        )
    except ModelUnavailableError:
        sweep.calls_left = 0
        return frozenset()
    known = {project.slug for project in sweep.candidates}
    chosen = frozenset(slug for slug in answered if slug in known)
    if key is not None:
        sweep.cache.put(key=key, chosen=chosen)
    return chosen


def get_candidates_for_project(*, project: Project) -> tuple[Project, ...]:
    """Registered projects on the same repository that the model may assign a change to.

    A project with declared code paths is left out: its files decide for it. An unreadable
    registry yields no candidates, so the sweep proposes nothing rather than asking about a
    partial set whose verdicts would then be cached.
    """
    from ..registry import RegistryError, load_registry

    try:
        registered = load_registry().all_projects()
    except RegistryError:
        return ()
    repo = project.repos[0] if project.repos else None
    by_slug: dict[str, Project] = {
        known.slug: known
        for known in registered
        if repo is not None and repo in known.repos and not known.code_path_globs
    }
    if not project.code_path_globs:
        by_slug.setdefault(project.slug, project)
    return tuple(by_slug[slug] for slug in sorted(by_slug))


def new_relevance_sweep(*, project: Project) -> RelevanceSweep:
    """A sweep for one project, with the judge looked up now so tests can replace it."""
    return RelevanceSweep(
        repo=project.repos[0] if project.repos else "",
        candidates=get_candidates_for_project(project=project),
        cache=PullRequestRelevanceCache(),
        judge=relevance_module.default_judge(),
    )


def is_relevant(*, entry: dict, project: Project, sweep: RelevanceSweep | None = None) -> bool:
    """Whether a pull request plausibly belongs to this project.

    One repository holds several projects, so every merged pull request would
    otherwise read as undocumented work on all of them. Hard evidence decides first and
    never asks the model: a pull request from the main line into a deploy branch is a
    release train that touches every project's files, so it belongs to none; a branch
    prefix claims it; a project that declares its code paths is judged on those alone.
    Otherwise a model reads the change against every candidate project and may answer
    none. A shared title word is not evidence, so the registry's `title_terms` field is
    still read but no longer used here.
    """
    head = str(entry.get(HEAD_REF_FIELD, ""))
    if head in FACTS_MAIN_LINE_BRANCHES:
        return False
    if any(head.startswith(prefix) for prefix in project.branch_prefixes):
        return True
    if project.code_path_globs:
        return check_touches_code_paths(entry=entry, globs=project.code_path_globs)
    active = sweep if sweep is not None else new_relevance_sweep(project=project)
    return project.slug in projects_for_entry(entry=entry, sweep=active)


def _listed_pull_requests(*, command: tuple[str, ...]) -> tuple[dict, ...]:
    output = _run(command=command)
    if output is None:
        return ()
    try:
        listed = json.loads(output)
    except json.JSONDecodeError:
        return ()
    return tuple(entry for entry in listed if isinstance(entry, dict))


def _list_command(*, repo: str, limit: int, author: str | None) -> tuple[str, ...]:
    author_arguments = ("--author", author) if author is not None else ()
    return (
        GITHUB_CLI_PATH,
        "pr",
        "list",
        "--repo",
        repo,
        "--state",
        "all",
        "--limit",
        str(limit),
        *author_arguments,
        "--json",
        PR_JSON_FIELDS,
    )


@lru_cache(maxsize=CACHED_PULL_REQUEST_QUERIES)
def _cached_pull_requests(*, repo: str, limit: int, author: str | None) -> tuple[dict, ...]:
    """One repository query, shared by every project that asks for it in this process.

    Several projects read the same repository on one sweep, and the query is the slow
    part. The cache lives for the process, so a sweep never asks twice and the next
    sweep starts empty.
    """
    return _listed_pull_requests(command=_list_command(repo=repo, limit=limit, author=author))


def get_entries_for_project(*, project: Project) -> tuple[dict, ...]:
    """Every pull request worth considering for this project, newest query first.

    Asking per author reaches weeks back for the handful of people whose work these
    documents track; the unfiltered query returns whatever was opened most recently,
    which in a busy repository is almost entirely still open.
    """
    repo = project.repos[0]
    if not project.authors:
        return _cached_pull_requests(repo=repo, limit=FACTS_PR_LIMIT, author=None)
    by_number: dict[object, dict] = {}
    for author in project.authors:
        for entry in _cached_pull_requests(
            repo=repo, limit=FACTS_AUTHOR_PR_LIMIT, author=author
        ):
            by_number.setdefault(entry.get("number"), entry)
    return tuple(by_number.values())


def observe_pull_requests(*, project: Project) -> tuple[Fact, ...]:
    """Recent pull requests for the project's first repository."""
    if not project.repos:
        return ()
    sweep: RelevanceSweep | None = None
    found: list[Fact | None] = []
    for entry in get_entries_for_project(project=project):
        if sweep is None and not project.code_path_globs:
            sweep = new_relevance_sweep(project=project)
        if is_relevant(entry=entry, project=project, sweep=sweep):
            found.append(_pr_fact(entry=entry, project_slug=project.slug))
    return tuple(fact for fact in found if fact is not None)
