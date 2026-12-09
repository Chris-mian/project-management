"""spine taskimport against temp dirs and synthetic fixtures; never the real lists."""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

from spine.cli import main
from spine.task.store import TaskStore
from spine.taskimport.ledger import IMPORTED_FROM_FIELD, imported_keys
from spine.taskimport.nightshift import nightshift_items, parse_nightshift
from spine.taskimport.todos import read_open_todos
from spine.todo.store import TodoStore, todos_db_path

REPO_ROOT = Path(__file__).resolve().parent.parent
T_FUNCTION_FILE = REPO_ROOT / "bin" / "t.zsh"

NIGHTSHIFT_FIXTURE = """# Night shift tasks

## Format

```
- [status] [worktree-name] short title
  - optional detail
- [todo] [example-tree] a fenced example, not a task
```

---

## Section one

- [done] [tree-a] Finished thing
  - it shipped

- [todo] [tree-a] Write the widget docs
  - cover the three flags
    - including the hidden one
  - acceptance: README updated

- [blocked] [tree-b] Decide the cache policy
  - needs a call from the owner

- [in-progress] [tree-c] Half-way thing
- [todo] [tree-c] No details at all
Paragraph text that ends the list.
"""


def _digest(*, path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SPINE_HOME", str(tmp_path / "spine-home"))
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tmp_path / "tasks"))
    monkeypatch.setenv("SPINE_CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    monkeypatch.delenv("SPINE_TASK_PREFIX", raising=False)
    return tmp_path


@pytest.fixture
def todo_db() -> Path:
    store = TodoStore()
    store.add(title="Enterprise RBAC doc", due="2026-12-12", project_slug="rbac", priority="P0")
    store.add(title="Undated chore", due=None)
    finished = store.add(title="Already finished", due=None)
    dropped = store.add(title="Never mind", due=None)
    store.add(title="Shadow report", due="2026-12-20", project_slug="perms", priority="P1")
    store.complete(todo_id=finished.todo_id)
    store.drop(todo_id=dropped.todo_id)
    return todos_db_path()


@pytest.fixture
def nightshift_file(tmp_path: Path) -> Path:
    path = tmp_path / "nightshift" / "TASKS.md"
    path.parent.mkdir()
    path.write_text(NIGHTSHIFT_FIXTURE, encoding="utf-8")
    return path


# ---- to-dos ---------------------------------------------------------------------------------


def test_todos_import_open_rows_as_saved_tasks(
    todo_db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = _digest(path=todo_db)
    assert main(["taskimport", "todos"]) == 0
    tasks = TaskStore().all()
    assert [task.title for task in tasks] == [
        "Enterprise RBAC doc",
        "Undated chore",
        "Shadow report",
    ]
    rbac = tasks[0]
    assert (rbac.step, rbac.source, rbac.goal) == ("saved", "import", "rbac")
    assert rbac.go_by == ""
    assert rbac.field(key="due") == "2026-12-12"
    assert rbac.field(key="priority") == "P0"
    assert rbac.field(key=IMPORTED_FROM_FIELD) == "todo:1"
    assert rbac.request == "Enterprise RBAC doc"
    assert "imported from spine todo 1" in rbac.section(name="Log")
    chore = tasks[1]
    assert (chore.goal, chore.field(key="due"), chore.field(key="priority")) == ("", "", "P2")
    assert "due" not in chore.fields
    assert _digest(path=todo_db) == before
    assert "imported 3, already imported 0" in capsys.readouterr().out


def test_todos_import_twice_creates_nothing_new(
    todo_db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["taskimport", "todos"]) == 0
    capsys.readouterr()
    assert main(["taskimport", "todos"]) == 0
    output = capsys.readouterr().out
    assert len(TaskStore().all()) == 3
    assert "imported 0, already imported 3" in output
    assert "already\tT1\ttodo:1\tEnterprise RBAC doc" in output


def test_todos_dry_run_writes_nothing(
    todo_db: Path, isolated_env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["taskimport", "todos", "--dry-run"]) == 0
    output = capsys.readouterr().out
    assert "would import 3, already imported 0" in output
    assert "would import\t-\ttodo:5\tShadow report" in output
    assert not (isolated_env / "tasks").exists()


def test_todos_from_a_store_older_than_priorities_is_read_without_migrating(
    isolated_env: Path,
) -> None:
    db_path = isolated_env / "old.sqlite3"
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            "CREATE TABLE todos (todo_id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,"
            " due TEXT, project_slug TEXT, created_at TEXT NOT NULL, completed_at TEXT,"
            " dropped_at TEXT)"
        )
        connection.execute(
            "INSERT INTO todos (title, created_at) VALUES ('old row', '2026-01-01T00:00:00')"
        )
    connection.close()
    before = _digest(path=db_path)
    todos = read_open_todos(db_path=db_path)
    assert [(todo.title, todo.priority) for todo in todos] == [("old row", "P2")]
    assert _digest(path=db_path) == before


def test_todos_without_a_store_exits_with_an_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["taskimport", "todos"]) == 1
    assert "no to-do store" in capsys.readouterr().err
    assert not todos_db_path().exists()


