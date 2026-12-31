"""Autonomy by rule: work the runner starts with no go, only as the owner's settings allow."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from spine.cli import main
from spine.constants import TASK_SECTION_RESULT
from spine.guard.hardstops import TRUST_FULL
from spine.serve.page import render_page
from spine.serve.page_home import HOME_VIEW
from spine.task import _apply_ask, _apply_owner_answer, _apply_start, back_to_saved, settled_fields
from spine.task.merge import merge_task_texts
from spine.task.messages import AUTHOR_YOU, add_message, mark_read, unread
from spine.task.model import InvalidTaskValueError, Task, parse_task, render_task
from spine.task.store import SessionTasks, TaskStore, machine_name
from spine.taskboard.actions import go_task
from spine.taskboard.board import (
    RULE_HELD_CLAUSE,
    RULE_RESUME_CLAUSE,
    build_board,
    build_row,
    group_key,
    local_autonomy,
    logged_done_at,
)
from spine.taskrun.autonomy import Autonomy, AutonomyRule, is_rule_started, mark_decided
from spine.taskrun.closing import close_refusal, closed_by_rule, reopened, with_rule_result
from spine.taskrun.config import RunnerConfig, parse_config
from spine.taskrun.constants import (
    FIELD_CLOSED_BY,
    FIELD_GRANTED_BY,
    FIELD_GRANTED_SEEN,
    FIELD_INTAKE,
    FIELD_RULE_RESULT,
    FIELD_RULE_WAIT,
    REVERSAL_MESSAGE,
)
from spine.taskrun.launch import LaunchSpec, build_command
from spine.taskrun.state import Run, RunStore
from spine.taskrun.tick import Runner, plan_for

NOW = datetime.fromisoformat("2026-12-10T12:00:00-08:00")
PROJECT = "project-spine"
RULE = {
    "projects": [PROJECT],
    "kinds": ["investigation", "doc"],
    "until": "2026-12-17T00:00:00-08:00",
}
CARD_TEXT = "Problem: the box is lost.\nGoal: find it.\nHow: look.\nSuccess criteria:\n- [ ] found"


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SPINE_HOME", str(tmp_path / "spine-home"))
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tmp_path / "tasks"))
    monkeypatch.setenv("SPINE_CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    monkeypatch.delenv("SPINE_TASK_PREFIX", raising=False)
    return tmp_path


def _config(*, autonomy: object = RULE, trust: str = TRUST_FULL) -> RunnerConfig:
    settings: dict[str, object] = {"enabled_on": [machine_name()], "trust": trust}
    if autonomy is not None:
        settings["autonomy"] = autonomy
    return parse_config(text=json.dumps(settings))


class FakeLauncher:
    """Records what would start; `finish` writes a run's output."""

    def __init__(self) -> None:
        self.started: list[LaunchSpec] = []
        self.alive: set[str] = set()

    def start(self, *, spec: LaunchSpec, runs: RunStore, claude_binary: str) -> Run:
        self.started.append(spec)
        self.alive.add(spec.task_id)
        folder = runs.work_dir(task_id=spec.task_id)
        return Run(
            task_id=spec.task_id,
            phase=spec.policy.phase,
            pid=4242,
            session_id=spec.session_id,
            started_at=NOW.isoformat(timespec="seconds"),
            cwd=str(spec.cwd),
            output_path=str(folder / "output.json"),
            error_path=str(folder / "error.log"),
            policy_path=str(folder / "policy.json"),
            prompt_path=str(folder / "prompt.txt"),
        )

    def is_alive(self, *, run: Run) -> bool:
        return run.task_id in self.alive

    def stop(self, *, run: Run) -> None:
        self.alive.discard(run.task_id)

    def finish(self, *, runs: RunStore, task_id: str, structured: dict[str, object]) -> None:
        self.alive.discard(task_id)
        run = runs.get(task_id=task_id)
        assert run is not None
        payload = {"is_error": False, "total_cost_usd": 0.1, "structured_output": structured}
        Path(run.output_path).write_text(json.dumps(payload), encoding="utf-8")


def _runner(
    *,
    launcher: FakeLauncher,
    tmp_path: Path,
    config: RunnerConfig | None = None,
    fresh: RunnerConfig | None = None,
    proof: str = "",
    clock: datetime = NOW,
) -> Runner:
    config = config or _config()
    return Runner(
        config=config,
        store=TaskStore(),
        runs=RunStore(),
        launcher=launcher,
        now=NOW,
        projects_dir=tmp_path / "projects",
        rule_check=lambda: proof,
        fresh_config=lambda: fresh if fresh is not None else config,
        clock=lambda: clock,
    )


def _card(*, kind: str = "investigation", goal: str = PROJECT, card: str = CARD_TEXT) -> dict:
    return {
        "title": "Find the box",
        "kind": kind,
        "size": "small",
        "goal": goal,
        "repo": "",
        "card": card,
    }


def _carded(
    *,
    tmp_path: Path,
    kind: str = "investigation",
    goal: str | None = PROJECT,
    card: dict | None = None,
) -> tuple[str, FakeLauncher]:
    """A task filed with this kind and project, its card written by a real card run."""
    task = TaskStore().add(
        title="Find the box", request="find it", source="t", kind=kind, goal=goal
    )
    launcher = FakeLauncher()
    _runner(launcher=launcher, tmp_path=tmp_path, config=_config(autonomy=None)).tick()
    launcher.finish(runs=RunStore(), task_id=task.task_id, structured=card or _card())
    _runner(launcher=launcher, tmp_path=tmp_path, config=_config(autonomy=None)).tick()
    return task.task_id, launcher


def _stored(*, task_id: str) -> Task:
    task = TaskStore().get(task_id=task_id)
    assert task is not None
    return task


# --- settings ---------------------------------------------------------------------------


def test_without_an_autonomy_block_autonomy_is_off() -> None:
    autonomy = _config(autonomy=None).autonomy
    assert autonomy.rule is None
    assert "no autonomy block" in autonomy.status(now=NOW)


@pytest.mark.parametrize(
    ("block", "said"),
    [
        ("yes", "not an object"),
        ({"projects": []}, "projects is empty"),
        ({"projects": [PROJECT], "kinds": ["code"]}, "cannot cover code"),
        ({"projects": [PROJECT], "kinds": ["message"]}, "cannot cover message"),
        ({"projects": [PROJECT], "until": "2026-12-17T00:00:00"}, "offset"),
        ({"projects": [PROJECT], "close_after_days": 0}, "close_after_days"),
    ],
)
def test_a_block_that_cannot_be_used_turns_autonomy_off_not_the_runner(
    block: object, said: str
) -> None:
    config = _config(autonomy=block)
    assert config.autonomy.rule is None and said in config.autonomy.problem
    assert config.is_full_trust


def test_the_rule_ends_at_its_end_time() -> None:
    rule = _config().autonomy.rule
    assert rule is not None and rule.is_on(now=NOW)
    assert not rule.is_on(now=NOW + timedelta(days=7))


