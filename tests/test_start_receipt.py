"""After a go, the runner says on the task that it saw the go, why it waits, or that it started."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from spine.serve.page import render_page
from spine.serve.server import MUTATING_PATHS, TASK_KICK_PATH, TASK_SYNC_PATH
from spine.task import _apply_card, resync
from spine.task.model import Task, now_stamp
from spine.task.store import TaskStore, machine_name
from spine.taskboard.board import BACKGROUND_GO_CLAUSE, GO_SEEN_CLAUSE, status_clause
from spine.taskrun.api import start_receipt
from spine.taskrun.config import parse_config
from spine.taskrun.constants import (
    RECEIPT_NOT_SEEN,
    RECEIPT_STARTED,
    RECEIPT_WAITING,
    WAIT_GUARD,
    WAIT_NO_SLOT,
)
from spine.taskrun.state import RunStore
from spine.taskrun.tick import Runner

from .test_taskrun import NOW, FakeLauncher

WAITING_EVENT = "go seen by the runner, waiting"


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SPINE_HOME", str(tmp_path / "spine-home"))
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tmp_path / "tasks"))
    monkeypatch.setenv("SPINE_CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    monkeypatch.setenv("SPINE_TASKRUN_KICK", "off")
    monkeypatch.delenv("SPINE_TASK_PREFIX", raising=False)
    return tmp_path


def _runner(*, launcher: FakeLauncher, tmp_path: Path, guard_problem: str = "") -> Runner:
    config = parse_config(
        text=json.dumps({"enabled_on": [machine_name()], "since": "", "max_parallel": 1})
    )
    return Runner(
        config=config,
        store=TaskStore(),
        runs=RunStore(),
        launcher=launcher,
        now=NOW,
        projects_dir=tmp_path / "projects",
        guard_check=(lambda: guard_problem) if guard_problem else None,
    )


def _go(*, title: str, by: str = "dashboard") -> str:
    """A carded task handed to the runner with a go on file."""
    task_id = TaskStore().add(title=title, request=title, source="t").task_id
    fields = {"run": "background", "kind": "doc", "step": "go", "go_by": f"{by} {now_stamp()}"}
    TaskStore().edit(
        task_id=task_id,
        message="go",
        change=lambda task: _apply_card(task=task, card="Goal: tidy", updates={}).with_fields(
            fields=fields
        ),
    )
    return task_id


def _stored(*, task_id: str) -> Task:
    task = TaskStore().get(task_id=task_id)
    assert task is not None
    return task


def _waiting_lines(*, task_id: str) -> int:
    return _stored(task_id=task_id).section(name="Log").count(WAITING_EVENT)


def test_a_go_with_no_free_slot_gets_a_waiting_receipt_once(tmp_path: Path) -> None:
    launcher = FakeLauncher()
    first, second = _go(title="First"), _go(title="Second")
    for _pass in range(3):
        _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert [spec.task_id for spec in launcher.started] == [first]
    receipt = start_receipt(task=_stored(task_id=second))
    assert receipt is not None
    assert (receipt.state, receipt.wait, receipt.machine) == (
        RECEIPT_WAITING,
        WAIT_NO_SLOT,
        machine_name(),
    )
    assert _waiting_lines(task_id=second) == 1
    assert status_clause(task=_stored(task_id=second)).startswith(GO_SEEN_CLAUSE)


def test_a_failed_guard_check_is_the_reason_given(tmp_path: Path) -> None:
    launcher = FakeLauncher()
    task_id = _go(title="Guarded")
    _runner(launcher=launcher, tmp_path=tmp_path, guard_problem="writes got through").tick()
    receipt = start_receipt(task=_stored(task_id=task_id))
    assert not launcher.started
    assert receipt is not None and (receipt.state, receipt.wait) == (RECEIPT_WAITING, WAIT_GUARD)


def test_a_new_go_is_not_answered_by_the_old_receipt(tmp_path: Path) -> None:
    launcher = FakeLauncher()
    _go(title="First")
    second = _go(title="Second")
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    later = "dashboard 2099-01-01T00:00:00-05:00"
    TaskStore().update(task_id=second, go_by=later)
    task = _stored(task_id=second)
    receipt = start_receipt(task=task)
    assert receipt is not None and receipt.state == RECEIPT_NOT_SEEN
    assert status_clause(task=task) == BACKGROUND_GO_CLAUSE


def test_a_started_run_carries_the_receipt_and_keeps_when_the_go_was_first_seen(
    tmp_path: Path,
) -> None:
    launcher = FakeLauncher()
    first, second = _go(title="First"), _go(title="Second")
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    first_seen = _stored(task_id=second).field(key="runner_seen_at")
    assert first_seen
    launcher.finish(runs=RunStore(), task_id=first, structured=None)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    task = _stored(task_id=second)
    receipt = start_receipt(task=task)
    assert [spec.task_id for spec in launcher.started] == [first, second]
    assert receipt is not None and receipt.state == RECEIPT_STARTED
    assert receipt.seen_at == first_seen and receipt.machine == machine_name()
    assert task.field(key="runner_seen_go") == receipt.go_at and not task.field(key="runner_wait")


def test_a_task_a_session_carries_owes_no_receipt() -> None:
    task_id = _go(title="Mine", by="hook")
    assert start_receipt(task=_stored(task_id=task_id)) is None


def test_a_task_with_no_go_owes_no_receipt() -> None:
    task_id = TaskStore().add(title="Idle", request="Idle", source="t").task_id
    assert start_receipt(task=_stored(task_id=task_id)) is None


def test_the_sync_starts_at_most_once_per_interval(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(resync, "recovery_command", lambda: ("sync-tasks",))
    launched: list[Sequence[str]] = []
    now = [100.0]
    resync.forget_last_sync()
    start = lambda: resync.start_sync(clock=lambda: now[0], launch=launched.append)  # noqa: E731
    assert start() is True
    now[0] += resync.RECEIPT_SYNC_SECONDS - 1
    assert start() is False
    now[0] += 1
    assert start() is True
    assert launched == [("sync-tasks",), ("sync-tasks",)]
    resync.forget_last_sync()


def test_no_sync_starts_when_none_is_configured_or_it_cannot_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resync.forget_last_sync()
    monkeypatch.setattr(resync, "recovery_command", lambda: ())
    assert resync.start_sync(launch=lambda command: None) is False

    def refuse(command: Sequence[str]) -> None:
        raise OSError("no such program")

    monkeypatch.setattr(resync, "recovery_command", lambda: ("sync-tasks",))
    assert resync.start_sync(launch=refuse) is False
    assert resync.start_sync(launch=lambda command: None) is True
    resync.forget_last_sync()


def test_the_sync_and_wake_routes_are_post_only() -> None:
    assert {TASK_SYNC_PATH, TASK_KICK_PATH} <= MUTATING_PATHS


def test_the_page_shows_the_receipt_and_reloads_while_one_is_awaited() -> None:
    page = render_page()
    assert "pageHooks.where.push(receiptLine);" in page
    assert "pageHooks.chips.push(receiptChip);" in page
    assert "The runner has not picked it up yet." in page
    assert "taskAct('/api/task/kick',{id:t.id})" in page
    assert "postForm('/api/task/sync',{})" in page
    assert "document.hidden" in page
    assert "stalled" not in page.lower()
