"""Open rows of the sqlite to-do store, read without changing it, as import items."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from ..constants import TODO_DB_BUSY_TIMEOUT_SECONDS, TODO_DEFAULT_PRIORITY
from ..todo.model import Todo
from .ledger import ImportItem

TODO_KEY_PREFIX = "todo:"
DUE_FIELD = "due"
PRIORITY_FIELD = "priority"
OPEN_TODOS_SQL = (
    "SELECT * FROM todos WHERE completed_at IS NULL AND dropped_at IS NULL ORDER BY todo_id"
)


class TodoSourceMissingError(FileNotFoundError):
    """The to-do database file is not there."""


def read_open_todos(*, db_path: Path) -> tuple[Todo, ...]:
    """Open to-dos, oldest first. The file is opened read-only, so it is never created,
    migrated or written, unlike opening it through TodoStore."""
    if not db_path.is_file():
        raise TodoSourceMissingError(f"no to-do store at {db_path}")
    connection = sqlite3.connect(
        f"{db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=TODO_DB_BUSY_TIMEOUT_SECONDS
    )
    connection.row_factory = sqlite3.Row
    try:
        rows = connection.execute(OPEN_TODOS_SQL).fetchall()
    finally:
        connection.close()
    return tuple(_row_to_todo(row=row) for row in rows)


def _row_to_todo(*, row: sqlite3.Row) -> Todo:
    columns = set(row.keys())
    priority = row[PRIORITY_FIELD] if PRIORITY_FIELD in columns else None
    return Todo(
        todo_id=str(row["todo_id"]),
        title=row["title"],
        due=row["due"],
        project_slug=row["project_slug"],
        created_at=row["created_at"],
        priority=priority or TODO_DEFAULT_PRIORITY,
    )


def todo_items(*, todos: tuple[Todo, ...]) -> tuple[ImportItem, ...]:
    """One item per to-do: the project becomes the goal; due date and priority are kept."""
    return tuple(
        ImportItem(
            key=f"{TODO_KEY_PREFIX}{todo.todo_id}",
            title=todo.title,
            request=todo.title,
            goal=todo.project_slug or None,
            fields={DUE_FIELD: todo.due or "", PRIORITY_FIELD: todo.priority},
            log_event=f"imported from spine todo {todo.todo_id}",
        )
        for todo in todos
    )