# --- starting by rule -------------------------------------------------------------------


def test_a_filed_investigation_starts_by_rule_sandboxed_under_full_trust(tmp_path: Path) -> None:
    task_id, launcher = _carded(tmp_path=tmp_path)
    assert _stored(task_id=task_id).step == "card_ready"
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    spec = launcher.started[-1]
    assert spec.task_id == task_id and spec.policy.phase == "work"
    assert not spec.policy.is_full_trust
    command = build_command(spec=spec, claude_binary="claude", spine="/bin/spine")
    settings = json.loads(command[command.index("--settings") + 1])
    assert settings["sandbox"]["enabled"] is True
    assert command[command.index("--permission-mode") + 1] != "bypassPermissions"
    assert "not sandboxed" not in spec.prompt
    task = _stored(task_id=task_id)
    assert task.step == "working" and not task.go_by
    assert task.field(key=FIELD_GRANTED_BY).startswith(f"rule {PROJECT}")
    assert is_rule_started(task=task)


def test_a_go_given_run_keeps_full_trust(tmp_path: Path) -> None:
    task_id, launcher = _carded(tmp_path=tmp_path, goal="elsewhere")
    go_task(
        task_id=task_id,
        seen_updated_at=_stored(task_id=task_id).updated_at,
        seen_card=_stored(task_id=task_id).card_mark,
    )
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert launcher.started[-1].policy.is_full_trust


@pytest.mark.parametrize(
    ("kind", "goal", "card"),
    [
        # Kind and project chosen by the card run, not when the task was filed.
        ("unset", None, _card()),
        ("unset", PROJECT, _card()),
        ("investigation", None, _card()),
        # The card run changed the filed kind.
        ("doc", PROJECT, _card(kind="investigation")),
        # Not a project or kind the rule covers.
        ("investigation", "elsewhere", _card(goal="elsewhere")),
        ("design", PROJECT, _card(kind="design")),
        # The card asks something, in any form the board reads as a question.
        ("investigation", PROJECT, _card(card=CARD_TEXT + "\n**Open questions:** Which box?")),
        ("investigation", PROJECT, _card(card=CARD_TEXT + "\n### Open questions\n- Which box?")),
        ("investigation", PROJECT, _card(card=CARD_TEXT + "\nOpen questions: which box?")),
    ],
)
def test_the_rule_starts_nothing_the_owner_did_not_file_for_it(
    tmp_path: Path, kind: str, goal: str | None, card: dict
) -> None:
    task_id, launcher = _carded(tmp_path=tmp_path, kind=kind, goal=goal, card=card)
    started = len(launcher.started)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert len(launcher.started) == started
    assert _stored(task_id=task_id).step == "card_ready"


def test_an_open_question_or_a_session_keeps_it_waiting(tmp_path: Path) -> None:
    task_id, _ = _carded(tmp_path=tmp_path)
    asked = _apply_ask(task=_stored(task_id=task_id), question="Which shelf?")
    waiting = asked.with_fields(fields={"step": "card_ready"})
    assert plan_for(task=waiting, config=_config(), has_session=False, now=NOW) is None
    assert (
        plan_for(task=_stored(task_id=task_id), config=_config(), has_session=True, now=NOW) is None
    )
    plan = plan_for(task=_stored(task_id=task_id), config=_config(), has_session=False, now=NOW)
    assert plan is not None and plan.by_rule


def test_a_rule_removed_or_ended_while_the_run_was_made_ready_starts_nothing(
    tmp_path: Path,
) -> None:
    task_id, launcher = _carded(tmp_path=tmp_path)
    started = len(launcher.started)
    _runner(launcher=launcher, tmp_path=tmp_path, fresh=_config(autonomy=None)).tick()
    _runner(launcher=launcher, tmp_path=tmp_path, clock=NOW + timedelta(days=8)).tick()
    assert len(launcher.started) == started
    assert _stored(task_id=task_id).step == "card_ready"


def test_an_unproven_sandbox_holds_rule_work_back_and_says_why(tmp_path: Path) -> None:
    task_id, launcher = _carded(tmp_path=tmp_path)
    started = len(launcher.started)
    other = TaskStore().add(title="Other", request="other", source="t")
    _runner(launcher=launcher, tmp_path=tmp_path, proof="the sandbox let a write through").tick()
    task = _stored(task_id=task_id)
    assert task.step == "card_ready" and "could not be proven" in task.field(key=FIELD_RULE_WAIT)
    # The other task's card run still started in the same pass.
    assert [spec.task_id for spec in launcher.started[started:]] == [other.task_id]
    row = build_row(task=task, now=NOW, autonomy=_config().autonomy)
    assert row.decided is not None and "could not be proven" in str(row.decided["wait"])


# --- after the start ----------------------------------------------------------------------


def _rule_started_in_review(*, tmp_path: Path) -> tuple[str, FakeLauncher]:
    task_id, launcher = _carded(tmp_path=tmp_path)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    launcher.finish(
        runs=RunStore(),
        task_id=task_id,
        structured={"outcome": "done", "result": "Found it.", "questions": []},
    )
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert _stored(task_id=task_id).step == "in_review"
    return task_id, launcher


def _say(*, task_id: str, text: str) -> None:
    TaskStore().edit(
        task_id=task_id,
        message="say",
        change=lambda task: add_message(task=task, author=AUTHOR_YOU, text=text),
    )


def test_a_reply_resumes_rule_work_while_the_rule_covers_it(tmp_path: Path) -> None:
    task_id, _ = _rule_started_in_review(tmp_path=tmp_path)
    _say(task_id=task_id, text="look in the attic too")
    plan = plan_for(task=_stored(task_id=task_id), config=_config(), has_session=False, now=NOW)
    assert plan is not None and plan.is_resume and plan.by_rule


def test_after_the_rule_is_removed_a_reply_waits_for_go_and_says_so(tmp_path: Path) -> None:
    task_id, _ = _rule_started_in_review(tmp_path=tmp_path)
    _say(task_id=task_id, text="look in the attic too")
    off = _config(autonomy=None)
    task = _stored(task_id=task_id)
    assert plan_for(task=task, config=off, has_session=False, now=NOW) is None
    row = build_row(task=task, now=NOW, autonomy=off.autonomy)
    assert row.status == RULE_RESUME_CLAUSE and row.decided and row.decided["go_to_resume"]
    go_task(task_id=task_id, seen_updated_at=task.updated_at, seen_card=task.card_mark)
    plan = plan_for(task=_stored(task_id=task_id), config=off, has_session=False, now=NOW)
    assert plan is not None and plan.is_resume and not plan.by_rule


def test_an_answer_on_rule_work_goes_to_the_run_not_back_to_the_card(tmp_path: Path) -> None:
    task_id, _ = _carded(tmp_path=tmp_path)
    _runner(launcher=FakeLauncher(), tmp_path=tmp_path).tick()
    asked = _apply_ask(task=_stored(task_id=task_id), question="Which shelf?")
    answered = _apply_owner_answer(task=asked, number=1, answer="the top one")
    assert answered.step != "card_ready"
    assert unread(task=answered) and "the top one" in unread(task=answered)[-1].text


