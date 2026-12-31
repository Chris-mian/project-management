"""Task files on disk, and which task each session is working.

Task files live in the tasks dir, one `<id>.md` each. Every write takes a `mkdir` lock in
that dir, stamps `updated_at`, writes the file atomically, then commits it (see sync.py).
"""

from __future__ import annotations

import os
import socket
import sqlite3
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager, suppress
from pathlib import Path

from .. import paths as spine_paths
from ..constants import (
    DEFAULT_TASK_PREFIX,
    SPINE_TASK_PREFIX_ENV_VAR,
    TASK_CLOSED_STEPS,
    TASK_FIELD_CREATED_AT,
    TASK_FIELD_ID,
    TASK_FIELD_UPDATED_AT,
    TASK_FILE_SUFFIX,
    TASK_LOCK_DIR_NAME,
    TASK_LOCK_POLL_SECONDS,
    TASK_LOCK_STALE_SECONDS,
    TASK_LOCK_TIMEOUT_SECONDS,
    TASK_MAX_TITLE_CHARS,
    TASK_NON_TASK_FILE_PREFIX,
    TASK_SECTION_REQUEST,
    TASK_SESSIONS_DB_BUSY_TIMEOUT_SECONDS,
    TASK_STEP_SAVED,
    TASK_UNSET,
)
from .model import (
    InvalidTaskValueError,
    Task,
    TaskParseError,
    clean_value,
    new_task,
    now_stamp,
    parse_task,
    render_task,
    split_task_id,
)
from .sync import SyncResult, sync, wait_while_in_progress

GIT_DIR_NAME = ".git"
LAST_TASK_ID_FILE_PREFIX = "spine-last-task-id-"
READ_ONLY_FIELDS = frozenset({TASK_FIELD_ID, TASK_FIELD_CREATED_AT, TASK_FIELD_UPDATED_AT})
# Set by `add`'s own arguments, so `extra` may not set them too.
ADD_ARGUMENT_FIELDS = frozenset({"title", "kind", "size", "step", "goal", "source"})
TEMP_FILE_PREFIX = "."
TEMP_FILE_SUFFIX = ".tmp"


class TaskNotFoundError(KeyError):
    """No task file with that id."""

    def __init__(self, *, task_id: str) -> None:
        self.task_id = task_id
        super().__init__(task_id)

    def __str__(self) -> str:
        return f"no task {self.task_id!r}"


class TaskLockTimeoutError(TimeoutError):
    """Another writer held the tasks dir lock for longer than TASK_LOCK_TIMEOUT_SECONDS."""


def task_prefix() -> str:
    """The id prefix this machine mints: `$SPINE_TASK_PREFIX`, else `T`."""
    return os.environ.get(SPINE_TASK_PREFIX_ENV_VAR) or DEFAULT_TASK_PREFIX


def machine_name() -> str:
    """Short host name, for the `owner` field (`<machine>:<session id>`)."""
    return socket.gethostname().split(".", 1)[0]


@contextmanager
def directory_lock(*, lock_dir: Path) -> Iterator[None]:
    """Hold a `mkdir` lock; break one older than TASK_LOCK_STALE_SECONDS."""
    deadline = time.monotonic() + TASK_LOCK_TIMEOUT_SECONDS
    while True:
        try:
            lock_dir.mkdir()
            break
        except FileExistsError:
            if _break_if_stale(lock_dir=lock_dir):
                continue
            if time.monotonic() > deadline:
                raise TaskLockTimeoutError(f"{lock_dir} is held by another writer") from None
            time.sleep(TASK_LOCK_POLL_SECONDS)
    try:
        yield
    finally:
        try:
            lock_dir.rmdir()
        except FileNotFoundError:
            pass


def _break_if_stale(*, lock_dir: Path) -> bool:
    try:
        age_seconds = time.time() - lock_dir.stat().st_mtime
    except FileNotFoundError:
        return True
    if age_seconds <= TASK_LOCK_STALE_SECONDS:
        return False
    try:
        lock_dir.rmdir()
    except OSError:
        pass
    return True


