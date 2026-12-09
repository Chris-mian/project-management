"""Turn items from an old list into task files, once each.

Every imported task carries an `imported_from` front matter key naming where it came from
(`todo:5`, `nightshift:<hash>`). A second run reads those keys back from the tasks dir and
skips anything already there, so importing twice never duplicates a task. The key lives in
the task file itself, so no separate record can drift from what is on disk.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from ..constants import TASK_SECTION_REQUEST, TASK_STEP_SAVED
from ..task.model import Task
from ..task.store import TaskStore, directory_lock

# Defined here because constants.py belongs to the store unit; candidates to move there.
IMPORTED_FROM_FIELD = "imported_from"
IMPORT_SOURCE = "import"
IMPORT_LOCK_DIR_NAME = ".spine-taskimport.lock"
# An item seen earlier in the same dry run: it would be imported once, by the earlier row.
PLANNED_IN_THIS_RUN = ""
IMPORTED_FROM_LINE = re.compile(rf"^{IMPORTED_FROM_FIELD}:[ \t]*(\S+)[ \t]*$", re.MULTILINE)


@dataclass(frozen=True, slots=True)
class ImportItem:
    """One row of an old list, ready to become a task.

    `key` is stable across runs for the same row; `fields` are extra front matter values
    (empty values are left out); `log_event` goes in the new task's Log.
    """

    key: str
    title: str
    request: str
    goal: str | None = None
    fields: dict[str, str] = field(default_factory=dict)
    log_event: str = ""


@dataclass(frozen=True, slots=True)
class ImportOutcome:
    """What happened to one item. `task_id` is the new or existing task; None on a dry run
    of an item that would be imported."""

    item: ImportItem
    task_id: str | None
    already_imported: bool


def imported_keys(*, store: TaskStore) -> dict[str, str]:
    """Every `imported_from` key in the tasks dir, mapped to the task id that holds it.

    Task files that do not parse are read as raw text too, so a damaged file cannot make an
    item look new and get imported a second time.
    """
    found: dict[str, str] = {}
    for task in store.all():
        key = task.field(key=IMPORTED_FROM_FIELD)
        if key:
            found.setdefault(key, task.task_id)
    for problem in store.problems():
        path = Path(problem.source)
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for match in IMPORTED_FROM_LINE.finditer(text):
            found.setdefault(match.group(1), path.stem)
    return found


def _write_item(*, store: TaskStore, item: ImportItem) -> Task:
    """Add the task, then set its marker, extra fields and Request in one edit.

    The Request goes through `with_section`, which demotes a `## ` line in imported text so
    it cannot split the file into a new section.
    """
    task = store.add(
        title=item.title,
        request=item.title,
        source=IMPORT_SOURCE,
        goal=item.goal,
        step=TASK_STEP_SAVED,
    )
    extra = {key: value for key, value in item.fields.items() if value}
    extra[IMPORTED_FROM_FIELD] = item.key
    event = item.log_event or f"imported from {item.key}"

    def finish(current: Task) -> Task:
        with_request = current.with_section(name=TASK_SECTION_REQUEST, text=item.request)
        return with_request.with_fields(fields=dict(extra)).with_log_entry(event=event)

    return store.edit(task_id=task.task_id, message=event, change=finish)


def run_import(
    *, store: TaskStore, items: Sequence[ImportItem], dry_run: bool
) -> tuple[ImportOutcome, ...]:
    """Write a task for each item not imported before; report every item either way.

    A dry run reads the tasks dir and writes nothing. A real run holds a lock in the tasks
    dir so two imports at once cannot both decide an item is new.
    """
    if dry_run:
        return _plan(store=store, items=items, write=False)
    store.tasks_dir.mkdir(parents=True, exist_ok=True)
    with directory_lock(lock_dir=store.tasks_dir / IMPORT_LOCK_DIR_NAME):
        return _plan(store=store, items=items, write=True)


def _plan(
    *, store: TaskStore, items: Sequence[ImportItem], write: bool
) -> tuple[ImportOutcome, ...]:
    seen = imported_keys(store=store)
    outcomes: list[ImportOutcome] = []
    for item in items:
        existing = seen.get(item.key)
        if existing is not None:
            outcomes.append(ImportOutcome(item=item, task_id=existing, already_imported=True))
            continue
        task_id: str | None = None
        if write:
            task_id = _write_item(store=store, item=item).task_id
            seen[item.key] = task_id
        else:
            seen[item.key] = PLANNED_IN_THIS_RUN
        outcomes.append(ImportOutcome(item=item, task_id=task_id, already_imported=False))
    return tuple(outcomes)