def test_seen_and_reverse(tmp_path: Path) -> None:
    task_id, _ = _rule_started_in_review(tmp_path=tmp_path)
    seen = mark_decided(task=_stored(task_id=task_id), reverse=False)
    assert seen.field(key=FIELD_GRANTED_SEEN) and not unread(task=seen)
    reversed_ = mark_decided(task=_stored(task_id=task_id), reverse=True)
    assert unread(task=reversed_)[-1].text == REVERSAL_MESSAGE
    plan = plan_for(task=reversed_, config=_config(), has_session=False, now=NOW)
    assert plan is not None and plan.is_resume and plan.by_rule
    closed = reversed_.with_fields(fields={"step": "done"})
    with pytest.raises(InvalidTaskValueError):
        mark_decided(task=closed, reverse=True)
    with pytest.raises(InvalidTaskValueError):
        mark_decided(task=TaskStore().add(title="x", request="x", source="t"), reverse=False)


def test_seen_on_one_machine_and_a_result_on_the_other_both_survive_a_merge(
    tmp_path: Path,
) -> None:
    task_id, launcher = _carded(tmp_path=tmp_path)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    base = _stored(task_id=task_id)
    laptop = mark_decided(task=base, reverse=False)
    devbox = base.with_fields(fields={"step": "in_review"}).with_section(
        name="Result", text="Found it."
    )
    merged_text = merge_task_texts(
        base=render_task(task=base), ours=render_task(task=devbox), theirs=render_task(task=laptop)
    )
    assert merged_text is not None
    merged = parse_task(text=merged_text)
    assert merged.field(key=FIELD_GRANTED_SEEN) and merged.step == "in_review"
    assert merged.field(key=FIELD_GRANTED_BY)


def test_intake_is_written_once_and_never_by_a_later_card(tmp_path: Path) -> None:
    task_id, _ = _carded(tmp_path=tmp_path, kind="unset", goal=None)
    assert _stored(task_id=task_id).field(key=FIELD_INTAKE) == "kind=unset goal="


# --- board and page ---------------------------------------------------------------------


def test_the_board_says_whether_autonomy_is_on() -> None:
    on = build_board(tasks=[], now=NOW, autonomy=_config().autonomy)
    assert on.autonomy.startswith(f"Autonomy is on for {PROJECT} until")
    off = build_board(tasks=[], now=NOW, autonomy=Autonomy(problem="the block is broken"))
    assert off.as_dict()["autonomy"] == "Autonomy is off: the block is broken."


def test_home_lists_decided_work_with_ok_and_reverse() -> None:
    script = HOME_VIEW.script
    assert "Decided for you" in script and "/api/task/decided" in script
    assert "Ask to reverse" in script and "boardData.autonomy" in script
    assert "decided.held" in script


def test_a_card_written_before_intake_was_recorded_never_qualifies(tmp_path: Path) -> None:
    task_id, launcher = _carded(tmp_path=tmp_path)
    legacy = _stored(task_id=task_id)
    TaskStore().edit(
        task_id=task_id,
        message="as an older version left it",
        change=lambda task: task.with_fields(fields={FIELD_INTAKE: ""}),
    )
    assert legacy.field(key=FIELD_INTAKE)
    _say(task_id=task_id, text="rewrite the card")
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert launcher.started[-1].policy.phase == "card"
    launcher.finish(runs=RunStore(), task_id=task_id, structured=_card())
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    task = _stored(task_id=task_id)
    assert task.step == "card_ready" and not task.field(key=FIELD_INTAKE)
    assert launcher.started[-1].policy.phase == "card"


def test_a_runner_switched_off_here_starts_no_rule_work(tmp_path: Path) -> None:
    task_id, launcher = _carded(tmp_path=tmp_path)
    started = len(launcher.started)
    elsewhere = parse_config(
        text=json.dumps({"enabled_on": ["another-machine"], "trust": TRUST_FULL, "autonomy": RULE})
    )
    _runner(launcher=launcher, tmp_path=tmp_path, fresh=elsewhere).tick()
    assert len(launcher.started) == started
    assert _stored(task_id=task_id).step == "card_ready"


def test_a_row_without_the_rule_at_hand_never_offers_go(tmp_path: Path) -> None:
    task_id, _ = _rule_started_in_review(tmp_path=tmp_path)
    _say(task_id=task_id, text="look in the attic too")
    row = build_row(task=_stored(task_id=task_id), now=NOW)
    assert row.decided is not None and not row.decided["go_to_resume"]
    assert row.status != RULE_RESUME_CLAUSE


def test_reopened_rule_work_loses_its_grant_and_cannot_be_reversed(tmp_path: Path) -> None:
    task_id, _ = _rule_started_in_review(tmp_path=tmp_path)
    TaskStore().edit(
        task_id=task_id,
        message="done then reopened",
        change=lambda task: task.with_fields(
            fields={"step": "saved", **back_to_saved(step="saved")}
        ),
    )
    reopened = _stored(task_id=task_id)
    assert not is_rule_started(task=reopened)
    with pytest.raises(InvalidTaskValueError):
        mark_decided(task=reopened, reverse=True)
    assert mark_decided(task=reopened, reverse=False).field(key=FIELD_GRANTED_SEEN)


def test_the_board_reads_the_rule_as_the_runner_machine_sees_it(isolated_env: Path) -> None:
    settings = {
        "enabled_on": ["runner-box"],
        "autonomy": RULE,
        "machines": {"runner-box": {"autonomy": None}},
    }
    path = isolated_env / "claude-config" / "task-runner.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings), encoding="utf-8")
    assert local_autonomy().rule is None


def test_a_machine_that_switched_itself_off_does_not_speak_for_the_runner(
    isolated_env: Path,
) -> None:
    settings = {
        "enabled_on": ["old-box", "runner-box"],
        "autonomy": RULE,
        "machines": {"old-box": {"enabled_on": []}, "runner-box": {"autonomy": None}},
    }
    path = isolated_env / "claude-config" / "task-runner.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings), encoding="utf-8")
    assert local_autonomy().rule is None