def _recorded_number(*, record: Path | None) -> int:
    """The number in `record`, or 0 when there is none to read."""
    try:
        return int(record.read_text(encoding="utf-8")) if record is not None else 0
    except (OSError, ValueError):
        return 0


class TaskStore:
    """Reads and writes task files. Writes commit and start a detached push."""

    def __init__(self, *, tasks_dir: Path | None = None) -> None:
        self.tasks_dir = tasks_dir if tasks_dir is not None else spine_paths.tasks_dir()
        self.last_sync: SyncResult | None = None

    # ---- paths and locking -----------------------------------------------------------------

    def path_for(self, *, task_id: str) -> Path:
        return self.tasks_dir / f"{task_id}{TASK_FILE_SUFFIX}"

    def _git_dir(self) -> Path | None:
        folder = self.tasks_dir.resolve()
        git_dirs = (parent / GIT_DIR_NAME for parent in (folder, *folder.parents))
        return next((path for path in git_dirs if path.is_dir()), None)

    def _lock(self) -> AbstractContextManager[None]:
        """The lock for one write. A running rebase, which has older task files on disk, is
        waited for first, outside the lock, so writers queued on it do not time out."""
        self.tasks_dir.mkdir(parents=True, exist_ok=True)
        git_dir = self._git_dir()
        if git_dir is not None:
            wait_while_in_progress(git_dir=git_dir)
        return directory_lock(lock_dir=self.tasks_dir / TASK_LOCK_DIR_NAME)

    def _task_files(self) -> list[Path]:
        if not self.tasks_dir.is_dir():
            return []
        return [
            path
            for path in self.tasks_dir.glob(f"*{TASK_FILE_SUFFIX}")
            if not path.name.startswith((TASK_NON_TASK_FILE_PREFIX, TEMP_FILE_PREFIX))
            and path.is_file()
        ]

    def _last_id_file(self, *, prefix: str) -> Path | None:
        """Where the last number given out is kept: in `.git`, which a rebase leaves alone.
        None outside a repo, where no rebase can hide a task file."""
        git_dir = self._git_dir()
        return git_dir / f"{LAST_TASK_ID_FILE_PREFIX}{prefix}" if git_dir else None

    def _next_id(self) -> str:
        """One above the highest number on disk or given out before. Mid-rebase, the files
        of commits not replayed yet are missing from disk. Call it holding the lock."""
        prefix = task_prefix()
        record = self._last_id_file(prefix=prefix)
        highest = _recorded_number(record=record)
        for path in self._task_files():
            parts = split_task_id(task_id=path.stem)
            if parts is not None and parts[0] == prefix:
                highest = max(highest, parts[1])
        if record is not None:
            with suppress(OSError):
                record.write_text(f"{highest + 1}\n", encoding="utf-8")
        return f"{prefix}{highest + 1}"

    # ---- reading ---------------------------------------------------------------------------

    def _read(self, *, path: Path, task_id: str) -> Task:
        task = parse_task(text=path.read_text(encoding="utf-8"), source=str(path))
        if task.task_id != task_id:
            raise TaskParseError(
                source=str(path),
                line_number=None,
                problem=f"the file is named {task_id} but its id is {task.task_id!r}",
            )
        return task

    def get(self, *, task_id: str) -> Task | None:
        """The task, None when there is no file. Raises TaskParseError on an unreadable file."""
        path = self.path_for(task_id=task_id)
        if not path.is_file():
            return None
        return self._read(path=path, task_id=task_id)

    def _require(self, *, task_id: str) -> Task:
        task = self.get(task_id=task_id)
        if task is None:
            raise TaskNotFoundError(task_id=task_id)
        return task

    def _scan(self) -> tuple[list[Task], list[TaskParseError]]:
        tasks: list[Task] = []
        problems: list[TaskParseError] = []
        for path in self._task_files():
            try:
                tasks.append(self._read(path=path, task_id=path.stem))
            except TaskParseError as problem:
                problems.append(problem)
            except (OSError, UnicodeDecodeError) as failure:
                problems.append(
                    TaskParseError(source=str(path), line_number=None, problem=str(failure))
                )
        tasks.sort(key=_id_sort_key)
        return tasks, problems

    def all(self) -> tuple[Task, ...]:
        """Every readable task, ordered by prefix then number. Unreadable files are skipped."""
        return tuple(self._scan()[0])

    def open_tasks(self) -> tuple[Task, ...]:
        """Tasks not done and not dropped, suggested ones included."""
        return tuple(task for task in self.all() if task.step not in TASK_CLOSED_STEPS)

    def problems(self) -> tuple[TaskParseError, ...]:
        """Task files that do not parse; they are left untouched."""
        return tuple(self._scan()[1])

    # ---- writing ---------------------------------------------------------------------------

    def _write_file(self, *, task: Task) -> Path:
        """Write atomically so a reader never sees half a file. Call with the lock held."""
        path = self.path_for(task_id=task.task_id)
        temporary = path.with_name(f"{TEMP_FILE_PREFIX}{path.name}{TEMP_FILE_SUFFIX}")
        temporary.write_text(render_task(task=task), encoding="utf-8")
        os.replace(temporary, path)
        return path

    def add(
        self,
        *,
        title: str,
        request: str,
        source: str,
        kind: str = TASK_UNSET,
        goal: str | None = None,
        step: str = TASK_STEP_SAVED,
        size: str = TASK_UNSET,
        wait_push_seconds: float = 0.0,
        extra: Mapping[str, str] | None = None,
        finish: Callable[[Task], Task] | None = None,
    ) -> Task:
        """Mint the next id for this machine's prefix and write a new task file.

        `extra` adds front matter keys (validated like any other) in the same write and the
        same commit, so a task never exists on disk without them. It may not set the id,
        the timestamps, or a field this method takes as an argument. A `## ` line in
        `request` is demoted to `### ` so it cannot split the file into a new section.
        `wait_push_seconds` > 0 waits that long for the push; `last_sync.pushed` says
        whether it landed.
        """
        cleaned_title = clean_value(value=title)[:TASK_MAX_TITLE_CHARS]
        if not cleaned_title:
            raise InvalidTaskValueError("a task needs a title")
        extra_fields = dict(extra or {})
        refused = (READ_ONLY_FIELDS | ADD_ARGUMENT_FIELDS).intersection(extra_fields)
        if refused:
            raise InvalidTaskValueError(f"extra cannot set {', '.join(sorted(refused))}")
        with self._lock():
            task = new_task(
                task_id=self._next_id(),
                title=cleaned_title,
                request="",
                source=source,
                kind=kind,
                size=size,
                step=step,
                goal=goal,
            ).with_section(name=TASK_SECTION_REQUEST, text=(request or title).strip())
            if extra_fields:
                task = task.with_fields(fields=dict(extra_fields))
            if finish is not None:
                # The rest of the new task (a card, a go), in the same first write.
                task = finish(task)
            path = self._write_file(task=task)
        self.last_sync = sync(
            paths=(path,),
            message=f"task {task.task_id}: add {cleaned_title}",
            wait_seconds=wait_push_seconds,
        )
        return task

    def edit(self, *, task_id: str, message: str, change: Callable[[Task], Task]) -> Task:
        """Apply `change` to the current task under the lock, stamp updated_at, write once
        and commit once. Use it to make several changes in one write."""
        with self._lock():
            task = self._require(task_id=task_id)
            changed = change(task).with_fields(fields={TASK_FIELD_UPDATED_AT: now_stamp()})
            path = self._write_file(task=changed)
        self.last_sync = sync(paths=(path,), message=f"task {task_id}: {message}", wait_seconds=0)
        return changed

    def update(self, *, task_id: str, **fields: object) -> Task:
        """Set front matter fields; None or "" clears one. id and the timestamps are fixed."""
        fixed = READ_ONLY_FIELDS.intersection(fields)
        if fixed:
            raise InvalidTaskValueError(f"cannot change {', '.join(sorted(fixed))}")
        summary = ", ".join(f"{key}={clean_value(value=value)}" for key, value in fields.items())
        return self.edit(
            task_id=task_id,
            message=f"set {summary}" if summary else "touch",
            change=lambda task: task.with_fields(fields=dict(fields)),
        )

    def set_section(self, *, task_id: str, section: str, text: str) -> Task:
        """Replace a section's text, adding the section if the file lacks it."""
        return self.edit(
            task_id=task_id,
            message=f"set {section}",
            change=lambda task: task.with_section(name=section, text=text),
        )

    def append(self, *, task_id: str, section: str, line: str) -> Task:
        """Add one line at the end of a section (whitespace runs become one space)."""
        return self.edit(
            task_id=task_id,
            message=f"append to {section}",
            change=lambda task: task.with_line_appended(name=section, line=line),
        )

    def log(self, *, task_id: str, event: str) -> None:
        """Append `- <timestamp> <event>` to the Log section."""
        self.edit(
            task_id=task_id, message=event, change=lambda task: task.with_log_entry(event=event)
        )


