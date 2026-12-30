"""After a go, the runner says on the task that it saw the go, why it waits, or that it started."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from spine.serve.page import render_page
from spine.serve.page_receipt import START_RECEIPT
from spine.serve.server import MUTATING_PATHS, TASK_KICK_PATH, TASK_SYNC_PATH
from spine.task import _apply_card, resync
from spine.task.merge import merge_task_texts
from spine.task.model import Task, now_stamp, parse_task, render_task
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
    assert task.field(key="runner_seen_go") == task.go_by and not task.field(key="runner_wait")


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
    start = lambda: resync.start_sync(clock=lambda: now[0], launch=launched.append)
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
    assert "fetch('/api/task/sync',{method:'POST',signal:stop.signal," in page
    assert "if(receiptBusy||document.hidden)return;" in page
    assert "if(!receiptReloadOpen){" in page
    # Board, project and milestone reads give up after a deadline, so none can hang a guard.
    assert "fetch(path,{signal:AbortSignal.timeout(READ_TIMEOUT_MS)})" in page
    for path in ("'/api/tasks'", "'/api/task-milestones'", "'/api/project?slug='"):
        assert f"await readJson({path}" in page
    # A hung reader for another view never holds the board read.
    assert "const receiptReload=()=>{receiptOtherViews();return keepingScroll(()=>loadTasks())};" in page
    assert "setInterval(receiptCheck,RECEIPT_CHECK_MS);" in page
    # A request that never answers holds the timer for at most one deadline.
    assert "await receiptWithin(receiptReload().finally(()=>{receiptReloadOpen=false}));" in page
    # A sync request that hangs is aborted at the deadline, and the next cycle asks again.
    assert "setTimeout(()=>stop.abort(),RECEIPT_STEP_DEADLINE_MS)" in page
    assert "#view-project .row .pcell>.chip.rc{display:inline-block}" in page
    # Rows the project page shows are watched as well as the board's.
    assert "const receiptRows=()=>[...pageHooks.rows.flatMap(f=>f()),...openRows()]" in page
    # The read after a sync waits from when the sync request came back, at any cadence.
    assert "receiptSyncedAt=Date.now();" in page
    assert "hasSynced?now>=receiptSyncedAt+RECEIPT_SYNC_WAIT_MS:now>=due" in page
    # An older board answer never replaces a newer one, so it cannot undo a Go on screen.
    assert "if(load<tasksShown)return;" in page
    # A write keeps the board watched for a while, so a stale answer cannot end the polling.
    assert "if(!receiptBusy)receiptWatchUntil=Date.now()+RECEIPT_FAST_FOR_MS;" in page
    assert "load===tasksLoad&&load>tasksShown" in page
    # A go minutes old is "not picked up yet", never stalled; only 24 quiet hours stall work.
    assert "stalled" not in (START_RECEIPT.script + START_RECEIPT.style).lower()


def test_a_new_go_merged_in_while_a_run_works_reads_as_not_seen(tmp_path: Path) -> None:
    launcher = FakeLauncher()
    task_id = _go(title="Only")
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    started = start_receipt(task=_stored(task_id=task_id))
    assert started is not None and started.state == RECEIPT_STARTED
    TaskStore().update(task_id=task_id, go_by="dashboard 2099-01-01T00:00:00-05:00")
    receipt = start_receipt(task=_stored(task_id=task_id))
    assert receipt is not None and receipt.state == RECEIPT_NOT_SEEN


def test_a_go_in_the_same_second_from_someone_else_is_not_answered(tmp_path: Path) -> None:
    launcher = FakeLauncher()
    _go(title="First")
    second = _go(title="Second")
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    stamp = _stored(task_id=second).go_by.partition(" ")[2]
    TaskStore().update(task_id=second, go_by=f"cli {stamp}")
    receipt = start_receipt(task=_stored(task_id=second))
    assert receipt is not None and receipt.state == RECEIPT_NOT_SEEN


def test_a_run_from_before_receipts_owes_none() -> None:
    task_id = _go(title="Old")
    TaskStore().update(task_id=task_id, step="working", runner_state="working")
    assert start_receipt(task=_stored(task_id=task_id)) is None


def test_a_task_dropped_after_the_scan_gets_no_waiting_receipt(tmp_path: Path) -> None:
    launcher = FakeLauncher()
    _go(title="First")
    second, third = _go(title="Second"), _go(title="Third")
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    for task_id in (second, third):
        TaskStore().update(task_id=task_id, go_by="dashboard 2099-01-01T00:00:00-05:00")
    runner = _runner(launcher=launcher, tmp_path=tmp_path)
    scan = runner._work_plans

    def scan_then_drop(*, running: set[str]) -> list:
        plans = scan(running=running)
        TaskStore().update(task_id=second, step="dropped")
        return plans

    before = _waiting_lines(task_id=second)
    runner._work_plans = scan_then_drop  # type: ignore[method-assign]
    runner.tick()
    assert _waiting_lines(task_id=second) == before
    receipt = start_receipt(task=_stored(task_id=third))
    assert receipt is not None and receipt.state == RECEIPT_WAITING


def test_a_merge_keeps_the_receipt_whole_from_the_side_that_names_the_go() -> None:
    fresh = _stored(task_id=_go(title="Merge"))
    task_id = fresh.task_id
    old_go, new_go = fresh.go_by, "dashboard 2099-01-01T00:00:00-05:00"
    # Both machines start from a waiting receipt for the old go; one changes only its reason.
    base = fresh.with_fields(
        fields={"runner_seen_go": old_go, "runner_seen_at": "A", "runner_wait": WAIT_NO_SLOT}
    )
    ours = base.with_fields(
        fields={"runner_wait": WAIT_GUARD, "updated_at": "2099-01-01T00:00:01-05:00"}
    )
    theirs = base.with_fields(
        fields={"go_by": new_go, "runner_seen_go": new_go, "runner_seen_at": "B",
                "runner_wait": WAIT_NO_SLOT, "updated_at": "2099-01-01T00:00:02-05:00"}
    )
    merged_text = merge_task_texts(
        base=render_task(task=base), ours=render_task(task=ours), theirs=render_task(task=theirs)
    )
    assert merged_text is not None
    merged = parse_task(text=merged_text, source=task_id)
    assert (merged.go_by, merged.field(key="runner_seen_at"), merged.field(key="runner_wait")) == (
        new_go,
        "B",
        WAIT_NO_SLOT,
    )


def test_a_merge_keeps_the_receipt_the_runner_changed_when_both_sides_name_the_go() -> None:
    fresh = _stored(task_id=_go(title="Reply"))
    base = fresh.with_fields(
        fields={"runner_seen_go": fresh.go_by, "runner_seen_at": "A", "runner_wait": WAIT_NO_SLOT}
    )
    runner_side = base.with_fields(
        fields={"runner_wait": WAIT_GUARD, "updated_at": "2099-01-01T00:00:01-05:00"}
    )
    laptop_side = base.with_line_appended(name="Log", line="- 2099-01-01T00:00:02-05:00 reply")
    laptop_side = laptop_side.with_fields(fields={"updated_at": "2099-01-01T00:00:02-05:00"})
    merged_text = merge_task_texts(
        base=render_task(task=base),
        ours=render_task(task=runner_side),
        theirs=render_task(task=laptop_side),
    )
    assert merged_text is not None
    merged = parse_task(text=merged_text, source=fresh.task_id)
    assert merged.field(key="runner_wait") == WAIT_GUARD


def test_a_go_merged_in_over_a_started_run_still_reads_as_not_seen(tmp_path: Path) -> None:
    launcher = FakeLauncher()
    task_id = _go(title="Twice")
    base = _stored(task_id=task_id)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    runner_side = _stored(task_id=task_id)
    laptop_side = base.with_fields(
        fields={"go_by": "cli 2099-01-01T00:00:00-05:00", "updated_at": "2099-01-01T00:00:01-05:00"}
    )
    for ours, theirs in ((runner_side, laptop_side), (laptop_side, runner_side)):
        merged_text = merge_task_texts(
            base=render_task(task=base), ours=render_task(task=ours), theirs=render_task(task=theirs)
        )
        assert merged_text is not None
        receipt = start_receipt(task=parse_task(text=merged_text, source=task_id))
        assert receipt is not None and receipt.state == RECEIPT_NOT_SEEN
