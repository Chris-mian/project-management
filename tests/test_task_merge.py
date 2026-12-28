"""Merging one task file edited on two machines, directly and through a real git rebase."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from spine.task.merge import merge_task_texts
from spine.task.model import parse_task
from spine.taskrun.api import is_runner_carried

DUPLICATE = "- [ ] The run stopped: /w/t65 already exists"


def _task(*, step: str, updated_at: str, extra: str = "", sections: dict[str, str]) -> str:
    head = f"---\nid: T65\ntitle: Finish it\nstep: {step}\n{extra}updated_at: {updated_at}\n---\n"
    body = "".join(f"## {name}\n{text}\n\n" for name, text in sections.items())
    return head + body


BASE = _task(
    step="needs_you",
    updated_at="2026-12-17T23:00:00+00:00",
    sections={
        "Result so far": "",
        "Needs you": f"{DUPLICATE}\n{DUPLICATE}",
        "Log": "- 2026-12-17T22:59:00+00:00 asked\n- 2026-12-17T23:00:00+00:00 run failed",
    },
)
LAPTOP = _task(
    step="working",
    updated_at="2026-12-17T18:11:32-05:00",
    extra="pr: 69803\n",
    sections={
        "Result so far": "",
        "Needs you": "- [x] Delete the folder? — answer: not needed",
        "Log": "- 2026-12-17T22:59:00+00:00 asked\n- 2026-12-17T23:00:00+00:00 run failed\n"
        + "- 2026-12-17T18:03:52-05:00 folded questions",
    },
)
DEVBOX = _task(
    step="in_review",
    updated_at="2026-12-17T23:12:52+00:00",
    extra="worktree: /w/t65\n",
    sections={
        "Result so far": "Already merged as #69803.",
        "Needs you": f"{DUPLICATE}\n{DUPLICATE}\n{DUPLICATE}",
        "Log": "- 2026-12-17T22:59:00+00:00 asked\n- 2026-12-17T23:00:00+00:00 run failed\n"
        + "- 2026-12-17T23:11:47+00:00 run started\n- 2026-12-17T23:12:52+00:00 run finished",
    },
)


def test_both_machines_edits_merge_without_a_conflict() -> None:
    merged = merge_task_texts(base=BASE, ours=LAPTOP, theirs=DEVBOX)
    assert merged is not None and "<<<<<<<" not in merged
    task = parse_task(text=merged)
    assert task.step == "in_review", "the side updated last decides the step"
    assert task.field(key="worktree") == "/w/t65"
    assert task.field(key="pr") == "69803", "a key only the older side set is kept"
    assert task.section(name="Result so far") == "Already merged as #69803."
    assert task.questions() == ((True, "Delete the folder? — answer: not needed"),)
    assert task.section(name="Log").splitlines() == [
        "- 2026-12-17T22:59:00+00:00 asked",
        "- 2026-12-17T23:00:00+00:00 run failed",
        "- 2026-12-17T18:03:52-05:00 folded questions",
        "- 2026-12-17T23:11:47+00:00 run started",
        "- 2026-12-17T23:12:52+00:00 run finished",
    ]


def test_the_merge_does_not_depend_on_which_side_is_ours() -> None:
    one = parse_task(text=merge_task_texts(base=BASE, ours=LAPTOP, theirs=DEVBOX) or "")
    two = parse_task(text=merge_task_texts(base=BASE, ours=DEVBOX, theirs=LAPTOP) or "")
    assert one.fields == two.fields
    for name in ("Result so far", "Needs you", "Log"):
        assert one.section(name=name) == two.section(name=name)


def test_a_session_keeps_a_task_the_runner_was_carding_when_they_sync() -> None:
    before = "2026-12-28T10:00:00-05:00"
    base = _task(
        step="saved",
        updated_at=before,
        extra="source: import\nbacklog: yes\nrun: background\nrunner_state: preparing\n",
        sections={"Card": ""},
    )
    laptop = _task(
        step="card_ready",
        updated_at="2026-12-28T10:01:00-05:00",
        extra="source: import\nbacklog: yes\nrun: background\nrunner_state: preparing\n"
        + "session_claim: c1\n",
        sections={"Card": "Goal: the session's"},
    )
    devbox = _task(
        step="card_ready",
        updated_at="2026-12-28T10:02:00-05:00",
        extra="source: import\nbacklog: yes\nrun: background\nrunner_state:\nprepared_by: runner\n"
        + "runner_claim_seen:\n",
        sections={"Card": "Goal: the runner's"},
    )
    for ours, theirs in ((laptop, devbox), (devbox, laptop)):
        merged = merge_task_texts(base=base, ours=ours, theirs=theirs)
        assert merged is not None
        task = parse_task(text=merged)
        assert not is_runner_carried(task=task)


@pytest.mark.parametrize("line", ["priority: high\n", "size: small\n"])
@pytest.mark.parametrize("renamed_later", [True, False])
def test_a_key_removed_on_one_side_stays_removed(line: str, renamed_later: bool) -> None:
    early, late = "2026-12-17T23:00:00+00:00", "2026-12-17T23:05:00+00:00"
    base = _task(step="saved", updated_at=early, extra=line, sections={})
    removed = _task(step="saved", updated_at=early if renamed_later else late, sections={})
    renamed = _task(
        step="saved", updated_at=late if renamed_later else early, extra=line, sections={}
    ).replace("title: Finish it", "title: Renamed")
    for ours, theirs in ((removed, renamed), (renamed, removed)):
        merged = merge_task_texts(base=base, ours=ours, theirs=theirs)
        assert merged is not None
        assert "title: Renamed\n" in merged
        assert line.split(":")[0] + ":" not in merged


def test_a_question_answered_on_one_side_stays_answered() -> None:
    base = _task(
        step="needs_you",
        updated_at="2026-12-17T10:00:00+00:00",
        sections={"Needs you": "- [ ] Which env?"},
    )
    answered = _task(
        step="working",
        updated_at="2026-12-17T11:00:00+00:00",
        sections={"Needs you": "- [x] Which env? — answer: prod"},
    )
    asked_more = _task(
        step="needs_you",
        updated_at="2026-12-17T12:00:00+00:00",
        sections={"Needs you": "- [ ] Which env?\n- [ ] Which region?"},
    )
    merged = parse_task(text=merge_task_texts(base=base, ours=answered, theirs=asked_more) or "")
    assert merged.questions() == (
        (True, "Which env? — answer: prod"),
        (False, "Which region?"),
    )


def test_a_file_that_is_not_a_task_is_left_to_git() -> None:
    assert merge_task_texts(base=BASE, ours="not a task", theirs=DEVBOX) is None


def _git(*arguments: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "user.name=T", "-c", "user.email=t@example.com", *arguments],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_rebase_with_the_driver_finishes_on_its_own(tmp_path: Path) -> None:
    repo = tmp_path / "docs"
    repo.mkdir()
    _git("init", "-q", "--initial-branch=main", cwd=repo)
    driver = f"{sys.executable} -c 'import sys; from spine.cli import main; sys.exit(main())'"
    _git("config", "merge.spine-task.driver", f"{driver} task merge-file %O %A %B %P", cwd=repo)
    (repo / ".gitattributes").write_text("tasks/*.md merge=spine-task\n")
    (repo / "tasks").mkdir()
    task_file = repo / "tasks" / "T65.md"
    task_file.write_text(BASE)
    _git("add", "-A", cwd=repo)
    _git("commit", "-qm", "base", cwd=repo)
    _git("checkout", "-qb", "devbox", cwd=repo)
    task_file.write_text(DEVBOX)
    _git("commit", "-qam", "devbox", cwd=repo)
    _git("checkout", "-q", "main", cwd=repo)
    task_file.write_text(LAPTOP)
    _git("commit", "-qam", "laptop", cwd=repo)
    _git("checkout", "-q", "devbox", cwd=repo)
    rebased = _git("rebase", "main", cwd=repo)
    assert rebased.returncode == 0, rebased.stderr
    task = parse_task(text=task_file.read_text())
    assert task.step == "in_review" and task.field(key="pr") == "69803"
