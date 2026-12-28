"""sync against a temporary git repo with a bare remote. Never touches ~/dev/docs."""

from __future__ import annotations

import importlib
import json
import subprocess
import threading
import time
from pathlib import Path

import pytest

from spine.constants import TASK_PUSH_RECOVERY_ATTEMPTS
from spine.paths import claude_config_dir
from spine.task.push import push
from spine.task.store import TaskStore
from spine.task.sync import sync

# `spine.task.sync` the attribute is the function; the module is reached by name.
sync_module = importlib.import_module("spine.task.sync")

PUSH_WAIT_SECONDS = 10.0
BACKGROUND_PUSH_DEADLINE_SECONDS = 10.0


def git(*arguments: str, cwd: Path) -> str:
    completed = subprocess.run(
        ["git", *arguments], cwd=cwd, capture_output=True, text=True, check=True
    )
    return completed.stdout


@pytest.fixture(autouse=True)
def isolated_git_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No global hooks, signing or identity leak in from the developer's own git config."""
    config = tmp_path / "gitconfig"
    config.write_text(
        "[user]\n\tname = Spine Test\n\temail = spine@example.invalid\n"
        "[init]\n\tdefaultBranch = main\n[commit]\n\tgpgsign = false\n"
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("SPINE_HOME", str(tmp_path / "spine-home"))


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A clone of a bare remote, with one pushed commit and a tasks dir."""
    remote = tmp_path / "remote.git"
    git("init", "--bare", "--quiet", str(remote), cwd=tmp_path)
    work = tmp_path / "work"
    git("clone", "--quiet", str(remote), str(work), cwd=tmp_path)
    (work / "README.md").write_text("docs\n")
    (work / "tasks").mkdir()
    git("add", "README.md", cwd=work)
    git("commit", "--quiet", "-m", "first", cwd=work)
    git("push", "--quiet", "-u", "origin", "HEAD", cwd=work)
    return work


def remote_files(*, work: Path) -> str:
    git("fetch", "--quiet", "origin", cwd=work)
    return git("ls-tree", "-r", "--name-only", "origin/main", cwd=work)


def write_task(*, work: Path, name: str = "T1.md", body: str = "---\nid: T1\n---\n") -> Path:
    path = work / "tasks" / name
    path.write_text(body)
    return path


def test_untracked_file_is_added_committed_and_pushed(repo: Path) -> None:
    path = write_task(work=repo)
    result = sync(paths=[path], message="task T1: add", wait_seconds=PUSH_WAIT_SECONDS)
    assert (result.committed, result.pushed) == (True, True), result.reason
    assert "tasks/T1.md" in remote_files(work=repo)
    assert git("log", "-1", "--format=%s", cwd=repo).strip() == "task T1: add"


def test_other_staged_files_stay_staged_and_uncommitted(repo: Path) -> None:
    (repo / "theirs.txt").write_text("someone else's work\n")
    git("add", "theirs.txt", cwd=repo)
    path = write_task(work=repo)
    result = sync(paths=[path], message="task T1", wait_seconds=PUSH_WAIT_SECONDS)
    assert result.committed
    assert git("show", "--name-only", "--format=", "HEAD", cwd=repo).split() == ["tasks/T1.md"]
    assert git("diff", "--cached", "--name-only", cwd=repo).split() == ["theirs.txt"]


def test_dirty_tracked_files_are_left_alone(repo: Path) -> None:
    (repo / "README.md").write_text("docs, edited by someone\n")
    (repo / "scratch.txt").write_text("untracked\n")
    path = write_task(work=repo)
    result = sync(paths=[path], message="task T1", wait_seconds=PUSH_WAIT_SECONDS)
    assert (result.committed, result.pushed) == (True, True), result.reason
    status = git("status", "--porcelain", cwd=repo)
    assert " M README.md" in status
    assert "?? scratch.txt" in status
    assert (repo / "README.md").read_text() == "docs, edited by someone\n"


def push_from_another_machine(*, tmp_path: Path) -> None:
    other = tmp_path / "other"
    git("clone", "--quiet", str(tmp_path / "remote.git"), str(other), cwd=tmp_path)
    (other / "elsewhere.txt").write_text("pushed from another machine\n")
    git("add", "elsewhere.txt", cwd=other)
    git("commit", "--quiet", "-m", "elsewhere", cwd=other)
    git("push", "--quiet", cwd=other)


def configure_autosave(*, repo: Path, tmp_path: Path, body: str) -> Path:
    """Name a script as `push_rejected_command`; each run of it adds a line to the log returned."""
    script, log = tmp_path / "autosave", tmp_path / "autosave.log"
    script.write_text(f"#!/bin/sh\necho run >> {log}\ncd {repo} || exit 1\n{body}\n")
    script.chmod(0o755)
    settings = claude_config_dir()
    settings.mkdir(parents=True, exist_ok=True)
    (settings / "task-runner.json").write_text(
        json.dumps({"enabled_on": [], "push_rejected_command": [str(script)]})
    )
    return log


AUTOSAVE = "git fetch -q origin main && git rebase -q origin/main && git push -q origin main"


def test_without_an_autosave_a_refused_push_keeps_the_commit_local(
    repo: Path, tmp_path: Path
) -> None:
    push_from_another_machine(tmp_path=tmp_path)
    before = git("rev-parse", "HEAD", cwd=repo).strip()
    path = write_task(work=repo)
    result = sync(paths=[path], message="task T1", wait_seconds=PUSH_WAIT_SECONDS)
    assert (result.committed, result.pushed) == (True, False)
    assert "autosave" in result.reason
    assert git("rev-parse", "HEAD~1", cwd=repo).strip() == before
    assert "tasks/T1.md" not in remote_files(work=repo)
    assert not (repo / "elsewhere.txt").exists()


def test_a_refused_push_runs_the_autosave_and_lands(repo: Path, tmp_path: Path) -> None:
    log = configure_autosave(repo=repo, tmp_path=tmp_path, body=AUTOSAVE)
    push_from_another_machine(tmp_path=tmp_path)
    path = write_task(work=repo)
    result = sync(paths=[path], message="task T1", wait_seconds=PUSH_WAIT_SECONDS)
    assert result.pushed, result.reason
    assert {"tasks/T1.md", "elsewhere.txt"} <= set(remote_files(work=repo).split())
    assert log.read_text() == "run\n"


def test_an_accepted_push_leaves_the_autosave_alone(repo: Path, tmp_path: Path) -> None:
    log = configure_autosave(repo=repo, tmp_path=tmp_path, body=AUTOSAVE)
    path = write_task(work=repo)
    assert sync(paths=[path], message="task T1", wait_seconds=PUSH_WAIT_SECONDS).pushed
    assert not log.exists()


def test_an_autosave_that_exits_0_without_syncing_is_not_called_pushed(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("spine.task.push.TASK_PUSH_RECOVERY_WAIT_SECONDS", 0)
    log = configure_autosave(repo=repo, tmp_path=tmp_path, body="exit 0")
    push_from_another_machine(tmp_path=tmp_path)
    write_task(work=repo)
    git("add", "tasks/T1.md", cwd=repo)
    git("commit", "--quiet", "-m", "T1", cwd=repo)
    outcome = push(root=repo)
    assert (outcome.pushed, outcome.recovered) == (False, False)
    assert log.read_text() == "run\n" * TASK_PUSH_RECOVERY_ATTEMPTS


def test_a_push_waits_for_an_autosave_that_is_already_running(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The configured command finds the lock held and does nothing; the other run syncs."""
    configure_autosave(repo=repo, tmp_path=tmp_path, body="exit 0")
    push_from_another_machine(tmp_path=tmp_path)
    write_task(work=repo)
    git("add", "tasks/T1.md", cwd=repo)
    git("commit", "--quiet", "-m", "T1", cwd=repo)

    def other_run_finishes(_: float) -> None:
        subprocess.run(["sh", "-c", AUTOSAVE], cwd=repo, check=True)

    monkeypatch.setattr("spine.task.push.time.sleep", other_run_finishes)
    outcome = push(root=repo)
    assert (outcome.pushed, outcome.recovered) == (True, True)


def test_a_push_that_fails_for_another_reason_leaves_the_autosave_alone(
    repo: Path, tmp_path: Path
) -> None:
    log = configure_autosave(repo=repo, tmp_path=tmp_path, body=AUTOSAVE)
    git("remote", "set-url", "origin", str(tmp_path / "gone.git"), cwd=repo)
    outcome = push(root=repo)
    assert (outcome.pushed, outcome.behind) == (False, False)
    assert outcome.reason
    assert not log.exists()


@pytest.mark.parametrize(
    "settings",
    ["{not json", json.dumps({"push_rejected_command": ["~no-such-user-here/autosave"]})],
)
def test_unusable_settings_leave_a_refused_push_refused(
    repo: Path, tmp_path: Path, settings: str
) -> None:
    configure_autosave(repo=repo, tmp_path=tmp_path, body=AUTOSAVE)
    (claude_config_dir() / "task-runner.json").write_text(settings)
    push_from_another_machine(tmp_path=tmp_path)
    write_task(work=repo)
    git("add", "tasks/T1.md", cwd=repo)
    git("commit", "--quiet", "-m", "T1", cwd=repo)
    outcome = push(root=repo)
    assert (outcome.pushed, outcome.behind) == (False, True)


def test_a_task_added_while_a_rebase_hides_the_last_one_gets_a_new_id(repo: Path) -> None:
    """Mid-rebase, the file of a commit not replayed yet is missing from disk."""
    store = TaskStore(tasks_dir=repo / "tasks")
    first = store.add(title="First", request="a", source="later", wait_push_seconds=10)
    store.path_for(task_id=first.task_id).unlink()
    second = store.add(title="Second", request="b", source="later", wait_push_seconds=10)
    assert (first.task_id, second.task_id) == ("T1", "T2")
    assert "spine-last-task-id" not in git("status", "--short", cwd=repo)


def test_an_edit_during_a_rebase_reads_the_task_after_it(repo: Path) -> None:
    """Mid-rebase, a task changed by a commit not replayed yet has its older text on disk."""
    store = TaskStore(tasks_dir=repo / "tasks")
    task_id = store.add(title="First", request="a", source="later").task_id
    path, rebase = store.path_for(task_id=task_id), repo / ".git" / "rebase-merge"
    older = path.read_text()
    newer = store.update(task_id=task_id, priority="high")
    assert newer.priority == "high"
    changed = path.read_text()
    rebase.mkdir()
    path.write_text(older)

    def finish_the_rebase() -> None:
        path.write_text(changed)
        rebase.rmdir()

    finisher = threading.Timer(0.3, finish_the_rebase)
    finisher.start()
    edited = store.update(task_id=task_id, due="2026-12-31")
    finisher.join()
    assert (edited.priority, edited.due) == ("high", "2026-12-31")


def test_an_unreadable_last_id_falls_back_to_the_files(repo: Path) -> None:
    store = TaskStore(tasks_dir=repo / "tasks")
    store.add(title="First", request="a", source="later", wait_push_seconds=10)
    (repo / ".git" / "spine-last-task-id-T").write_text("not a number")
    second = store.add(title="Second", request="b", source="later", wait_push_seconds=10)
    assert second.task_id == "T2"


def test_a_last_id_that_cannot_be_written_does_not_stop_the_save(repo: Path) -> None:
    (repo / ".git" / "spine-last-task-id-T").mkdir()
    store = TaskStore(tasks_dir=repo / "tasks")
    assert store.add(title="First", request="a", source="later").task_id == "T1"


def test_a_write_during_a_short_rebase_is_committed_after_it(repo: Path) -> None:
    rebase = repo / ".git" / "rebase-merge"
    rebase.mkdir()
    finisher = threading.Timer(0.3, rebase.rmdir)
    finisher.start()
    path = write_task(work=repo)
    result = sync(paths=[path], message="task T1", wait_seconds=PUSH_WAIT_SECONDS)
    finisher.join()
    assert result.pushed, result.reason


@pytest.mark.parametrize("marker", ["rebase-merge", "rebase-apply", "MERGE_HEAD"])
def test_rebase_or_merge_in_progress_skips_the_commit(
    repo: Path, marker: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sync_module, "TASK_REBASE_WAIT_SECONDS", 0.05)
    git_dir = repo / ".git"
    if marker == "MERGE_HEAD":
        (git_dir / marker).write_text(git("rev-parse", "HEAD", cwd=repo))
    else:
        (git_dir / marker).mkdir()
    before = git("rev-parse", "HEAD", cwd=repo).strip()
    path = write_task(work=repo)
    result = sync(paths=[path], message="task T1", wait_seconds=PUSH_WAIT_SECONDS)
    assert (result.committed, result.pushed) == (False, False)
    assert marker in result.reason
    assert git("rev-parse", "HEAD", cwd=repo).strip() == before
    assert "tasks/T1.md" not in git("diff", "--cached", "--name-only", cwd=repo)


def test_not_a_git_repo_does_nothing(tmp_path: Path) -> None:
    loose = tmp_path / "loose"
    loose.mkdir()
    path = loose / "T1.md"
    path.write_text("---\nid: T1\n---\n")
    result = sync(paths=[path], message="task T1", wait_seconds=PUSH_WAIT_SECONDS)
    assert (result.committed, result.pushed, result.in_repo) == (False, False, False)
    assert "not inside a git repo" in result.reason


def test_unchanged_file_makes_no_commit(repo: Path) -> None:
    path = write_task(work=repo)
    sync(paths=[path], message="first", wait_seconds=PUSH_WAIT_SECONDS)
    result = sync(paths=[path], message="again", wait_seconds=PUSH_WAIT_SECONDS)
    assert (result.committed, result.pushed) == (False, False)


def test_index_lock_is_retried_until_released(repo: Path) -> None:
    lock = repo / ".git" / "index.lock"
    lock.write_text("")
    releaser = threading.Timer(0.3, lock.unlink)
    releaser.start()
    path = write_task(work=repo)
    result = sync(paths=[path], message="task T1", wait_seconds=PUSH_WAIT_SECONDS)
    releaser.join()
    assert result.committed, result.reason


def test_index_lock_that_stays_gives_up_after_three_retries(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sync_module, "TASK_SYNC_INDEX_LOCK_RETRY_SECONDS", 0.01)
    (repo / ".git" / "index.lock").write_text("")
    path = write_task(work=repo)
    result = sync(paths=[path], message="task T1", wait_seconds=PUSH_WAIT_SECONDS)
    assert (result.committed, result.pushed) == (False, False)
    assert "index.lock" in result.reason


def test_zero_wait_pushes_in_the_background(repo: Path) -> None:
    path = write_task(work=repo)
    result = sync(paths=[path], message="task T1", wait_seconds=0)
    assert (result.committed, result.pushed, result.push_started) == (True, False, True)
    deadline = time.monotonic() + BACKGROUND_PUSH_DEADLINE_SECONDS
    while "tasks/T1.md" not in remote_files(work=repo):
        assert time.monotonic() < deadline, "background push never landed"
        time.sleep(0.1)


def test_store_add_can_wait_for_the_push(repo: Path) -> None:
    store = TaskStore(tasks_dir=repo / "tasks")
    task = store.add(title="Capture", request="c", source="later", wait_push_seconds=10)
    assert store.last_sync is not None and store.last_sync.pushed, store.last_sync
    assert f"tasks/{task.task_id}.md" in remote_files(work=repo)
    store.update(task_id=task.task_id, step="working")
    assert store.last_sync.committed and store.last_sync.push_started