def test_this_machine_switched_off_still_reads_the_remote_runners_rule(
    isolated_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("spine.taskrun.config.machine_name", lambda: "dashboard-box")
    settings = {
        "enabled_on": ["dashboard-box", "runner-box"],
        "autonomy": RULE,
        "machines": {"dashboard-box": {"enabled_on": []}},
    }
    path = isolated_env / "claude-config" / "task-runner.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings), encoding="utf-8")
    assert local_autonomy().rule is not None


def test_a_runner_name_with_spaces_is_found_as_the_runner_reads_it(
    isolated_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("spine.taskrun.config.machine_name", lambda: "dashboard-box")
    settings = {"enabled_on": ["runner-box "], "autonomy": RULE}
    path = isolated_env / "claude-config" / "task-runner.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings), encoding="utf-8")
    assert local_autonomy().rule is not None


def test_a_sandbox_check_that_raises_holds_rule_work_and_lets_the_rest_start(
    tmp_path: Path,
) -> None:
    task_id, launcher = _carded(tmp_path=tmp_path)
    started = len(launcher.started)
    other = TaskStore().add(title="Other", request="other", source="t")

    def broken() -> str:
        raise PermissionError("rule-selftest.json is read-only")

    runner = _runner(launcher=launcher, tmp_path=tmp_path)
    runner.rule_check = broken
    runner.tick()
    assert "could not run" in _stored(task_id=task_id).field(key=FIELD_RULE_WAIT)
    assert [spec.task_id for spec in launcher.started[started:]] == [other.task_id]


def test_settings_that_cannot_be_read_at_launch_hold_rule_work_only(tmp_path: Path) -> None:
    task_id, launcher = _carded(tmp_path=tmp_path)
    started = len(launcher.started)
    other = TaskStore().add(title="Other", request="other", source="t")

    def unreadable() -> RunnerConfig:
        raise PermissionError("task-runner.json")

    runner = _runner(launcher=launcher, tmp_path=tmp_path)
    runner.fresh_config = unreadable
    runner.tick()
    assert _stored(task_id=task_id).step == "card_ready"
    assert [spec.task_id for spec in launcher.started[started:]] == [other.task_id]


def test_a_go_on_rule_work_resumes_it_still_sandboxed(tmp_path: Path) -> None:
    task_id, launcher = _rule_started_in_review(tmp_path=tmp_path)
    _say(task_id=task_id, text="look in the attic too")
    task = _stored(task_id=task_id)
    go_task(task_id=task_id, seen_updated_at=task.updated_at, seen_card=task.card_mark)
    _runner(launcher=launcher, tmp_path=tmp_path, config=_config(autonomy=None)).tick()
    resumed = launcher.started[-1]
    assert resumed.task_id == task_id and resumed.policy.phase == "work"
    assert not resumed.policy.is_full_trust


def test_a_go_retries_a_reply_whose_start_failed(tmp_path: Path) -> None:
    task_id, _ = _rule_started_in_review(tmp_path=tmp_path)
    _say(task_id=task_id, text="look in the attic too")
    TaskStore().edit(
        task_id=task_id,
        message="a start failed",
        change=lambda task: task.with_fields(fields={"start_failed_at": "9"}),
    )
    off = _config(autonomy=None)
    assert plan_for(task=_stored(task_id=task_id), config=off, has_session=False, now=NOW) is None
    task = _stored(task_id=task_id)
    go_task(task_id=task_id, seen_updated_at=task.updated_at, seen_card=task.card_mark)
    plan = plan_for(task=_stored(task_id=task_id), config=off, has_session=False, now=NOW)
    assert plan is not None and plan.is_resume


def test_a_reply_held_by_an_unproven_sandbox_says_so_after_ok(tmp_path: Path) -> None:
    task_id, launcher = _rule_started_in_review(tmp_path=tmp_path)
    TaskStore().edit(
        task_id=task_id,
        message="seen",
        change=lambda task: mark_decided(task=task, reverse=False),
    )
    _say(task_id=task_id, text="look in the attic too")
    _runner(launcher=launcher, tmp_path=tmp_path, proof="the sandbox let a write through").tick()
    row = build_row(task=_stored(task_id=task_id), now=NOW, autonomy=_config().autonomy)
    assert row.decided is not None and row.decided["held"]
    assert row.status.startswith(RULE_HELD_CLAUSE)


def test_a_rule_start_that_cannot_prepare_its_folder_lets_the_rest_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task_id, launcher = _carded(tmp_path=tmp_path)
    started = len(launcher.started)
    other = TaskStore().add(title="Other", request="other", source="t")
    original = Runner._work_spec

    def failing(self: Runner, *, plan):
        if plan.task.task_id == task_id:
            raise PermissionError("results folder")
        return original(self, plan=plan)

    monkeypatch.setattr(Runner, "_work_spec", failing)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert [spec.task_id for spec in launcher.started[started:]] == [other.task_id]


def test_the_rule_start_is_on_file_before_the_run_exists(tmp_path: Path) -> None:
    task_id, launcher = _carded(tmp_path=tmp_path)
    seen_at_launch: list[str] = []
    real_start = launcher.start

    def start(*, spec: LaunchSpec, runs: RunStore, claude_binary: str) -> Run:
        seen_at_launch.append(_stored(task_id=task_id).field(key="granted_card"))
        return real_start(spec=spec, runs=runs, claude_binary=claude_binary)

    launcher.start = start  # type: ignore[method-assign]
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert seen_at_launch == [_stored(task_id=task_id).card_mark]


def test_a_rule_start_whose_grant_cannot_be_saved_does_not_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task_id, launcher = _carded(tmp_path=tmp_path)
    started = len(launcher.started)
    real_edit = TaskStore.edit

    def edit(self: TaskStore, *, task_id: str, message: str, change):
        if message == "started by rule":
            raise TimeoutError("task lock")
        return real_edit(self, task_id=task_id, message=message, change=change)

    monkeypatch.setattr(TaskStore, "edit", edit)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert len(launcher.started) == started
    assert not _stored(task_id=task_id).field(key=FIELD_GRANTED_BY)


def test_a_failure_that_cannot_be_recorded_does_not_stop_the_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task_id, launcher = _carded(tmp_path=tmp_path)
    started = len(launcher.started)
    other = TaskStore().add(title="Other", request="other", source="t")

    def failing_spec(self: Runner, *, plan):
        raise PermissionError("run folder")

    def failing_fail(self: Runner, **_: object) -> None:
        raise PermissionError("run folder again")

    original_spec = Runner._work_spec
    monkeypatch.setattr(
        Runner,
        "_work_spec",
        lambda self, *, plan: (
            failing_spec(self, plan=plan)
            if plan.task.task_id == task_id
            else original_spec(self, plan=plan)
        ),
    )
    monkeypatch.setattr(Runner, "_fail", failing_fail)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert [spec.task_id for spec in launcher.started[started:]] == [other.task_id]


@pytest.mark.parametrize("what_happens", ["reply", "expire"])
def test_a_reply_or_the_end_of_the_rule_while_the_start_is_saved_stops_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, what_happens: str
) -> None:
    task_id, launcher = _carded(tmp_path=tmp_path)
    started = len(launcher.started)
    real_edit = TaskStore.edit

    def edit(self: TaskStore, *, task_id: str, message: str, change):
        if message == "started by rule" and what_happens == "reply":
            _say(task_id=task_id, text="wait, not that box")
        return real_edit(self, task_id=task_id, message=message, change=change)

    monkeypatch.setattr(TaskStore, "edit", edit)
    runner = _runner(launcher=launcher, tmp_path=tmp_path)
    if what_happens == "expire":
        # In force when the run is made ready, ended by the time its start is saved.
        moments = iter([NOW])
        runner.clock = lambda: next(moments, NOW + timedelta(days=8))
    runner.tick()
    assert len(launcher.started) == started
    assert not _stored(task_id=task_id).field(key=FIELD_GRANTED_BY)


# --- closing by rule ----------------------------------------------------------------------

QUIET = NOW + timedelta(days=4)


def _close_pass(
    *, tmp_path: Path, launcher: FakeLauncher, at: datetime = QUIET, config=None
) -> None:
    runner = _runner(launcher=launcher, tmp_path=tmp_path, config=config, clock=at)
    runner.tick()


def _age_evidence(*, task_id: str, days: float) -> None:
    """Move the recorded finish of the rule's result back in time."""

    def change(task: Task) -> Task:
        evidence = task.field(key=FIELD_RULE_RESULT)
        at = (NOW - timedelta(days=days)).isoformat(timespec="seconds")
        return task.with_fields(
            fields={FIELD_RULE_RESULT: re.sub(r"^at=\S+", f"at={at}", evidence)}
        )

    TaskStore().edit(task_id=task_id, message="age", change=change)


def test_a_rule_result_records_what_it_finished_with(tmp_path: Path) -> None:
    task_id, _ = _rule_started_in_review(tmp_path=tmp_path)
    evidence = _stored(task_id=task_id).field(key=FIELD_RULE_RESULT)
    assert re.match(r"^at=\S+ result=[0-9a-f]{12} msgs=0$", evidence)


def test_a_quiet_rule_result_closes_after_its_days_and_not_before(tmp_path: Path) -> None:
    task_id, launcher = _rule_started_in_review(tmp_path=tmp_path)
    _age_evidence(task_id=task_id, days=0)
    _close_pass(tmp_path=tmp_path, launcher=launcher, at=NOW + timedelta(days=2))
    assert _stored(task_id=task_id).step == "in_review"
    _close_pass(tmp_path=tmp_path, launcher=launcher, at=NOW + timedelta(days=3, minutes=1))
    task = _stored(task_id=task_id)
    assert task.step == "done" and task.field(key=FIELD_CLOSED_BY) == "rule"


@pytest.mark.parametrize("what", ["reply", "new_result", "question", "pr", "rule_off", "go", "bad"])
def test_anything_that_changed_keeps_a_rule_result_open(tmp_path: Path, what: str) -> None:
    task_id, launcher = _rule_started_in_review(tmp_path=tmp_path)
    changes = {
        "reply": lambda task: add_message(task=task, author=AUTHOR_YOU, text="hm"),
        "new_result": lambda task: task.with_section(name=TASK_SECTION_RESULT, text="Found two."),
        "question": lambda task: _apply_ask(task=task, question="Which?").with_fields(
            fields={"step": "in_review"}
        ),
        "pr": lambda task: task.with_fields(fields={"pr": "https://example.test/pr/1"}),
        "rule_off": lambda task: task,
        "go": lambda task: task.with_fields(fields={"go_by": "cli 2026-12-10T12:00:00-08:00"}),
        "bad": lambda task: task.with_fields(fields={FIELD_RULE_RESULT: "garbled"}),
    }
    TaskStore().edit(task_id=task_id, message=what, change=changes[what])
    config = _config(autonomy=None) if what == "rule_off" else None
    _close_pass(tmp_path=tmp_path, launcher=launcher, config=config)
    assert _stored(task_id=task_id).step != "done"


def test_a_reply_after_the_close_reopens_and_resumes_it(tmp_path: Path) -> None:
    task_id, launcher = _rule_started_in_review(tmp_path=tmp_path)
    _age_evidence(task_id=task_id, days=0)
    _close_pass(tmp_path=tmp_path, launcher=launcher)
    assert _stored(task_id=task_id).step == "done"
    _say(task_id=task_id, text="you missed the attic")
    started = len(launcher.started)
    _close_pass(tmp_path=tmp_path, launcher=launcher)
    task = _stored(task_id=task_id)
    assert task.step != "done" and not task.field(key=FIELD_CLOSED_BY)
    assert launcher.started[started:] and launcher.started[-1].task_id == task_id


@pytest.mark.parametrize("order", ["closed_first", "reply_first"])
def test_a_reply_merged_against_a_close_reopens_it_in_either_order(
    tmp_path: Path, order: str
) -> None:
    task_id, launcher = _rule_started_in_review(tmp_path=tmp_path)
    base = _stored(task_id=task_id)
    closed = closed_by_rule(task=base, days=3)
    replied = add_message(task=base, author=AUTHOR_YOU, text="not done yet")
    ours, theirs = (closed, replied) if order == "closed_first" else (replied, closed)
    merged = merge_task_texts(
        base=render_task(task=base), ours=render_task(task=ours), theirs=render_task(task=theirs)
    )
    assert merged is not None
    TaskStore().path_for(task_id=task_id).write_text(merged, encoding="utf-8")
    _close_pass(tmp_path=tmp_path, launcher=launcher, at=NOW)
    assert _stored(task_id=task_id).step != "done"


def test_an_owners_own_done_is_never_reopened(tmp_path: Path) -> None:
    task_id, launcher = _rule_started_in_review(tmp_path=tmp_path)
    TaskStore().edit(
        task_id=task_id,
        message="done",
        change=lambda task: add_message(task=task, author=AUTHOR_YOU, text="thanks").with_fields(
            fields={"step": "done"}
        ),
    )
    _close_pass(tmp_path=tmp_path, launcher=launcher, at=NOW)
    assert _stored(task_id=task_id).step == "done"


def test_home_lists_a_close_by_rule_until_it_is_seen(tmp_path: Path) -> None:
    task_id, launcher = _rule_started_in_review(tmp_path=tmp_path)
    _age_evidence(task_id=task_id, days=0)
    _close_pass(tmp_path=tmp_path, launcher=launcher)
    row = build_row(task=_stored(task_id=task_id), now=QUIET, autonomy=_config().autonomy)
    assert row.decided and row.decided["closed"] and not row.decided["closed_seen"]
    seen = mark_decided(task=_stored(task_id=task_id), reverse=False)
    assert build_row(task=seen, now=QUIET).decided["closed_seen"]
    assert "Closed by rule" in HOME_VIEW.script


@pytest.mark.parametrize("what", ["result", "pr", "question", "go"])
def test_anything_merged_in_after_a_close_reopens_it(tmp_path: Path, what: str) -> None:
    task_id, launcher = _rule_started_in_review(tmp_path=tmp_path)
    closed = closed_by_rule(task=_stored(task_id=task_id), days=3)
    later = {
        "result": lambda task: task.with_section(name=TASK_SECTION_RESULT, text="Found two."),
        "pr": lambda task: task.with_fields(fields={"pr": "https://example.test/pr/1"}),
        "question": lambda task: _apply_ask(task=task, question="Which?").with_fields(
            fields={"step": "done"}
        ),
        "go": lambda task: task.with_fields(fields={"go_by": "cli 2026-12-10T12:00:00-08:00"}),
    }[what](closed)
    TaskStore().path_for(task_id=task_id).write_text(render_task(task=later), encoding="utf-8")
    _close_pass(tmp_path=tmp_path, launcher=launcher, at=NOW)
    assert _stored(task_id=task_id).step != "done"


@pytest.mark.parametrize(
    ("step", "order"), [("done", 0), ("done", 1), ("dropped", 0), ("dropped", 1)]
)
def test_the_owners_own_done_or_drop_wins_over_a_close_by_rule(
    tmp_path: Path, step: str, order: int
) -> None:
    task_id, launcher = _rule_started_in_review(tmp_path=tmp_path)
    base = _stored(task_id=task_id)
    closed = closed_by_rule(task=base, days=3)
    owner = add_message(task=base, author=AUTHOR_YOU, text="ok, no").with_fields(
        fields={"step": step, **settled_fields(step=step)}
    )
    ours, theirs = (closed, owner) if order == 0 else (owner, closed)
    merged = merge_task_texts(
        base=render_task(task=base), ours=render_task(task=ours), theirs=render_task(task=theirs)
    )
    assert merged is not None
    TaskStore().path_for(task_id=task_id).write_text(merged, encoding="utf-8")
    _close_pass(tmp_path=tmp_path, launcher=launcher, at=NOW)
    _close_pass(tmp_path=tmp_path, launcher=launcher, at=NOW)
    task = _stored(task_id=task_id)
    assert task.step == step and not task.field(key=FIELD_CLOSED_BY)


def test_a_rule_removed_during_the_pass_closes_nothing(tmp_path: Path) -> None:
    task_id, launcher = _rule_started_in_review(tmp_path=tmp_path)
    _age_evidence(task_id=task_id, days=0)
    runner = _runner(
        launcher=launcher, tmp_path=tmp_path, fresh=_config(autonomy=None), clock=QUIET
    )
    runner.tick()
    assert _stored(task_id=task_id).step == "in_review"


def test_a_run_that_wrote_no_result_leaves_nothing_to_close(tmp_path: Path) -> None:
    task_id, launcher = _carded(tmp_path=tmp_path)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    launcher.finish(
        runs=RunStore(),
        task_id=task_id,
        structured={"outcome": "done", "result": "", "questions": []},
    )
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    task = _stored(task_id=task_id)
    assert task.step == "in_review" and not task.field(key=FIELD_RULE_RESULT)


def test_a_task_closed_by_rule_keeps_its_reply_box() -> None:
    assert "!(t.decided&&t.decided.closed))return null;" in render_page()


def _merge_into_store(*, task_id: str, base: Task, ours: Task, theirs: Task) -> None:
    merged = merge_task_texts(
        base=render_task(task=base), ours=render_task(task=ours), theirs=render_task(task=theirs)
    )
    assert merged is not None
    TaskStore().path_for(task_id=task_id).write_text(merged, encoding="utf-8")


@pytest.mark.parametrize("order", [0, 1])
def test_a_close_of_an_old_result_does_not_close_a_newer_one_merged_in(
    tmp_path: Path, order: int
) -> None:
    task_id, launcher = _rule_started_in_review(tmp_path=tmp_path)
    base = _stored(task_id=task_id)
    closed = closed_by_rule(task=base, days=3)
    newer = with_rule_result(
        task=base.with_section(name=TASK_SECTION_RESULT, text="Found two, after your reply."),
        has_result=True,
    )
    ours, theirs = (closed, newer) if order == 0 else (newer, closed)
    _merge_into_store(task_id=task_id, base=base, ours=ours, theirs=theirs)
    _close_pass(tmp_path=tmp_path, launcher=launcher, at=NOW)
    assert _stored(task_id=task_id).step != "done"


def test_a_move_back_to_saved_is_not_undone(tmp_path: Path) -> None:
    task_id, launcher = _rule_started_in_review(tmp_path=tmp_path)
    reopened_task = reopened(task=closed_by_rule(task=_stored(task_id=task_id), days=3))
    TaskStore().path_for(task_id=task_id).write_text(
        render_task(task=reopened_task), encoding="utf-8"
    )
    assert main(["task", "done", "--id", task_id]) == 0
    assert main(["task", "step", "--id", task_id, "--step", "saved"]) == 0
    _close_pass(tmp_path=tmp_path, launcher=launcher, at=NOW)
    assert _stored(task_id=task_id).step != "done"


def test_an_old_drop_is_not_brought_back_after_a_reopen(tmp_path: Path) -> None:
    task_id, _ = _rule_started_in_review(tmp_path=tmp_path)
    dropped = _stored(task_id=task_id).with_fields(
        fields={"step": "dropped", **settled_fields(step="dropped")}
    )
    reopened_task = dropped.with_fields(fields={"step": "saved", **back_to_saved(step="saved")})
    assert not reopened_task.field(key="owner_closed")


def test_step_done_on_a_rule_closed_task_records_the_owners_done(tmp_path: Path) -> None:
    task_id, launcher = _rule_started_in_review(tmp_path=tmp_path)
    _age_evidence(task_id=task_id, days=0)
    _close_pass(tmp_path=tmp_path, launcher=launcher)
    assert _stored(task_id=task_id).field(key=FIELD_CLOSED_BY) == "rule"
    assert main(["task", "step", "--id", task_id, "--step", "done"]) == 0
    task = _stored(task_id=task_id)
    assert not task.field(key=FIELD_CLOSED_BY) and task.field(key="owner_closed")


def test_a_close_by_rule_counts_as_a_finish_and_stays_in_view_until_seen(tmp_path: Path) -> None:
    task_id, launcher = _rule_started_in_review(tmp_path=tmp_path)
    _age_evidence(task_id=task_id, days=0)
    _close_pass(tmp_path=tmp_path, launcher=launcher)
    task = _stored(task_id=task_id)
    assert logged_done_at(task=task) is not None
    much_later = datetime.now().astimezone() + timedelta(days=30)
    assert group_key(task=task, now=much_later) == "done_this_week"
    seen = mark_decided(task=task, reverse=False)
    assert group_key(task=seen, now=much_later) is None


@pytest.mark.parametrize("order", [0, 1])
def test_a_session_that_took_the_task_is_not_closed_under(tmp_path: Path, order: int) -> None:
    task_id, launcher = _rule_started_in_review(tmp_path=tmp_path)
    base = _stored(task_id=task_id)
    closed = closed_by_rule(task=base, days=3)
    taken = _apply_start(task=base, updates={}, session_id="laptop-session")
    ours, theirs = (closed, taken) if order == 0 else (taken, closed)
    _merge_into_store(task_id=task_id, base=base, ours=ours, theirs=theirs)
    _close_pass(tmp_path=tmp_path, launcher=launcher, at=NOW)
    assert _stored(task_id=task_id).step == "working"


def test_a_drop_after_done_records_the_drop(tmp_path: Path) -> None:
    task_id, _ = _rule_started_in_review(tmp_path=tmp_path)
    assert main(["task", "done", "--id", task_id]) == 0
    assert main(["task", "step", "--id", task_id, "--step", "dropped"]) == 0
    assert _stored(task_id=task_id).field(key="owner_closed").startswith("dropped ")


def test_a_session_started_after_an_owner_done_is_not_closed_again(tmp_path: Path) -> None:
    task_id, launcher = _rule_started_in_review(tmp_path=tmp_path)
    reopened_task = reopened(task=closed_by_rule(task=_stored(task_id=task_id), days=3))
    TaskStore().path_for(task_id=task_id).write_text(
        render_task(task=reopened_task), encoding="utf-8"
    )
    assert main(["task", "done", "--id", task_id]) == 0
    assert main(["task", "start", "--id", task_id, "--session", "laptop-session"]) == 0
    _close_pass(tmp_path=tmp_path, launcher=launcher, at=NOW)
    assert _stored(task_id=task_id).step == "working"


@pytest.mark.parametrize("order", [0, 1])
def test_a_session_result_merged_against_a_close_goes_to_review(tmp_path: Path, order: int) -> None:
    task_id, launcher = _rule_started_in_review(tmp_path=tmp_path)
    base = _stored(task_id=task_id)
    closed = closed_by_rule(task=base, days=3)
    session = (
        _apply_start(task=base, updates={}, session_id="laptop")
        .with_section(name=TASK_SECTION_RESULT, text="A better answer.")
        .with_fields(fields={"step": "in_review"})
    )
    ours, theirs = (closed, session) if order == 0 else (session, closed)
    _merge_into_store(task_id=task_id, base=base, ours=ours, theirs=theirs)
    _close_pass(tmp_path=tmp_path, launcher=launcher, at=NOW)
    assert _stored(task_id=task_id).step == "in_review"


def test_a_session_bound_while_the_run_worked_keeps_the_result_open(tmp_path: Path) -> None:
    task_id, launcher = _carded(tmp_path=tmp_path)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert main(["task", "start", "--id", task_id, "--session", "attached-session"]) == 0
    launcher.finish(
        runs=RunStore(),
        task_id=task_id,
        structured={"outcome": "done", "result": "Found it.", "questions": []},
    )
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    _age_evidence(task_id=task_id, days=0)
    _close_pass(tmp_path=tmp_path, launcher=launcher)
    assert _stored(task_id=task_id).step != "done"


def test_a_bound_session_keeps_a_rule_result_open(tmp_path: Path) -> None:
    task_id, launcher = _rule_started_in_review(tmp_path=tmp_path)
    _age_evidence(task_id=task_id, days=0)
    SessionTasks().bind(session_id="review-session", task_id=task_id)
    _close_pass(tmp_path=tmp_path, launcher=launcher)
    assert _stored(task_id=task_id).step == "in_review"


def test_an_oversized_quiet_period_turns_autonomy_off_and_never_breaks_a_pass(
    tmp_path: Path,
) -> None:
    assert (
        _config(autonomy={"projects": [PROJECT], "close_after_days": 2147483647}).autonomy.rule
        is None
    )
    task_id, _ = _rule_started_in_review(tmp_path=tmp_path)
    _age_evidence(task_id=task_id, days=0)
    huge = AutonomyRule(projects=(PROJECT,), close_after_days=2147483647)
    assert close_refusal(task=_stored(task_id=task_id), autonomy=Autonomy(rule=huge), now=QUIET)


def test_a_reply_sent_while_the_run_worked_keeps_its_result_open(tmp_path: Path) -> None:
    task_id, launcher = _carded(tmp_path=tmp_path)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    _say(task_id=task_id, text="Stop, this is the wrong task")
    launcher.finish(
        runs=RunStore(),
        task_id=task_id,
        structured={"outcome": "done", "result": "Found it.", "questions": []},
    )
    # The follow-up run waits (no sandbox proof this pass), and the reply is taken from the inbox.
    _runner(launcher=launcher, tmp_path=tmp_path, proof="not proven").tick()
    assert _stored(task_id=task_id).step == "in_review"
    TaskStore().edit(
        task_id=task_id, message="inbox taken", change=lambda task: mark_read(task=task)
    )
    _age_evidence(task_id=task_id, days=0)
    _close_pass(tmp_path=tmp_path, launcher=launcher)
    assert _stored(task_id=task_id).step != "done"


def test_once_the_owner_writes_on_rule_work_the_rule_never_closes_it(tmp_path: Path) -> None:
    task_id, launcher = _rule_started_in_review(tmp_path=tmp_path)
    _say(task_id=task_id, text="Stop, this is the wrong account")
    TaskStore().edit(
        task_id=task_id, message="inbox taken", change=lambda task: mark_read(task=task)
    )
    _say(task_id=task_id, text="Use bullet points")
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    launcher.finish(
        runs=RunStore(),
        task_id=task_id,
        structured={"outcome": "done", "result": "Bulleted.", "questions": []},
    )
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    task = _stored(task_id=task_id)
    assert task.step == "in_review" and not task.field(key=FIELD_RULE_RESULT)


def test_a_task_the_owner_ever_wrote_on_is_never_closed_by_rule(tmp_path: Path) -> None:
    task_id, _ = _rule_started_in_review(tmp_path=tmp_path)
    _say(task_id=task_id, text="Wrong account. Use account B.")
    # Even with the reply read and the grant on file, as after a Reopen and a new grant.
    task = mark_read(task=_stored(task_id=task_id))
    assert is_rule_started(task=task) and task.step == "in_review"
    assert not with_rule_result(task=task, has_result=True).field(key=FIELD_RULE_RESULT)


def test_a_result_with_any_question_is_never_closed_by_rule(tmp_path: Path) -> None:
    task_id, launcher = _carded(tmp_path=tmp_path)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    question = {
        "question": "Which cutoff?",
        "recommendation": "June",
        "options": ["June", "July"],
        "if_wrong": "totals shift",
        "blocks": "nothing",
        "details": "",
        "required": False,
    }
    launcher.finish(
        runs=RunStore(),
        task_id=task_id,
        structured={"outcome": "done", "result": "Found it.", "questions": [question]},
    )
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert not _stored(task_id=task_id).field(key=FIELD_RULE_RESULT)


def test_a_result_written_by_hand_clears_the_rules_evidence(tmp_path: Path) -> None:
    task_id, _ = _rule_started_in_review(tmp_path=tmp_path)
    assert _stored(task_id=task_id).field(key=FIELD_RULE_RESULT)
    assert main(["task", "step", "--id", task_id, "--result", "Totals do not reconcile"]) == 0
    assert not _stored(task_id=task_id).field(key=FIELD_RULE_RESULT)


def test_a_question_the_parser_drops_still_keeps_the_result_open(tmp_path: Path) -> None:
    task_id, launcher = _carded(tmp_path=tmp_path)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    unreadable = {"question": "", "required": True, "details": "Which cutoff should I use?"}
    launcher.finish(
        runs=RunStore(),
        task_id=task_id,
        structured={"outcome": "done", "result": "Found it.", "questions": [unreadable]},
    )
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert not _stored(task_id=task_id).field(key=FIELD_RULE_RESULT)


def test_a_reply_reopens_a_rule_closed_task_even_with_the_runner_off(tmp_path: Path) -> None:
    task_id, launcher = _rule_started_in_review(tmp_path=tmp_path)
    _age_evidence(task_id=task_id, days=0)
    _close_pass(tmp_path=tmp_path, launcher=launcher)
    assert _stored(task_id=task_id).step == "done"
    assert main(["task", "say", "--id", task_id, "--text", "The totals are wrong."]) == 0
    assert _stored(task_id=task_id).step == "in_review"


def test_a_task_moved_back_to_review_by_hand_is_not_closed_again(tmp_path: Path) -> None:
    task_id, launcher = _rule_started_in_review(tmp_path=tmp_path)
    _age_evidence(task_id=task_id, days=0)
    _close_pass(tmp_path=tmp_path, launcher=launcher)
    assert _stored(task_id=task_id).step == "done"
    assert (
        main(
            ["task", "step", "--id", task_id, "--step", "in_review", "--missing", "Verify totals."]
        )
        == 0
    )
    _close_pass(tmp_path=tmp_path, launcher=launcher)
    assert _stored(task_id=task_id).step == "in_review"


def test_a_task_moved_by_hand_while_the_run_worked_is_never_closed_by_rule(
    tmp_path: Path,
) -> None:
    task_id, launcher = _carded(tmp_path=tmp_path)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    step = [
        "task",
        "step",
        "--id",
        task_id,
        "--step",
        "in_review",
        "--missing",
        "Finance sign-off.",
    ]
    assert main(step) == 0
    launcher.finish(
        runs=RunStore(),
        task_id=task_id,
        structured={"outcome": "done", "result": "Found it.", "questions": []},
    )
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    task = _stored(task_id=task_id)
    assert not task.field(key=FIELD_RULE_RESULT)
    assert close_refusal(task=task, autonomy=_config().autonomy, now=QUIET)


def test_a_dropped_then_restarted_task_is_never_closed_by_rule(tmp_path: Path) -> None:
    task_id, _ = _rule_started_in_review(tmp_path=tmp_path)
    assert main(["task", "drop", "--id", task_id]) == 0
    assert main(["task", "step", "--id", task_id, "--step", "card_ready"]) == 0
    task = _stored(task_id=task_id).with_fields(fields={"step": "in_review"})
    assert not with_rule_result(task=task, has_result=True).field(key=FIELD_RULE_RESULT)


def test_a_blocker_recorded_by_hand_keeps_a_rule_result_open(tmp_path: Path) -> None:
    task_id, launcher = _rule_started_in_review(tmp_path=tmp_path)
    _age_evidence(task_id=task_id, days=0)
    assert main(["task", "step", "--id", task_id, "--missing", "Finance sign-off required."]) == 0
    _close_pass(tmp_path=tmp_path, launcher=launcher)
    assert _stored(task_id=task_id).step == "in_review"


def test_a_detail_edit_on_a_rule_closed_task_still_lets_a_reply_reopen_it(tmp_path: Path) -> None:
    task_id, launcher = _rule_started_in_review(tmp_path=tmp_path)
    _age_evidence(task_id=task_id, days=0)
    _close_pass(tmp_path=tmp_path, launcher=launcher)
    assert main(["task", "step", "--id", task_id, "--missing", "Ledger check."]) == 0
    _close_pass(tmp_path=tmp_path, launcher=launcher)
    assert _stored(task_id=task_id).step == "done"
    assert main(["task", "say", "--id", task_id, "--text", "The totals are wrong"]) == 0
    assert _stored(task_id=task_id).step == "in_review"


def test_filing_details_do_not_count_as_work_on_the_task(tmp_path: Path) -> None:
    task_id, launcher = _rule_started_in_review(tmp_path=tmp_path)
    _age_evidence(task_id=task_id, days=0)
    assert main(["task", "step", "--id", task_id, "--ticket", "EX-42"]) == 0
    assert not _stored(task_id=task_id).field(key="owner_touched")
    _close_pass(tmp_path=tmp_path, launcher=launcher)
    assert _stored(task_id=task_id).step == "done"


def test_a_blocker_on_file_keeps_a_rule_result_open_whatever_else(tmp_path: Path) -> None:
    task_id, launcher = _rule_started_in_review(tmp_path=tmp_path)
    _age_evidence(task_id=task_id, days=0)
    blocked = _stored(task_id=task_id).with_section(name="Missing", text="Finance sign-off.")
    TaskStore().path_for(task_id=task_id).write_text(render_task(task=blocked), encoding="utf-8")
    _close_pass(tmp_path=tmp_path, launcher=launcher)
    assert _stored(task_id=task_id).step == "in_review"
    assert not with_rule_result(task=blocked, has_result=True).field(key=FIELD_RULE_RESULT)


def test_a_new_result_on_a_rule_closed_task_goes_back_to_review(tmp_path: Path) -> None:
    task_id, launcher = _rule_started_in_review(tmp_path=tmp_path)
    _age_evidence(task_id=task_id, days=0)
    _close_pass(tmp_path=tmp_path, launcher=launcher)
    assert main(["task", "step", "--id", task_id, "--result", "The totals differ by 100"]) == 0
    assert _stored(task_id=task_id).step == "in_review"


def test_progress_by_a_session_restarted_on_a_rule_closed_task_stays_working(
    tmp_path: Path,
) -> None:
    task_id, launcher = _rule_started_in_review(tmp_path=tmp_path)
    _age_evidence(task_id=task_id, days=0)
    _close_pass(tmp_path=tmp_path, launcher=launcher)
    assert main(["task", "start", "--id", task_id, "--session", "local-session"]) == 0
    assert main(["task", "step", "--id", task_id, "--result", "Checked two rows so far"]) == 0
    task = _stored(task_id=task_id)
    assert task.step == "working" and not task.field(key=FIELD_CLOSED_BY)


def test_a_session_start_on_a_big_rule_closed_task_opens_it(tmp_path: Path) -> None:
    task_id, launcher = _rule_started_in_review(tmp_path=tmp_path)
    big = _stored(task_id=task_id).with_fields(fields={"size": "big"})
    TaskStore().path_for(task_id=task_id).write_text(render_task(task=big), encoding="utf-8")
    _age_evidence(task_id=task_id, days=0)
    _close_pass(tmp_path=tmp_path, launcher=launcher)
    assert _stored(task_id=task_id).step == "done"
    assert main(["task", "start", "--id", task_id, "--session", "local"]) == 0
    assert _stored(task_id=task_id).step == "card_ready"
