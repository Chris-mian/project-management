"""Stalled work: the board's stalled list, the Home section, and the messages to Chris."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from spine.constants import TASK_SECTION_MISSING, TASK_SECTION_RESULT
from spine.notify import notify_pass
from spine.notify.run import run_notify
from spine.notify.state import load_state
from spine.serve.page import render_page
from spine.task.model import Task, new_task, render_task
from spine.taskboard import build_board
from spine.taskboard.board import Board
from spine.taskboard.stalled import lines_from_rows
from spine.taskrun.config import parse_config

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone(timedelta(hours=-5)))
GO_BY = "cli 2026-12-01T09:00:00-05:00"
FAILED = "exit 1: no route to the chat service"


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


class FakeSender:
    def __init__(self, failure: str | None = None) -> None:
        self.sent: list[str] = []
        self.failure = failure

    def __call__(self, text: str) -> str | None:
        self.sent.append(text)
        return self.failure


def _pass(*, tasks: list[Task], state: Path, sender: FakeSender, now: datetime = NOW, hour: int = 23):
    return run_notify(
        board=build_board(tasks=tasks, now=now),
        now=now,
        sender=sender,
        state_path=state,
        digest_hour=hour,
        morning=None,
        is_dry_run=False,
    )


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


def test_one_message_per_stall_and_another_after_the_task_resumes_and_stalls(tmp_path: Path) -> None:
    state = tmp_path / "_notify.json"
    sender = FakeSender()
    tasks = [_task(task_id="T1", step="working", hours_ago=25, go_by=GO_BY)]
    _pass(tasks=tasks, state=state, sender=sender)
    _pass(tasks=tasks, state=state, sender=sender)
    assert len(sender.sent) == 1 and "T1 Task T1" in sender.sent[0]
    resumed = [_task(task_id="T1", step="working", hours_ago=1, go_by=GO_BY)]
    _pass(tasks=resumed, state=state, sender=sender)
    assert load_state(path=state).reported == {}
    _pass(tasks=[_task(task_id="T1", step="working", hours_ago=30, go_by=GO_BY)], state=state, sender=sender)
    assert len(sender.sent) == 2


def test_a_failed_send_is_recorded_shown_on_the_board_and_retried_next_pass(tmp_path: Path) -> None:
    state = tmp_path / "_notify.json"
    tasks = [_task(task_id="T1", step="working", hours_ago=25, go_by=GO_BY)]
    report = _pass(tasks=tasks, state=state, sender=FakeSender(failure=FAILED))
    assert report.failures == (FAILED,)
    status = load_state(path=state).status()
    assert status["last_error"] == FAILED and status["last_failed_at"]
    assert load_state(path=state).reported == {}
    retry = FakeSender()
    _pass(tasks=tasks, state=state, sender=retry)
    assert len(retry.sent) == 1
    assert "last_error" not in load_state(path=state).status()


def test_the_morning_message_goes_once_a_day_from_its_hour(tmp_path: Path) -> None:
    state = tmp_path / "_notify.json"
    sender = FakeSender()
    tasks = [
        _task(task_id="T1", step="working", hours_ago=2, go_by=GO_BY),
        _task(task_id="T2", step="done", hours_ago=3),
    ]
    _pass(tasks=tasks, state=state, sender=sender, hour=13)
    assert sender.sent == []
    _pass(tasks=tasks, state=state, sender=sender, hour=12)
    _pass(tasks=tasks, state=state, sender=sender, now=NOW + timedelta(hours=1), hour=12)
    assert len(sender.sent) == 1
    assert "proj:" in sender.sent[0] and "finished: T2 Task T2" in sender.sent[0]


def test_a_richer_morning_briefing_replaces_the_digest(tmp_path: Path) -> None:
    sender = FakeSender()
    run_notify(
        board=build_board(tasks=[], now=NOW),
        now=NOW,
        sender=sender,
        state_path=tmp_path / "_notify.json",
        digest_hour=9,
        morning=lambda now: "the lead's briefing",
        is_dry_run=False,
    )
    assert sender.sent == ["the lead's briefing"]


def test_a_dry_run_sends_and_writes_nothing(tmp_path: Path) -> None:
    state = tmp_path / "_notify.json"
    sender = FakeSender()
    report = run_notify(
        board=build_board(tasks=[_task(task_id="T1", step="working", hours_ago=25, go_by=GO_BY)], now=NOW),
        now=NOW,
        sender=sender,
        state_path=state,
        digest_hour=9,
        morning=None,
        is_dry_run=True,
    )
    assert report.stall_text and sender.sent == [] and not state.exists()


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


def test_only_the_runner_machine_with_a_command_sends(tmp_path: Path) -> None:
    config_dir = tmp_path / "claude-config"
    config_dir.mkdir()
    (config_dir / "task-runner.json").write_text(
        json.dumps({"enabled_on": ["some-other-machine"], "notify_command": ["true"]})
    )
    assert notify_pass(is_dry_run=True) == ["notify off on this machine (not the first machine in the shared enabled_on)"]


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


def test_an_edit_to_a_task_its_session_left_is_not_a_new_stall(tmp_path: Path) -> None:
    state, sender = tmp_path / "_notify.json", FakeSender()
    for task in (_left(hours_ago=3), _left(hours_ago=2.5, priority="high")):
        run_notify(
            board=build_board(tasks=[task], now=NOW, ended=ENDED),
            now=NOW, sender=sender, state_path=state, digest_hour=23, morning=None, is_dry_run=False,
        )
    assert len(sender.sent) == 1


def test_eleven_new_stalls_go_out_in_two_messages_naming_every_task(tmp_path: Path) -> None:
    state, sender = tmp_path / "_notify.json", FakeSender()
    tasks = [_task(task_id=f"T{n}", step="working", hours_ago=30, go_by=GO_BY) for n in range(1, 12)]
    _pass(tasks=tasks, state=state, sender=sender)
    assert len(sender.sent) == 2 and "T11 Task T11" in sender.sent[1]
    assert len(load_state(path=state).reported) == 11


def test_a_task_missing_from_one_read_is_not_reported_again(tmp_path: Path) -> None:
    state, sender = tmp_path / "_notify.json", FakeSender()
    tasks = [_task(task_id="T1", step="working", hours_ago=30, go_by=GO_BY)]
    _pass(tasks=tasks, state=state, sender=sender)
    _pass(tasks=[], state=state, sender=sender)
    _pass(tasks=tasks, state=state, sender=sender)
    assert len(sender.sent) == 1


def test_a_digest_failure_after_a_delivered_stall_message_still_shows(tmp_path: Path) -> None:
    state = tmp_path / "_notify.json"

    def stall_ok_digest_fails(text: str) -> str | None:
        return None if text.startswith("Approved work") else FAILED

    run_notify(
        board=build_board(tasks=[_task(task_id="T1", step="working", hours_ago=30, go_by=GO_BY)], now=NOW),
        now=NOW, sender=stall_ok_digest_fails, state_path=state, digest_hour=9, morning=None,
        is_dry_run=False,
    )
    assert load_state(path=state).status()["last_error"] == FAILED


def test_an_old_finish_edited_today_is_not_finished_since_yesterday(tmp_path: Path) -> None:
    old_done = _task(task_id="T2", step="done", hours_ago=1).with_section(
        name="Log", text=f"- {(NOW - timedelta(days=3)).isoformat()} done"
    )
    sender = FakeSender()
    _pass(tasks=[old_done], state=tmp_path / "_notify.json", sender=sender, hour=9)
    assert sender.sent == []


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


def test_a_stall_whose_reason_flips_is_reported_once(tmp_path: Path) -> None:
    state, sender = tmp_path / "_notify.json", FakeSender()
    task = _left(hours_ago=30)
    for ended in (ENDED, frozenset(), ENDED):
        run_notify(
            board=build_board(tasks=[task], now=NOW, ended=ended),
            now=NOW, sender=sender, state_path=state, digest_hour=23, morning=None, is_dry_run=False,
        )
    assert len(sender.sent) == 1


def test_a_machine_that_lists_itself_only_in_its_overrides_does_not_send(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from spine.task import store

    monkeypatch.setattr(store, "machine_name", lambda: "laptop")
    config_dir = tmp_path / "claude-config"
    config_dir.mkdir()
    (config_dir / "task-runner.json").write_text(json.dumps({
        "enabled_on": ["box"], "notify_command": ["true"],
        "machines": {"laptop": {"enabled_on": ["laptop"]}},
    }))
    assert notify_pass(is_dry_run=True) == [
        "notify off on this machine (not the first machine in the shared enabled_on)"
    ]


def test_a_left_task_edited_in_its_grace_is_not_reported_again(tmp_path: Path) -> None:
    state, sender = tmp_path / "_notify.json", FakeSender()
    for task in (_left(hours_ago=3), _left(hours_ago=0.1, priority="high"), _left(hours_ago=3)):
        run_notify(
            board=build_board(tasks=[task], now=NOW, ended=ENDED),
            now=NOW, sender=sender, state_path=state, digest_hour=23, morning=None, is_dry_run=False,
        )
    assert len(sender.sent) == 1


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


def test_the_morning_says_how_many_task_files_could_not_be_read(tmp_path: Path) -> None:
    state, sender = tmp_path / "_notify.json", FakeSender()
    run_notify(
        board=build_board(tasks=[], now=NOW, problems=("T9.md: cannot read",)),
        now=NOW, sender=sender, state_path=state, digest_hour=9, morning=None, is_dry_run=False,
    )
    assert sender.sent == ["1 task files could not be read; what they hold is missing here (see Home)."]
    assert load_state(path=state).digest_day == NOW.date().isoformat()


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
