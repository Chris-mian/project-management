"""TaskStore and SessionTasks against temp dirs; never the real ~/dev/docs or spine state."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest

from spine.constants import TASK_LOCK_DIR_NAME, TASK_LOCK_STALE_SECONDS
from spine.task import store as store_module
from spine.task.model import InvalidTaskValueError, TaskParseError
from spine.task.store import (
    SessionTasks,
    TaskLockTimeoutError,
    TaskNotFoundError,
    TaskStore,
)


@pytest.fixture(autouse=True)
def isolated_task_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    tasks_dir = tmp_path / "tasks"
    monkeypatch.setenv("SPINE_HOME", str(tmp_path / "spine-home"))
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tasks_dir))
    monkeypatch.delenv("SPINE_TASK_PREFIX", raising=False)
    return tasks_dir


def test_store_defaults_to_the_env_tasks_dir(isolated_task_env: Path) -> None:
    assert TaskStore().tasks_dir == isolated_task_env


def test_add_mints_sequential_ids_and_writes_files(isolated_task_env: Path) -> None:
    store = TaskStore()
    first = store.add(title="One", request="one please", source="later")
    second = store.add(title="Two", request="", source="t", kind="code", goal="spine")
    assert (first.task_id, second.task_id) == ("T1", "T2")
    assert (isolated_task_env / "T1.md").is_file()
    reread = store.get(task_id="T2")
    assert reread is not None
    assert (reread.kind, reread.goal, reread.request) == ("code", "spine", "Two")
    assert store.last_sync is not None and not store.last_sync.in_repo


def test_minting_uses_max_existing_for_this_prefix(
    isolated_task_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = TaskStore()
    for _ in range(2):
        store.add(title="x", request="x", source="t")
    (isolated_task_env / "T2.md").rename(isolated_task_env / "T9.md")
    text = (isolated_task_env / "T9.md").read_text().replace("id: T2", "id: T9")
    (isolated_task_env / "T9.md").write_text(text)
    assert store.add(title="y", request="y", source="t").task_id == "T10"
    monkeypatch.setenv("SPINE_TASK_PREFIX", "D")
    assert store.add(title="devbox", request="d", source="t").task_id == "D1"


def test_concurrent_adds_never_reuse_an_id() -> None:
    minted: list[str] = []

    def add_one() -> None:
        minted.append(TaskStore().add(title="race", request="r", source="t").task_id)

    threads = [threading.Thread(target=add_one) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(minted, key=lambda task_id: int(task_id[1:])) == [f"T{n}" for n in range(1, 9)]


def test_held_lock_times_out(isolated_task_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(store_module, "TASK_LOCK_TIMEOUT_SECONDS", 0.1)
    isolated_task_env.mkdir(parents=True)
    (isolated_task_env / TASK_LOCK_DIR_NAME).mkdir()
    with pytest.raises(TaskLockTimeoutError):
        TaskStore().add(title="x", request="x", source="t")


def test_stale_lock_is_broken(isolated_task_env: Path) -> None:
    isolated_task_env.mkdir(parents=True)
    lock = isolated_task_env / TASK_LOCK_DIR_NAME
    lock.mkdir()
    old = time.time() - TASK_LOCK_STALE_SECONDS - 5
    os.utime(lock, (old, old))
    assert TaskStore().add(title="x", request="x", source="t").task_id == "T1"
    assert not lock.exists()


def test_every_write_updates_updated_at(monkeypatch: pytest.MonkeyPatch) -> None:
    stamps = iter(f"2026-12-09T10:00:0{n}-05:00" for n in range(10))
    monkeypatch.setattr("spine.task.model.now_stamp", lambda: next(stamps))
    monkeypatch.setattr(store_module, "now_stamp", lambda: next(stamps))
    store = TaskStore()
    store.add(title="x", request="x", source="t")
    seen = [store.get(task_id="T1").updated_at]
    store.update(task_id="T1", step="working")
    seen.append(store.get(task_id="T1").updated_at)
    store.set_section(task_id="T1", section="Card", text="the card")
    seen.append(store.get(task_id="T1").updated_at)
    store.append(task_id="T1", section="Feedback", line="- general: shorter")
    seen.append(store.get(task_id="T1").updated_at)
    store.log(task_id="T1", event="poked")
    seen.append(store.get(task_id="T1").updated_at)
    assert len(set(seen)) == len(seen)


def test_update_validates_and_protects_fixed_fields() -> None:
    store = TaskStore()
    store.add(title="x", request="x", source="t")
    with pytest.raises(InvalidTaskValueError):
        store.update(task_id="T1", step="finished")
    with pytest.raises(InvalidTaskValueError):
        store.update(task_id="T1", id="T9")
    with pytest.raises(TaskNotFoundError):
        store.update(task_id="T99", step="done")
    task = store.update(task_id="T1", pr="https://github.com/x/y/pull/1", goal=None)
    assert task.pr == "https://github.com/x/y/pull/1"


def test_sections_append_and_log() -> None:
    store = TaskStore()
    store.add(title="x", request="x", source="t")
    store.set_section(task_id="T1", section="Card", text="Done means\n- [ ] it works")
    store.append(task_id="T1", section="Needs you", line="- [ ] which env?")
    store.log(task_id="T1", event="checked")
    task = store.get(task_id="T1")
    assert task.has_card
    assert task.questions() == ((False, "which env?"),)
    assert task.section(name="Log").splitlines()[-1].endswith(" checked")


def test_edit_applies_several_changes_in_one_write() -> None:
    store = TaskStore()
    store.add(title="x", request="x", source="t")
    task = store.edit(
        task_id="T1",
        message="combo",
        change=lambda task: task.with_fields(fields={"step": "working"}).with_log_entry(
            event="both"
        ),
    )
    assert task.step == "working"
    assert task.section(name="Log").endswith("both")


def test_open_tasks_skips_closed_ones_and_listing_skips_non_task_files(
    isolated_task_env: Path,
) -> None:
    store = TaskStore()
    for title in ("a", "b", "c"):
        store.add(title=title, request=title, source="t")
    store.update(task_id="T2", step="done")
    store.add(title="s", request="s", source="sweep", step="suggested")
    (isolated_task_env / "_audit.md").write_text("# audit\n")
    assert [task.task_id for task in store.all()] == ["T1", "T2", "T3", "T4"]
    assert [task.task_id for task in store.open_tasks()] == ["T1", "T3", "T4"]


def test_unparseable_file_is_reported_and_never_rewritten(isolated_task_env: Path) -> None:
    store = TaskStore()
    store.add(title="good", request="g", source="t")
    broken = isolated_task_env / "T2.md"
    broken.write_text("no front matter here\n")
    assert [task.task_id for task in store.all()] == ["T1"]
    assert [problem.source for problem in store.problems()] == [str(broken)]
    with pytest.raises(TaskParseError):
        store.update(task_id="T2", step="done")
    assert broken.read_text() == "no front matter here\n"


def test_file_whose_id_does_not_match_its_name_is_a_problem(isolated_task_env: Path) -> None:
    store = TaskStore()
    store.add(title="x", request="x", source="t")
    (isolated_task_env / "T5.md").write_text((isolated_task_env / "T1.md").read_text())
    with pytest.raises(TaskParseError, match="named T5"):
        store.get(task_id="T5")


def test_session_binding_and_waiver() -> None:
    sessions = SessionTasks()
    assert sessions.current(session_id="s1") is None
    assert not sessions.is_waived(session_id="s1")
    sessions.bind(session_id="s1", task_id="T1")
    assert sessions.current(session_id="s1") == "T1"
    sessions.waive(session_id="s1")
    assert sessions.is_waived(session_id="s1")
    sessions.bind(session_id="s1", task_id="T1")
    assert sessions.is_waived(session_id="s1")
    sessions.bind(session_id="s1", task_id="T2")
    assert sessions.current(session_id="s1") == "T2"
    assert not sessions.is_waived(session_id="s1")
    assert sessions.sessions_for(task_id="T2") == ("s1",)


def test_waiver_before_any_task_carries_onto_the_first() -> None:
    sessions = SessionTasks()
    sessions.waive(session_id="s2")
    assert sessions.current(session_id="s2") is None
    assert sessions.is_waived(session_id="s2")
    sessions.bind(session_id="s2", task_id="T3")
    assert sessions.is_waived(session_id="s2")


def test_session_db_lives_in_spine_home(tmp_path: Path) -> None:
    SessionTasks().bind(session_id="s", task_id="T1")
    assert (tmp_path / "spine-home" / "task_sessions.sqlite3").is_file()


def test_add_writes_extra_front_matter_in_the_same_write_and_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writes: list[str] = []
    syncs: list[str] = []
    real_write = TaskStore._write_file
    real_sync = store_module.sync

    def counting_write(self: TaskStore, *, task: object) -> Path:
        writes.append(task.task_id)
        return real_write(self, task=task)

    def counting_sync(**kwargs: object) -> object:
        syncs.append(str(kwargs["message"]))
        return real_sync(**kwargs)

    monkeypatch.setattr(TaskStore, "_write_file", counting_write)
    monkeypatch.setattr(store_module, "sync", counting_sync)
    store = TaskStore()
    task = store.add(
        title="x",
        request="x",
        source="import",
        extra={"imported_from": "todo:5", "worktree": "spine", "due": ""},
    )
    assert (writes, len(syncs)) == (["T1"], 1)
    reread = store.get(task_id="T1")
    assert reread is not None
    assert reread.field(key="imported_from") == "todo:5"
    assert reread.worktree == "spine"
    assert reread.fields == task.fields


def test_add_refuses_extra_keys_it_owns_and_writes_nothing(isolated_task_env: Path) -> None:
    store = TaskStore()
    for key in ("id", "step", "created_at"):
        with pytest.raises(InvalidTaskValueError, match=key):
            store.add(title="x", request="x", source="t", extra={key: "T9"})
    with pytest.raises(InvalidTaskValueError):
        store.add(title="x", request="x", source="t", extra={"bad key": "v"})
    assert store.all() == ()


def test_add_demotes_a_heading_in_the_request_so_the_file_keeps_its_sections() -> None:
    store = TaskStore()
    store.add(title="x", request="intro\n## Card\nnot a card", source="t")
    task = store.get(task_id="T1")
    assert task is not None
    assert not task.has_card
    assert task.request == "intro\n### Card\nnot a card"
