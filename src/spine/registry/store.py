"""Reads and writes the TOML file that says which projects exist."""

from __future__ import annotations

import fcntl
import os
import sys
import tomllib
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path

from ..constants import (
    REGISTRY_BARE_KEY_EXTRA_CHARS,
    REGISTRY_KEY_AREA,
    REGISTRY_KEY_AUTHORS,
    REGISTRY_KEY_BRANCH_PREFIXES,
    REGISTRY_KEY_CODE_PATH_GLOBS,
    REGISTRY_KEY_DOCS_DIR,
    REGISTRY_KEY_LINEAR_PROJECT,
    REGISTRY_KEY_MUST_READ,
    REGISTRY_KEY_NAME,
    REGISTRY_KEY_PATH_GLOBS,
    REGISTRY_KEY_PLAN_DOC,
    REGISTRY_KEY_PRIORITY,
    REGISTRY_KEY_REPOS,
    REGISTRY_KEY_TARGET,
    REGISTRY_KEY_TICKET_PREFIXES,
    REGISTRY_KEY_TITLE_TERMS,
    REGISTRY_LOCK_SUFFIX,
    REGISTRY_PROJECTS_TABLE,
    REGISTRY_TEMP_SUFFIX,
)
from ..model import Project
from ..paths import registry_path


class RegistryError(Exception):
    """Raised when the registry file exists but cannot be read as project definitions."""


class TomlProjectRegistry:
    """Project definitions backed by registry.toml, one table per project."""

    def __init__(self, *, path: Path | None = None) -> None:
        self._path = path

    @property
    def path(self) -> Path:
        """Resolved lazily so an environment override set after construction still applies."""
        return self._path if self._path is not None else registry_path()

    def all_projects(self) -> tuple[Project, ...]:
        return _projects_in(tables=self._read_project_tables(path=self.path))

    def get(self, slug: str) -> Project | None:
        for project in self.all_projects():
            if project.slug == slug:
                return project
        return None

    def add_project(self, *, project: Project) -> None:
        """Insert the project, replacing any existing definition with the same slug."""
        with self._writing() as path:
            known = _projects_in(tables=self._read_project_tables(path=path))
            kept = [other for other in known if other.slug != project.slug]
            self._write_projects(path=path, projects=(*kept, project))

    def update_project(
        self, *, slug: str, change: Callable[[Project], Project]
    ) -> Project | None:
        """Apply `change` to the project as it stands under the lock and write it back. None,
        with nothing written, when the project is not registered by then."""
        with self._writing() as path:
            known = _projects_in(tables=self._read_project_tables(path=path))
            current = next((project for project in known if project.slug == slug), None)
            if current is None:
                return None
            changed = change(current)
            kept = [project for project in known if project.slug != slug]
            self._write_projects(path=path, projects=(*kept, changed))
            return changed

    def remove_project(self, *, slug: str) -> bool:
        """Drop the project. Returns False when the slug was not registered."""
        with self._writing() as path:
            known = _projects_in(tables=self._read_project_tables(path=path))
            kept = tuple(project for project in known if project.slug != slug)
            if len(kept) == len(known):
                return False
            self._write_projects(path=path, projects=kept)
            return True

    @contextmanager
    def _writing(self) -> Iterator[Path]:
        """Hold the registry for one read-then-write, so two processes changing different
        projects at once both keep their change. The lock goes when its process does.

        Yields the path resolved once: the lock, the read and the replace all use it, so a
        writer through a link and one on the real file share a lock, and a link moved meanwhile
        cannot send the write to a file the lock does not cover."""
        path = self.path.resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.with_name(path.name + REGISTRY_LOCK_SUFFIX).open("w") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield path

    def _read_project_tables(self, *, path: Path) -> Mapping[str, object]:
        if not path.is_file():
            return {}
        try:
            with path.open("rb") as handle:
                document = tomllib.load(handle)
        except tomllib.TOMLDecodeError as error:
            raise RegistryError(f"{path} is not valid TOML: {error}") from error
        except OSError as error:
            raise RegistryError(f"{path} could not be read: {error}") from error
        tables = document.get(REGISTRY_PROJECTS_TABLE, {})
        if not isinstance(tables, Mapping):
            raise RegistryError(f"{path}: [{REGISTRY_PROJECTS_TABLE}] must be a table")
        return tables

    def _write_projects(self, *, path: Path, projects: Sequence[Project]) -> None:
        """Replace the file at `path`, already resolved, so a registry reached through a link
        stays a link."""
        ordered = sorted(projects, key=lambda project: project.slug)
        body = "".join(_render_project(project=project) for project in ordered)
        # Written beside the file and moved over it: a reader sees the old file or the new one.
        temp = path.with_name(path.name + REGISTRY_TEMP_SUFFIX)
        temp.write_text(body, encoding="utf-8")
        os.replace(temp, path)


def _projects_in(*, tables: Mapping[str, object]) -> tuple[Project, ...]:
    projects = [_project_from_table(slug=slug, table=table) for slug, table in tables.items()]
    return tuple(sorted(projects, key=lambda project: project.slug))


