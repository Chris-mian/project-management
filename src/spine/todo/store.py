"""Persistence for dated todos."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from ..constants import (
    TODO_DB_BUSY_TIMEOUT_SECONDS,
    TODO_DEFAULT_PRIORITY,
    TODO_MAX_STORED,
    TODOS_DB_FILE_NAME,
)
from ..paths import ensure_spine_home, spine_home
from .dates import local_day_of, now_iso
from .model import Todo

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS todos (
    todo_id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    due TEXT,
    project_slug TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT,
    dropped_at TEXT,
    priority TEXT
)
"""
PRIORITY_COLUMN = "priority"
ADD_PRIORITY_SQL = f"ALTER TABLE todos ADD COLUMN {PRIORITY_COLUMN} TEXT"
OPEN_PREDICATE = "completed_at IS NULL AND dropped_at IS NULL"
DUE_FIRST_ORDER = "ORDER BY due IS NULL, due, todo_id"
NEWEST_COMPLETED_ORDER = "ORDER BY completed_at DESC, todo_id"


def todos_db_path() -> Path:
    return spine_home() / TODOS_DB_FILE_NAME


class TodoStore:
    """The dated todos a human keeps, and their open or settled state."""

    def __init__(self, *, db_path: Path | None = None) -> None:
        ensure_spine_home()
        self._db_path = db_path if db_path is not None else todos_db_path()
        with self._connect() as connection:
            connection.execute(SCHEMA_SQL)
            _add_missing_columns(connection=connection)

    def _connect(self) -> sqlite3.Connection:
        """Waits rather than failing when the dashboard and a shell write at once."""
        connection = sqlite3.connect(self._db_path, timeout=TODO_DB_BUSY_TIMEOUT_SECONDS)
        connection.row_factory = sqlite3.Row
        return connection

    def add(
        self,
        *,
        title: str,
        due: str | None,
        project_slug: str | None = None,
        priority: str = TODO_DEFAULT_PRIORITY,
    ) -> Todo:
        """Record a new open todo and return it with its assigned id."""
        created_at = now_iso()
        with self._connect() as connection:
            cursor = connection.execute(
                "INSERT INTO todos (title, due, project_slug, created_at, priority) "
                "VALUES (?, ?, ?, ?, ?)",
                (title, due, project_slug, created_at, priority),
            )
            assigned = cursor.lastrowid
        return Todo(
            todo_id=str(assigned),
            title=title,
            due=due,
            project_slug=project_slug,
            created_at=created_at,
            priority=priority,
        )

    def _select(
        self,
        *,
        where: str = "",
        parameters: tuple[str, ...] = (),
        order: str = DUE_FIRST_ORDER,
    ) -> tuple[Todo, ...]:
        clause = f"WHERE {where} " if where else ""
        with self._connect() as connection:
            rows = connection.execute(f"SELECT * FROM todos {clause}{order}", parameters).fetchall()
        return tuple(_row_to_todo(row=row) for row in rows[:TODO_MAX_STORED])

    def open_todos(self, *, project_slug: str | None = None) -> tuple[Todo, ...]:
        """Everything not done and not dropped, soonest due date first."""
        if project_slug is None:
            return self._select(where=OPEN_PREDICATE)
        return self._select(
            where=f"{OPEN_PREDICATE} AND project_slug = ?", parameters=(project_slug,)
        )

    def completed_on(self, *, day: str) -> tuple[Todo, ...]:
        """Todos completed on one local day, so checking one off leaves a visible trace.

        Timestamps are stored in UTC, so the day is compared after conversion to
        local time rather than in SQL, which would split an evening's work in two.
        Newest first, so the row cap can never hide a todo completed today.
        """
        completed = self._select(where="completed_at IS NOT NULL", order=NEWEST_COMPLETED_ORDER)
        return tuple(
            todo
            for todo in completed
            if todo.completed_at and local_day_of(timestamp=todo.completed_at) == day
        )

    def get(self, *, todo_id: str) -> Todo | None:
        found = self._select(where="todo_id = ?", parameters=(todo_id,))
        return found[0] if found else None

    def _stamp(self, *, todo_id: str, column: str, value: str | None) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                f"UPDATE todos SET {column} = ? WHERE todo_id = ?", (value, todo_id)
            )
            return cursor.rowcount > 0

    def complete(self, *, todo_id: str) -> bool:
        return self._stamp(todo_id=todo_id, column="completed_at", value=now_iso())

    def reopen(self, *, todo_id: str) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE todos SET completed_at = NULL, dropped_at = NULL WHERE todo_id = ?",
                (todo_id,),
            )
            return cursor.rowcount > 0

    def drop(self, *, todo_id: str) -> bool:
        return self._stamp(todo_id=todo_id, column="dropped_at", value=now_iso())

    def defer(self, *, todo_id: str, due: str | None) -> bool:
        """Move a todo to another day, or to no day at all."""
        return self._stamp(todo_id=todo_id, column="due", value=due)

    def assign(self, *, todo_id: str, project_slug: str | None) -> bool:
        return self._stamp(todo_id=todo_id, column="project_slug", value=project_slug)

    def prioritize(self, *, todo_id: str, priority: str) -> bool:
        return self._stamp(todo_id=todo_id, column=PRIORITY_COLUMN, value=priority)


def _add_missing_columns(*, connection: sqlite3.Connection) -> None:
    """Upgrade a store created before todos had a priority. Old rows read as the default."""
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(todos)")}
    if PRIORITY_COLUMN not in columns:
        connection.execute(ADD_PRIORITY_SQL)


def _row_to_todo(*, row: sqlite3.Row) -> Todo:
    return Todo(
        todo_id=str(row["todo_id"]),
        title=row["title"],
        due=row["due"],
        project_slug=row["project_slug"],
        created_at=row["created_at"],
        completed_at=row["completed_at"],
        dropped_at=row["dropped_at"],
        priority=row[PRIORITY_COLUMN] or TODO_DEFAULT_PRIORITY,
    )