def _id_sort_key(task: Task) -> tuple[str, int, str]:
    parts = split_task_id(task_id=task.task_id)
    if parts is None:
        return ("~", 0, task.task_id)
    return (parts[0], parts[1], task.task_id)


SESSION_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS session_tasks (
    session_id TEXT PRIMARY KEY,
    task_id TEXT,
    waived INTEGER NOT NULL DEFAULT 0,
    bound_at TEXT,
    waived_at TEXT
)
"""


class SessionTasks:
    """Which task each Claude session is working, and whether Chris said "no card" for it."""

    def __init__(self, *, db_path: Path | None = None) -> None:
        if db_path is None:
            spine_paths.ensure_spine_home()
        self._db_path = db_path if db_path is not None else spine_paths.session_tasks_db_path()
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(SESSION_SCHEMA_SQL)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self._db_path, timeout=TASK_SESSIONS_DB_BUSY_TIMEOUT_SECONDS)
        connection.row_factory = sqlite3.Row
        return connection

    def _row(self, *, session_id: str) -> sqlite3.Row | None:
        with self._connect() as connection:
            return connection.execute(
                "SELECT * FROM session_tasks WHERE session_id = ?", (session_id,)
            ).fetchone()

    def bind(self, *, session_id: str, task_id: str) -> None:
        """Point the session at a task. Moving to a different task clears the waiver; a
        waiver given before any task was bound carries onto the first one."""
        row = self._row(session_id=session_id)
        keeps_waiver = row is not None and row["task_id"] in (None, task_id)
        waived = int(bool(row["waived"])) if keeps_waiver else 0
        waived_at = row["waived_at"] if keeps_waiver else None
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO session_tasks (session_id, task_id, waived, bound_at, waived_at) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT(session_id) DO UPDATE SET "
                "task_id = excluded.task_id, waived = excluded.waived, "
                "bound_at = excluded.bound_at, waived_at = excluded.waived_at",
                (session_id, task_id, waived, now_stamp(), waived_at),
            )

    def current(self, *, session_id: str) -> str | None:
        """The task id bound to the session, or None."""
        row = self._row(session_id=session_id)
        return row["task_id"] if row is not None else None

    def waive(self, *, session_id: str) -> None:
        """Record "no card" for the session's task (or for its next task, if none yet)."""
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO session_tasks (session_id, waived, waived_at) VALUES (?, 1, ?) "
                "ON CONFLICT(session_id) DO UPDATE SET waived = 1, waived_at = excluded.waived_at",
                (session_id, now_stamp()),
            )

    def is_waived(self, *, session_id: str) -> bool:
        row = self._row(session_id=session_id)
        return bool(row is not None and row["waived"])

    def sessions_for(self, *, task_id: str) -> tuple[str, ...]:
        """Every session bound to the task, most recently bound first."""
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT session_id FROM session_tasks WHERE task_id = ? ORDER BY bound_at DESC",
                (task_id,),
            ).fetchall()
        return tuple(row["session_id"] for row in rows)