def _project_from_table(*, slug: str, table: object) -> Project:
    if not isinstance(table, Mapping):
        raise RegistryError(f"project {slug!r} must be a table")
    docs_dir = _required_string(slug=slug, table=table, key=REGISTRY_KEY_DOCS_DIR)
    return Project(
        slug=slug,
        name=_required_string(slug=slug, table=table, key=REGISTRY_KEY_NAME),
        docs_dir=Path(docs_dir).expanduser(),
        repos=_string_tuple(slug=slug, table=table, key=REGISTRY_KEY_REPOS),
        path_globs=_string_tuple(slug=slug, table=table, key=REGISTRY_KEY_PATH_GLOBS),
        branch_prefixes=_string_tuple(slug=slug, table=table, key=REGISTRY_KEY_BRANCH_PREFIXES),
        ticket_prefixes=_string_tuple(slug=slug, table=table, key=REGISTRY_KEY_TICKET_PREFIXES),
        title_terms=_string_tuple(slug=slug, table=table, key=REGISTRY_KEY_TITLE_TERMS),
        code_path_globs=_string_tuple(
            slug=slug, table=table, key=REGISTRY_KEY_CODE_PATH_GLOBS
        ),
        authors=_string_tuple(slug=slug, table=table, key=REGISTRY_KEY_AUTHORS),
        linear_project=_optional_string(slug=slug, table=table, key=REGISTRY_KEY_LINEAR_PROJECT),
        must_read=_lenient_string_tuple(slug=slug, table=table, key=REGISTRY_KEY_MUST_READ),
        area=_optional_string(slug=slug, table=table, key=REGISTRY_KEY_AREA),
        priority=_optional_string(slug=slug, table=table, key=REGISTRY_KEY_PRIORITY),
        target=_optional_string(slug=slug, table=table, key=REGISTRY_KEY_TARGET),
        plan_doc=_optional_string(slug=slug, table=table, key=REGISTRY_KEY_PLAN_DOC),
    )


def _lenient_string_tuple(
    *, slug: str, table: Mapping[str, object], key: str
) -> tuple[str, ...]:
    """Like `_string_tuple`, but a malformed value counts as empty and says so on stderr."""
    try:
        return _string_tuple(slug=slug, table=table, key=key)
    except RegistryError as error:
        print(f"spine: {error}; treating it as empty", file=sys.stderr)
        return ()


def _required_string(*, slug: str, table: Mapping[str, object], key: str) -> str:
    value = _optional_string(slug=slug, table=table, key=key)
    if value is None:
        raise RegistryError(f"project {slug!r} is missing required key {key!r}")
    return value


def _optional_string(*, slug: str, table: Mapping[str, object], key: str) -> str | None:
    value = table.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise RegistryError(f"project {slug!r}: {key!r} must be a string")
    return value


def _string_tuple(*, slug: str, table: Mapping[str, object], key: str) -> tuple[str, ...]:
    value = table.get(key)
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise RegistryError(f"project {slug!r}: {key!r} must be a list of strings")
    return tuple(value)


def _render_project(*, project: Project) -> str:
    lines = [
        f"[{REGISTRY_PROJECTS_TABLE}.{_render_key(key=project.slug)}]",
        f"{REGISTRY_KEY_NAME} = {_render_string(value=project.name)}",
        f"{REGISTRY_KEY_DOCS_DIR} = {_render_string(value=str(project.docs_dir))}",
        f"{REGISTRY_KEY_REPOS} = {_render_array(values=project.repos)}",
        f"{REGISTRY_KEY_PATH_GLOBS} = {_render_array(values=project.path_globs)}",
        f"{REGISTRY_KEY_BRANCH_PREFIXES} = {_render_array(values=project.branch_prefixes)}",
        f"{REGISTRY_KEY_TICKET_PREFIXES} = {_render_array(values=project.ticket_prefixes)}",
    ]
    if project.title_terms:
        lines.append(f"{REGISTRY_KEY_TITLE_TERMS} = {_render_array(values=project.title_terms)}")
    if project.code_path_globs:
        lines.append(
            f"{REGISTRY_KEY_CODE_PATH_GLOBS} = {_render_array(values=project.code_path_globs)}"
        )
    if project.authors:
        lines.append(f"{REGISTRY_KEY_AUTHORS} = {_render_array(values=project.authors)}")
    if project.linear_project is not None:
        lines.append(
            f"{REGISTRY_KEY_LINEAR_PROJECT} = {_render_string(value=project.linear_project)}"
        )
    if project.must_read:
        lines.append(f"{REGISTRY_KEY_MUST_READ} = {_render_array(values=project.must_read)}")
    for key, value in (
        (REGISTRY_KEY_AREA, project.area),
        (REGISTRY_KEY_PRIORITY, project.priority),
        (REGISTRY_KEY_TARGET, project.target),
        (REGISTRY_KEY_PLAN_DOC, project.plan_doc),
    ):
        if value is not None:
            lines.append(f"{key} = {_render_string(value=value)}")
    return "\n".join(lines) + "\n\n"


def _render_key(*, key: str) -> str:
    """Quote a table key unless every character is legal in a TOML bare key."""
    is_bare = bool(key) and all(
        char.isalnum() or char in REGISTRY_BARE_KEY_EXTRA_CHARS for char in key
    )
    return key if is_bare else _render_string(value=key)


def _render_string(*, value: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def _render_array(*, values: Sequence[str]) -> str:
    return "[" + ", ".join(_render_string(value=value) for value in values) + "]"
