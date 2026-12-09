"""`spine taskfresh run`: fill fields from the worktree registry and a fake `gh`, move steps,
record disagreements, and write the audit. Never calls the real gh."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from spine.cli import main
from spine.task.model import Task, render_task
from spine.task.store import TaskStore
from spine.taskfresh.run import FreshReport, run_fresh
from spine.taskfresh.sources import ticket_from_branch, ticket_from_title

REPO_URL = "https://github.com/example-org/example-repo/pull/"


class FakeGh:
    """Answers `gh pr list --head <branch>` and `gh pr view <url>` from dicts; None means gh
    failed."""

    def __init__(
        self,
        *,
        by_branch: dict[str, list[dict] | None],
        by_url: dict[str, dict] | None = None,
    ) -> None:
        self.by_branch = by_branch
        self.by_url = by_url or {}
        self.calls: list[tuple[tuple[str, ...], Path | None]] = []

    def __call__(self, *, arguments: Sequence[str], cwd: Path | None) -> str | None:
        self.calls.append((tuple(arguments), cwd))
        if arguments[1] == "view":
            viewed = self.by_url.get(arguments[2])
            return None if viewed is None else json.dumps(viewed)
        branch = arguments[arguments.index("--head") + 1]
        listed = self.by_branch.get(branch, [])
        return None if listed is None else json.dumps(listed)


def github_stamp(*, moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def pull_request(
    *, number: int, state: str, title: str = "feat: thing", merged_at: str | None = None
) -> dict:
    """A gh JSON row. A merged one merged a minute from now unless told otherwise, so it is
    never older than a task the test just created."""
    if state == "MERGED" and merged_at is None:
        merged_at = github_stamp(moment=datetime.now() + timedelta(minutes=1))
    return {
        "number": number,
        "state": state,
        "url": f"{REPO_URL}{number}",
        "title": title,
        "mergedAt": merged_at,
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
    assert [mismatch.render() for mismatch in report.mismatches] == [
        f"{task.task_id} worktree: task has `{worktree}`, worktree registry has `no entry`"
    ]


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
    for name in ("glock", "glockenspiel"):
        (make_worktree(tmp_path=tmp_path, name=name) / ".git").mkdir()
    checkout = make_worktree(tmp_path=tmp_path, name="glockenspiel-chris")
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
        ("chris/fix/utf-8-decoding", ""),
        ("chris/fix/UTF-8-then-COP-7", "COP-7"),
    ],
)
def test_ticket_from_branch(branch: str, expected: str) -> None:
    assert ticket_from_branch(branch=branch) == expected


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("COP-212 remix default", "COP-212"),
        ("fix: SHA-256 check and ISO-8601 dates", ""),
        ("fix: UTF-8 names (EA-40)", "EA-40"),
    ],
)
def test_ticket_from_title_skips_standards(title: str, expected: str) -> None:
    assert ticket_from_title(title=title) == expected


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


def test_pull_request_merged_before_the_task_neither_closes_nor_fills_it(
    store: TaskStore, tmp_path: Path
) -> None:
    worktree = make_worktree(tmp_path=tmp_path, name="repo-chris-feat-reused")
    task = store.add(title="Reused branch", request="r", source="later")
    store.update(task_id=task.task_id, worktree=str(worktree), step="working")
    write_registry(
        tmp_path=tmp_path, rows={str(worktree): {"branch": "chris/feat/reused", "pr": 12}}
    )
    an_hour_ago = github_stamp(moment=datetime.now() - timedelta(hours=1))
    gh = FakeGh(
        by_branch={
            "chris/feat/reused": [
                pull_request(number=12, state="MERGED", title="COP-5 old", merged_at=an_hour_ago)
            ]
        }
    )

    report, _ = fresh(store=store, tmp_path=tmp_path, gh=gh)

    updated = stored(store=store, task_id=task.task_id)
    assert updated.step == "working"
    assert updated.pr == ""
    assert updated.ticket == ""
    assert updated.branch == "chris/feat/reused"
    assert [mismatch.render() for mismatch in report.mismatches] == [
        f"{task.task_id} step: task has `working`, GitHub has "
        + "`#12 merged before the task was created`"
    ]


@pytest.mark.parametrize("step", ["needs_you", "go"])
def test_open_pull_request_moves_only_a_working_task(
    store: TaskStore, tmp_path: Path, step: str
) -> None:
    worktree = make_worktree(tmp_path=tmp_path, name="repo-chris-feat-open")
    task = store.add(title="Open", request="r", source="later")
    store.update(task_id=task.task_id, worktree=str(worktree), branch="chris/feat/open", step=step)
    gh = FakeGh(by_branch={"chris/feat/open": [pull_request(number=4, state="OPEN")]})

    fresh(store=store, tmp_path=tmp_path, gh=gh)

    updated = stored(store=store, task_id=task.task_id)
    assert updated.step == step
    assert updated.pr == f"{REPO_URL}4"


def test_task_named_pull_request_wins_over_a_newer_open_one(
    store: TaskStore, tmp_path: Path
) -> None:
    worktree = make_worktree(tmp_path=tmp_path, name="repo-chris-feat-two")
    task = store.add(title="Two", request="r", source="later")
    store.update(
        task_id=task.task_id, worktree=str(worktree), branch="chris/feat/two", pr="#5", step="working"
    )
    gh = FakeGh(
        by_branch={
            "chris/feat/two": [
                pull_request(number=8, state="OPEN"),
                pull_request(number=5, state="MERGED"),
            ]
        }
    )

    fresh(store=store, tmp_path=tmp_path, gh=gh)

    assert stored(store=store, task_id=task.task_id).step == "done"


def test_named_pull_request_missing_from_github_is_a_mismatch(
    store: TaskStore, tmp_path: Path
) -> None:
    worktree = make_worktree(tmp_path=tmp_path, name="repo-chris-feat-gone-pr")
    task = store.add(title="Missing PR", request="r", source="later")
    store.update(
        task_id=task.task_id, worktree=str(worktree), branch="chris/feat/m", pr="#3", step="working"
    )
    gh = FakeGh(by_branch={"chris/feat/m": [pull_request(number=4, state="OPEN")]})

    report, _ = fresh(store=store, tmp_path=tmp_path, gh=gh)

    assert stored(store=store, task_id=task.task_id).step == "working"
    assert f"{task.task_id} pr: task has `#3`, GitHub has `#4`" in [
        mismatch.render() for mismatch in report.mismatches
    ]


def test_pull_request_closed_without_merge_is_a_mismatch(store: TaskStore, tmp_path: Path) -> None:
    worktree = make_worktree(tmp_path=tmp_path, name="repo-chris-feat-closed")
    task = store.add(title="Closed", request="r", source="later")
    store.update(task_id=task.task_id, worktree=str(worktree), branch="chris/feat/k", step="working")
    gh = FakeGh(by_branch={"chris/feat/k": [pull_request(number=6, state="CLOSED")]})

    report, _ = fresh(store=store, tmp_path=tmp_path, gh=gh)

    assert stored(store=store, task_id=task.task_id).step == "working"
    step_mismatches = [m.render() for m in report.mismatches if m.field_name == "step"]
    assert len(step_mismatches) == 1
    assert "closed without merging" in step_mismatches[0]


def test_write_replans_against_the_task_on_disk(store: TaskStore, tmp_path: Path) -> None:
    worktree = make_worktree(tmp_path=tmp_path, name="repo-chris-feat-race")
    task = store.add(title="Race", request="r", source="later")
    store.update(task_id=task.task_id, worktree=str(worktree), step="working")
    write_registry(tmp_path=tmp_path, rows={str(worktree): {"branch": "chris/feat/race"}})
    listing = FakeGh(by_branch={"chris/feat/race": []})

    def edits_during_the_gh_call(*, arguments: Sequence[str], cwd: Path | None) -> str | None:
        store.update(task_id=task.task_id, branch="chris/feat/set-meanwhile")
        return listing(arguments=arguments, cwd=cwd)

    report, _ = fresh(store=store, tmp_path=tmp_path, gh=edits_during_the_gh_call)

    assert [plan.fields for plan in report.changed] == [{"branch": "chris/feat/race"}]
    assert stored(store=store, task_id=task.task_id).branch == "chris/feat/set-meanwhile"


def test_audit_reflects_the_tasks_after_this_runs_writes(
    store: TaskStore, tmp_path: Path
) -> None:
    worktree = make_worktree(tmp_path=tmp_path, name="repo-chris-feat-late")
    task = store.add(title="Late", request="r", source="later")
    store.update(task_id=task.task_id, worktree=str(worktree), branch="chris/feat/late", step="working")
    set_updated_at(
        store=store, task_id=task.task_id, stamp=datetime.now().astimezone() - timedelta(days=9)
    )
    gh = FakeGh(by_branch={"chris/feat/late": [pull_request(number=2, state="OPEN")]})

    report, _ = fresh(store=store, tmp_path=tmp_path, gh=gh)

    assert stored(store=store, task_id=task.task_id).step == "in_review"
    assert report.stale == ()
    assert report.unmoved == ()
    assert task.task_id not in report.audit_path.read_text(encoding="utf-8").split("## Stale")[1]


def test_audit_is_not_rewritten_when_only_the_timestamp_changes(
    store: TaskStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.add(title="Quiet", request="r", source="later")
    write_registry(tmp_path=tmp_path, rows={})
    synced: list[tuple[Path, ...]] = []
    monkeypatch.setattr(
        "spine.taskfresh.run.sync",
        lambda *, paths, message, wait_seconds: synced.append(tuple(paths)),
    )

    first, _ = fresh(store=store, tmp_path=tmp_path, gh=FakeGh(by_branch={}))
    first_bytes = first.audit_path.read_bytes()
    second, _ = fresh(store=store, tmp_path=tmp_path, gh=FakeGh(by_branch={}))

    assert first.is_audit_written is True
    assert second.is_audit_written is False
    assert second.audit_path.read_bytes() == first_bytes
    assert synced == [(first.audit_path,)]


def test_task_with_only_a_pull_request_url_is_looked_up_by_url(
    store: TaskStore, tmp_path: Path
) -> None:
    url = f"{REPO_URL}77"
    task = store.add(title="URL only", request="r", source="later")
    store.update(task_id=task.task_id, pr=url, step="in_review")
    write_registry(tmp_path=tmp_path, rows={})
    gh = FakeGh(by_branch={}, by_url={url: pull_request(number=77, state="MERGED")})

    fresh(store=store, tmp_path=tmp_path, gh=gh)

    assert gh.calls == [(("pr", "view", url, "--json", "number,state,url,title,mergedAt"), None)]
    assert stored(store=store, task_id=task.task_id).step == "done"
