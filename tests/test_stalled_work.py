"""Stalled work: the board's stalled list, the Home section, and who sends the message."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from spine.constants import TASK_SECTION_MISSING, TASK_SECTION_RESULT
from spine.serve.page import render_page
from spine.task.model import Task, new_task, render_task
from spine.taskboard import build_board
from spine.taskboard.board import Board
from spine.taskboard.stalled import lines_from_rows
from spine.taskrun.config import parse_config

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone(timedelta(hours=-5)))
GO_BY = "cli 2026-12-01T09:00:00-05:00"


@pytest.fixture(autouse=True)
def isolated_task_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    tasks_dir = tmp_path / "tasks"
    monkeypatch.setenv("SPINE_HOME", str(tmp_path / "spine-home"))
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tasks_dir))
    monkeypatch.setenv("SPINE_CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    monkeypatch.delenv("SPINE_TASK_PREFIX", raising=False)
    return tasks_dir


def _task(*, task_id: str, step: str, hours_ago: float | None, **fields: str) -> Task:
    task = new_task(task_id=task_id, title=f"Task {task_id}", request="r", source="t")
    stamp = "" if hours_ago is None else (NOW - timedelta(hours=hours_ago)).isoformat()
    task = task.with_fields(fields={"step": step, "updated_at": stamp, "goal": "proj", **fields})
    return task.with_section(name=TASK_SECTION_RESULT, text="opened the draft pull request")


def _row(board: Board, task_id: str):
    return next(row for group in board.groups for row in group.rows if row.task_id == task_id)


def test_a_task_with_a_go_quiet_for_a_day_is_stalled_and_says_what_it_did_last() -> None:
    board = build_board(tasks=[_task(task_id="T1", step="working", hours_ago=25, go_by=GO_BY)], now=NOW)
    row = _row(board, "T1")
    assert row.stalled and row.stall_reason == "quiet"
    assert row.last_line == "opened the draft pull request"
    assert board.as_dict()["stalled_count"] == 1


def test_recent_unapproved_or_waiting_work_is_not_stalled() -> None:
    tasks = [
        _task(task_id="T1", step="working", hours_ago=2, go_by=GO_BY),
        _task(task_id="T2", step="saved", hours_ago=200),
        _task(task_id="T3", step="needs_you", hours_ago=200, go_by=GO_BY),
        _task(task_id="T4", step="done", hours_ago=30, go_by=GO_BY),
    ]
    board = build_board(tasks=tasks, now=NOW)
    assert board.stalled_count == 0


def test_a_task_with_no_readable_time_is_counted_not_stalled() -> None:
    board = build_board(tasks=[_task(task_id="T1", step="go", hours_ago=None, go_by=GO_BY)], now=NOW)
    assert not _row(board, "T1").stalled
    assert board.untimed_count == 1


def test_a_task_left_by_an_ended_session_with_work_missing_stalls_at_once() -> None:
    task = _task(
        task_id="T1",
        step="working",
        hours_ago=3,
        go_by=GO_BY,
        owner="devbox:abc12345-0000-full-id",
    ).with_section(name=TASK_SECTION_MISSING, text="tests for the parser")
    board = build_board(tasks=[task], now=NOW, ended=frozenset({"abc12345-0000-full-id"}))
    assert _row(board, "T1").stall_reason == "session_ended"
    alive = build_board(tasks=[task], now=NOW)
    assert not _row(alive, "T1").stalled


def test_briefing_lines_put_stalled_first_and_carry_the_question() -> None:
    tasks = [
        _task(task_id="T1", step="working", hours_ago=25, go_by=GO_BY),
        _task(task_id="T2", step="needs_you", hours_ago=1).with_section(
            name="Needs you", text="- [ ] which machine sends?"
        ),
    ]
    board = build_board(tasks=tasks, now=NOW)
    lines = lines_from_rows(rows=[row for group in board.groups for row in group.rows])
    assert [line.section for line in lines] == ["stalled", "waits"]
    assert "which machine sends?" in lines[1].text
    assert all(line.project_slug == "proj" for line in lines)


def test_the_settings_read_the_notify_command_and_the_morning_hour() -> None:
    config = parse_config(text=json.dumps({"enabled_on": [], "notify_command": ["send", "-q"], "digest_hour": 7}))
    assert config.notify_command == ("send", "-q") and config.digest_hour == 7
    assert parse_config(text=json.dumps({"enabled_on": [], "digest_hour": 30})).digest_hour == 9


def test_home_carries_the_stalled_section_above_needs_you() -> None:
    page = render_page()
    assert "homeTop.push(homeStalled);" in page
    assert "const parts=[...homeTop.map(f=>f()).filter(Boolean)," in page
    assert "homeSection('Stalled',stalledRows(),stalledItem)" in page
    assert "The last message to you failed at " in page


def test_the_command_sender_passes_the_text_and_reports_a_failed_exit() -> None:
    from spine.notify.sender import command_sender

    assert command_sender(command=["cat"])("hello") is None
    failure = command_sender(command=["sh", "-c", "echo boom >&2; exit 3"])("hello")
    assert failure is not None and "exited 3" in failure and "boom" in failure
    assert command_sender(command=["/no/such/program"])("hello")


ENDED = frozenset({"s-ended"})


def _left(*, hours_ago: float | None = 3, **fields: str) -> Task:
    return _task(
        task_id="T1", step="working", hours_ago=hours_ago, go_by=GO_BY, owner="box:s-ended", **fields
    ).with_section(name=TASK_SECTION_MISSING, text="tests for the parser")


def test_an_unreadable_time_is_untimed_even_when_the_session_ended() -> None:
    board = build_board(tasks=[_left(hours_ago=None)], now=NOW, ended=ENDED)
    assert not _row(board, "T1").stalled and board.untimed_count == 1


def test_resume_hands_the_task_to_the_runner() -> None:
    from spine.taskboard.actions import WrongStepError, apply_resume
    from spine.taskrun.api import is_runner_carried, is_session_held

    held = _task(
        task_id="T1", step="working", hours_ago=30, go_by=GO_BY, owner="box:s1",
        session_claim="2026-12-08T09:00:00-05:00 c1",
    ).with_section(name="Card", text="Goal: x")
    assert is_session_held(task=held)
    resumed = apply_resume(task=held, seen_updated_at=held.updated_at)
    assert not is_session_held(task=resumed) and is_runner_carried(task=resumed)
    assert resumed.owner == "" and "Resume:" in render_task(task=resumed)
    with pytest.raises(WrongStepError):
        no_card = _task(task_id="T2", step="working", hours_ago=30, go_by=GO_BY)
        apply_resume(task=no_card, seen_updated_at=no_card.updated_at)


def test_resume_refuses_a_task_that_changed_since_the_page_loaded() -> None:
    from spine.taskboard.actions import CardChangedError, apply_resume

    task = _task(task_id="T1", step="working", hours_ago=30, go_by=GO_BY).with_section(
        name="Card", text="Goal: x"
    )
    with pytest.raises(CardChangedError):
        apply_resume(task=task, seen_updated_at="2026-12-01T00:00:00-05:00")


def test_a_session_that_wrote_the_task_lately_is_not_taken_as_ended() -> None:
    board = build_board(tasks=[_left(hours_ago=0.5)], now=NOW, ended=ENDED)
    assert not _row(board, "T1").stalled


def test_resume_refuses_a_task_whose_session_is_live(monkeypatch: pytest.MonkeyPatch) -> None:
    from spine.taskboard import actions
    from spine.taskboard.actions import WrongStepError, apply_resume

    monkeypatch.setattr(actions, "live_sessions", lambda now: frozenset({"s1"}))
    task = _task(task_id="T1", step="working", hours_ago=30, go_by=GO_BY, owner="box:s1").with_section(
        name="Card", text="Goal: x"
    )
    with pytest.raises(WrongStepError):
        apply_resume(task=task, seen_updated_at=task.updated_at)


@pytest.mark.parametrize(
    ("settings", "machine", "is_sender"),
    [
        ({"enabled_on": [" box "]}, "box", True),
        ({"machines": {"box": {"enabled_on": ["box"]}}}, "box", False),
    ],
)
def test_the_sender_is_the_first_shared_machine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings: dict, machine: str, is_sender: bool
) -> None:
    from spine.notify import _elected_sender

    config_dir = tmp_path / "claude-config"
    config_dir.mkdir()
    (config_dir / "task-runner.json").write_text(json.dumps({**settings, "notify_command": ["true"]}))
    assert (_elected_sender() == machine) is is_sender


def test_rule_started_work_is_stalled_but_opened_not_resumed() -> None:
    rule_started = _task(task_id="T1", step="working", hours_ago=30).with_section(
        name="Card", text="Goal: x"
    )
    approved = _task(task_id="T2", step="working", hours_ago=30, go_by=GO_BY).with_section(
        name="Card", text="Goal: x"
    )
    board = build_board(tasks=[rule_started, approved], now=NOW)
    assert _row(board, "T1").stalled and not _row(board, "T1").resumable
    assert _row(board, "T2").resumable
    assert "taskButton('Open'" in render_page()