# ---- night shift ----------------------------------------------------------------------------


def test_nightshift_parse_reads_lines_and_details_outside_fences() -> None:
    entries = parse_nightshift(text=NIGHTSHIFT_FIXTURE)
    assert [(entry.status, entry.worktree, entry.title) for entry in entries] == [
        ("done", "tree-a", "Finished thing"),
        ("todo", "tree-a", "Write the widget docs"),
        ("blocked", "tree-b", "Decide the cache policy"),
        ("in-progress", "tree-c", "Half-way thing"),
        ("todo", "tree-c", "No details at all"),
    ]
    assert entries[1].detail == (
        "- cover the three flags\n  - including the hidden one\n- acceptance: README updated"
    )
    items = nightshift_items(entries=entries)
    assert [item.title for item in items] == [
        "Write the widget docs",
        "Decide the cache policy",
        "No details at all",
    ]
    assert items[2].request == "No details at all"


def test_nightshift_import_keeps_worktree_and_details(
    nightshift_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = _digest(path=nightshift_file)
    assert main(["taskimport", "nightshift", "--file", str(nightshift_file)]) == 0
    tasks = TaskStore().all()
    assert [(task.title, task.worktree) for task in tasks] == [
        ("Write the widget docs", "tree-a"),
        ("Decide the cache policy", "tree-b"),
        ("No details at all", "tree-c"),
    ]
    docs = tasks[0]
    assert (docs.step, docs.source, docs.go_by, docs.goal) == ("saved", "import", "", "")
    assert docs.request.startswith("- cover the three flags")
    assert docs.field(key=IMPORTED_FROM_FIELD).startswith("nightshift:")
    assert "imported from nightshift (blocked" in tasks[1].section(name="Log")
    assert _digest(path=nightshift_file) == before
    assert "imported 3, already imported 0" in capsys.readouterr().out


def test_nightshift_import_twice_creates_nothing_new(
    nightshift_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    arguments = ["taskimport", "nightshift", "--file", str(nightshift_file)]
    assert main(arguments) == 0
    edited = nightshift_file.read_text().replace("[blocked] [tree-b]", "[todo] [tree-b]")
    nightshift_file.write_text(edited)
    capsys.readouterr()
    assert main(arguments) == 0
    assert len(TaskStore().all()) == 3
    assert "imported 0, already imported 3" in capsys.readouterr().out


def test_nightshift_detail_heading_cannot_split_the_task_file(isolated_env: Path) -> None:
    source = isolated_env / "TASKS.md"
    source.write_text("- [todo] [tree-d] Tricky details\n  ## Not a section\n  - more\n")
    assert main(["taskimport", "nightshift", "--file", str(source)]) == 0
    (task,) = TaskStore().all()
    assert "Not a section" not in task.section_names
    assert task.request == "### Not a section\n- more"


def test_nightshift_missing_file_exits_with_an_error(
    isolated_env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = isolated_env / "nope.md"
    assert main(["taskimport", "nightshift", "--file", str(missing)]) == 1
    assert "no night-shift task file" in capsys.readouterr().err


def test_an_unreadable_task_file_still_counts_as_imported(
    nightshift_file: Path, isolated_env: Path
) -> None:
    assert main(["taskimport", "nightshift", "--file", str(nightshift_file)]) == 0
    damaged = isolated_env / "tasks" / "T1.md"
    damaged.write_text(damaged.read_text().replace("---\n", "", 1))
    store = TaskStore()
    assert len(store.problems()) == 1
    assert len(imported_keys(store=store)) == 3
    assert main(["taskimport", "nightshift", "--file", str(nightshift_file)]) == 0
    assert len(TaskStore().all()) == 2


# ---- the `t` shell function -----------------------------------------------------------------


@pytest.mark.skipif(shutil.which("zsh") is None, reason="zsh is not installed")
def test_t_function_calls_spine_task_add_and_prints_the_result(tmp_path: Path) -> None:
    fake_spine = tmp_path / "fake-spine"
    calls = tmp_path / "calls.txt"
    fake_spine.write_text(
        "#!/bin/sh\n"
        + f'for word in "$@"; do printf "%s\\n" "$word" >> "{calls}"; done\n'
        + 'printf "T7\\non GitHub\\n"\n'
    )
    fake_spine.chmod(0o755)
    environment = {**os.environ, "SPINE_BIN": str(fake_spine)}
    completed = subprocess.run(
        ["zsh", "-fc", f'source "{T_FUNCTION_FILE}" && t fix the writer stall'],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "Saved as T7 · fix the writer stall · on GitHub"
    assert calls.read_text().splitlines() == [
        "task",
        "add",
        "fix the writer stall",
        "--source",
        "t",
        "--wait-push",
        "5",
    ]


@pytest.mark.skipif(shutil.which("zsh") is None, reason="zsh is not installed")
def test_t_function_with_no_words_prints_usage() -> None:
    completed = subprocess.run(
        ["zsh", "-fc", f'source "{T_FUNCTION_FILE}" && t'],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 2
    assert "usage: t" in completed.stderr
