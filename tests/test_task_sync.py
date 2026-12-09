"""sync against a temporary git repo with a bare remote. Never touches ~/dev/docs."""

from __future__ import annotations

import importlib
import subprocess
import threading
import time
from pathlib import Path

import pytest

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


def test_rejected_push_keeps_the_commit_local_and_never_rebases(repo: Path, tmp_path: Path) -> None:
    other = tmp_path / "other"
    git("clone", "--quiet", str(tmp_path / "remote.git"), str(other), cwd=tmp_path)
    (other / "elsewhere.txt").write_text("pushed from another machine\n")
    git("add", "elsewhere.txt", cwd=other)
    git("commit", "--quiet", "-m", "elsewhere", cwd=other)
    git("push", "--quiet", cwd=other)
    before = git("rev-parse", "HEAD", cwd=repo).strip()
    path = write_task(work=repo)
    result = sync(paths=[path], message="task T1", wait_seconds=PUSH_WAIT_SECONDS)
    assert result.committed
    assert result.pushed is False
    assert "autosave" in result.reason
    assert git("rev-parse", "HEAD~1", cwd=repo).strip() == before
    assert not (repo / "elsewhere.txt").exists()
    assert "tasks/T1.md" not in remote_files(work=repo)


@pytest.mark.parametrize("marker", ["rebase-merge", "rebase-apply", "MERGE_HEAD"])
def test_rebase_or_merge_in_progress_skips_the_commit(repo: Path, marker: str) -> None:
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
