"""`spine taskfresh run`: fill fields from the worktree registry and a fake `gh`, move steps,
record disagreements, and write the audit. Never calls the real gh."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from spine.cli import main
from spine.task.model import Task, render_task
from spine.task.store import TaskStore
from spine.taskfresh.run import FreshReport, run_fresh
from spine.taskfresh.sources import ticket_from_branch

REPO_URL = "https://github.com/suno-ai/glockenspiel/pull/"


class FakeGh:
    """Answers `gh pr list --head <branch>` from a dict; None means gh failed."""

    def __init__(self, *, by_branch: dict[str, list[dict] | None]) -> None:
        self.by_branch = by_branch
        self.calls: list[tuple[tuple[str, ...], Path | None]] = []

    def __call__(self, *, arguments: Sequence[str], cwd: Path | None) -> str | None:
        self.calls.append((tuple(arguments), cwd))
        branch = arguments[arguments.index("--head") + 1]
        listed = self.by_branch.get(branch, [])
        return None if listed is None else json.dumps(listed)


def pull_request(*, number: int, state: str, title: str = "feat: thing") -> dict:
    return {
        "number": number,
        "state": state,
        "url": f"{REPO_URL}{number}",
        "title": title,
        "mergedAt": "2026-12-08T10:00:00Z" if state == "MERGED" else None,
    }


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SPINE_HOME", str(tmp_path / "spine-home"))
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tmp_path / "tasks"))
    monkeypatch.setenv("SPINE_CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    monkeypatch.setenv("SPINE_WORKTREE_NOTES", str(tmp_path / "worktree-notes.json"))
    monkeypatch.delenv("SPINE_TASK_PREFIX", raising=False)
    return tmp_path


@pytest.fixture
def store() -> TaskStore:
    return TaskStore()


def write_registry(*, tmp_path: Path, rows: dict[str, dict]) -> Path:
    path = tmp_path / "worktree-notes.json"
    path.write_text(json.dumps(rows), encoding="utf-8")
    return path


def make_worktree(*, tmp_path: Path, name: str) -> Path:
    worktree = tmp_path / "dev" / name
    worktree.mkdir(parents=True)
    return worktree


def stored(*, store: TaskStore, task_id: str) -> Task:
    task = store.get(task_id=task_id)
    assert task is not None
    return task


def set_updated_at(*, store: TaskStore, task_id: str, stamp: datetime) -> None:
    aged = stored(store=store, task_id=task_id).with_fields(fields={"updated_at": stamp.isoformat(timespec="seconds")})
    store.path_for(task_id=task_id).write_text(render_task(task=aged), encoding="utf-8")


def fresh(
    *, store: TaskStore, tmp_path: Path, gh: FakeGh, is_dry_run: bool = False
) -> tuple[FreshReport, list[str]]:
    logged: list[str] = []
    report = run_fresh(
        store=store,
        registry_path=tmp_path / "worktree-notes.json",
        runner=gh,
        now=datetime.now().astimezone(),
        is_dry_run=is_dry_run,
        log=logged.append,
    )
    return report, logged


def test_fills_empty_fields_from_registry_and_github(store: TaskStore, tmp_path: Path) -> None:
    worktree = make_worktree(tmp_path=tmp_path, name="glockenspiel-chris-feat-remix")
    task = store.add(title="Remix default", request="r", source="later")
    store.update(task_id=task.task_id, worktree=str(worktree), step="working")
    write_registry(
        tmp_path=tmp_path,
        rows={str(worktree): {"branch": "chris/feat/remix", "pr": 41, "note": "n"}},
    )
    gh = FakeGh(
        by_branch={"chris/feat/remix": [pull_request(number=41, state="OPEN", title="COP-212 x")]}
    )

    report, logged = fresh(store=store, tmp_path=tmp_path, gh=gh)

    updated = stored(store=store, task_id=task.task_id)
    assert updated.branch == "chris/feat/remix"
    assert updated.pr == f"{REPO_URL}41"
    assert updated.ticket == "COP-212"
    assert updated.step == "in_review"
    assert "taskfresh: filled branch from worktree registry" in updated.section(name="Log")
    assert gh.calls == [
        (
            (
                "pr",
                "list",
                "--head",
                "chris/feat/remix",
                "--state",
                "all",
                "--json",
                "number,state,url,title,mergedAt",
            ),
            worktree,
        )
    ]
    assert report.mismatches == ()
    assert logged == []


def test_merged_pull_request_marks_task_done(store: TaskStore, tmp_path: Path) -> None:
    worktree = make_worktree(tmp_path=tmp_path, name="spine-chris-fix-x")
    task = store.add(title="Fix x", request="r", source="later")
    store.update(task_id=task.task_id, worktree=str(worktree), branch="chris/fix/x", step="go")
    gh = FakeGh(by_branch={"chris/fix/x": [pull_request(number=7, state="MERGED")]})

    fresh(store=store, tmp_path=tmp_path, gh=gh)

    assert stored(store=store, task_id=task.task_id).step == "done"


def test_never_overwrites_and_records_the_disagreement(store: TaskStore, tmp_path: Path) -> None:
    worktree = make_worktree(tmp_path=tmp_path, name="repo-chris-feat-y")
    task = store.add(title="Y", request="r", source="later")
    store.update(
        task_id=task.task_id,
        worktree=str(worktree),
        branch="chris/feat/y-old",
        ticket="EA-9",
        step="working",
    )
    write_registry(tmp_path=tmp_path, rows={str(worktree): {"branch": "chris/feat/y", "pr": 3}})
    gh = FakeGh(
        by_branch={"chris/feat/y-old": [pull_request(number=3, state="OPEN", title="COP-1 y")]}
    )

    report, _ = fresh(store=store, tmp_path=tmp_path, gh=gh)

    updated = stored(store=store, task_id=task.task_id)
    assert updated.branch == "chris/feat/y-old"
    assert updated.ticket == "EA-9"
    rendered = [mismatch.render() for mismatch in report.mismatches]
    assert f"{task.task_id} branch: task has `chris/feat/y-old`, worktree registry has " + (
        "`chris/feat/y`"
    ) in rendered
    assert f"{task.task_id} ticket: task has `EA-9`, pull request title has `COP-1`" in rendered
    audit = (store.tasks_dir / "_audit.md").read_text(encoding="utf-8")
    assert "## Mismatches with GitHub or the worktree registry (2)" in audit
    assert "task has `chris/feat/y-old`" in audit


def test_gh_failure_logs_one_line_and_skips_github(store: TaskStore, tmp_path: Path) -> None:
    worktree = make_worktree(tmp_path=tmp_path, name="repo-chris-feat-z")
    task = store.add(title="Z", request="r", source="later")
    store.update(task_id=task.task_id, worktree=str(worktree), branch="chris/feat/z", step="working")
    write_registry(tmp_path=tmp_path, rows={})
    gh = FakeGh(by_branch={"chris/feat/z": None})

    report, logged = fresh(store=store, tmp_path=tmp_path, gh=gh)

    assert len(logged) == 1
    assert task.task_id in logged[0] and "gh failed" in logged[0]
    assert stored(store=store, task_id=task.task_id).step == "working"
    assert any("GitHub skipped" in note for note in report.not_checked)


def test_audit_lists_stale_and_unmoved_tasks(store: TaskStore, tmp_path: Path) -> None:
    now = datetime.now().astimezone()
    stale = store.add(title="Stale one", request="r", source="later")
    store.update(task_id=stale.task_id, step="working")
    set_updated_at(store=store, task_id=stale.task_id, stamp=now - timedelta(hours=30))
    unmoved = store.add(title="Old idea", request="r", source="later")
    set_updated_at(store=store, task_id=unmoved.task_id, stamp=now - timedelta(days=9))
    fresh_task = store.add(title="Fresh", request="r", source="later")
    store.update(task_id=fresh_task.task_id, step="working")

    report, _ = fresh(store=store, tmp_path=tmp_path, gh=FakeGh(by_branch={}))

    assert [aged.task.task_id for aged in report.stale] == [stale.task_id]
    assert [aged.task.task_id for aged in report.unmoved] == [unmoved.task_id]
    audit = report.audit_path.read_text(encoding="utf-8")
    assert f"- {stale.task_id} · Stale one · step working" in audit
    assert f"- {unmoved.task_id} · Old idea · step saved" in audit
    assert "(9 days ago)" in audit
    assert fresh_task.task_id not in audit


def test_dry_run_writes_nothing(store: TaskStore, tmp_path: Path) -> None:
    worktree = make_worktree(tmp_path=tmp_path, name="repo-chris-feat-d")
    task = store.add(title="D", request="r", source="later")
    store.update(task_id=task.task_id, worktree=str(worktree))
    write_registry(tmp_path=tmp_path, rows={str(worktree): {"branch": "chris/feat/d"}})
    before = store.path_for(task_id=task.task_id).read_text(encoding="utf-8")

    report, _ = fresh(store=store, tmp_path=tmp_path, gh=FakeGh(by_branch={}), is_dry_run=True)

    assert [plan.fields for plan in report.changed] == [{"branch": "chris/feat/d"}]
    assert store.path_for(task_id=task.task_id).read_text(encoding="utf-8") == before
    assert not report.audit_path.exists()


def test_removed_worktree_asks_gh_from_the_checkout_it_came_from(
    store: TaskStore, tmp_path: Path
) -> None:
    checkout = make_worktree(tmp_path=tmp_path, name="glockenspiel")
    (checkout / ".git").mkdir()
    gone = tmp_path / "dev" / "glockenspiel-chris-feat-gone"
    task = store.add(title="Gone", request="r", source="later")
    store.update(task_id=task.task_id, worktree=str(gone), branch="chris/feat/gone")
    gh = FakeGh(by_branch={"chris/feat/gone": [pull_request(number=9, state="MERGED")]})

    fresh(store=store, tmp_path=tmp_path, gh=gh)

    assert gh.calls[0][1] == checkout
    assert stored(store=store, task_id=task.task_id).step == "done"


def test_closed_tasks_are_left_alone(store: TaskStore, tmp_path: Path) -> None:
    worktree = make_worktree(tmp_path=tmp_path, name="repo-chris-feat-c")
    task = store.add(title="C", request="r", source="later")
    store.update(task_id=task.task_id, worktree=str(worktree), branch="b", step="dropped")
    gh = FakeGh(by_branch={"b": [pull_request(number=1, state="MERGED")]})

    fresh(store=store, tmp_path=tmp_path, gh=gh)

    assert gh.calls == []
    assert stored(store=store, task_id=task.task_id).step == "dropped"


@pytest.mark.parametrize(
    ("branch", "expected"),
    [
        ("chris/feat/cop-212-remix", "COP-212"),
        ("chris/feat/COP-212-remix", "COP-212"),
        ("chris/fix/radio-and-persona-500s", ""),
        ("chris/feat/access-follow-graph", ""),
    ],
)
def test_ticket_from_branch(branch: str, expected: str) -> None:
    assert ticket_from_branch(branch=branch) == expected


def test_cli_run_reports_and_writes_audit(
    store: TaskStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store.add(title="Anything", request="r", source="later")
    write_registry(tmp_path=tmp_path, rows={})
    monkeypatch.setattr("spine.taskfresh.default_gh_runner", FakeGh(by_branch={}))

    code = main(["taskfresh", "run"])

    output = capsys.readouterr().out
    assert code == 0
    assert "1 open tasks checked, 0 changed" in output
    assert (store.tasks_dir / "_audit.md").is_file()
    assert store.all()[0].task_id == "T1"
