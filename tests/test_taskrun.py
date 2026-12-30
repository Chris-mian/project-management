"""The background runner: what it starts, what it files, and what it never does."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from spine.cli import main
from spine.guard.worker import PHASE_CARD, PHASE_WORK
from spine.task import _apply_ask, _apply_card, _apply_start
from spine.task.merge import merge_task_texts
from spine.task.messages import add_message, unread
from spine.task.model import Task, now_stamp, parse_task, render_task
from spine.task.store import SessionTasks, TaskStore, machine_name
from spine.taskboard.board import waits_on_you
from spine.taskrun.config import RunnerConfigError, load_config, parse_config
from spine.taskrun.launch import ALWAYS_DENIED, LaunchError, LaunchSpec, build_command
from spine.taskrun.results import CARD_FAILED_QUESTION, HARD_STOP_QUESTION, settle_failure
from spine.taskrun.state import Run, RunStore
from spine.taskrun.tick import Runner, _repo_named_in, plan_for, tick_lock

SINCE = "2026-12-01T00:00:00-08:00"
NOW = datetime.fromisoformat("2026-12-10T12:00:00-08:00")
CARD_TEXT = "**Understood:** move the box.\n\n**Done means:**\n- [ ] the box moved"


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SPINE_HOME", str(tmp_path / "spine-home"))
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tmp_path / "tasks"))
    monkeypatch.setenv("SPINE_CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    monkeypatch.delenv("SPINE_TASK_PREFIX", raising=False)
    return tmp_path


def _config(*, repo_path: Path | None = None, since: str = SINCE):
    repos = {"widgets": {"path": str(repo_path), "bash_allow": ["just test"]}} if repo_path else {}
    return parse_config(
        text=json.dumps(
            {"enabled_on": [machine_name()], "since": since, "repos": repos, "max_parallel": 2}
        )
    )


class FakeLauncher:
    """Records what would be started; a test then writes the run's output itself."""

    def __init__(self) -> None:
        self.started: list[LaunchSpec] = []
        self.alive: set[str] = set()
        self.stopped: list[str] = []
        self.fail_with: str | None = None

    def start(self, *, spec: LaunchSpec, runs: RunStore, claude_binary: str) -> Run:
        if self.fail_with:
            raise LaunchError(self.fail_with)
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
            worktree=spec.worktree,
            branch=spec.branch,
        )

    def is_alive(self, *, run: Run) -> bool:
        return run.task_id in self.alive

    def stop(self, *, run: Run) -> None:
        self.stopped.append(run.task_id)
        self.alive.discard(run.task_id)

    def finish(
        self, *, runs: RunStore, task_id: str, structured: dict | None, cost: float = 0.5
    ) -> None:
        """The run ends and leaves this output behind."""
        self.alive.discard(task_id)
        run = runs.get(task_id=task_id)
        assert run is not None
        payload: dict[str, object] = {"is_error": structured is None, "total_cost_usd": cost}
        if structured is None:
            payload["result"] = "the model gave up"
        else:
            payload["structured_output"] = structured
        Path(run.output_path).write_text(json.dumps(payload), encoding="utf-8")


def _runner(*, launcher: FakeLauncher, config=None, now: datetime = NOW, tmp_path: Path) -> Runner:
    return Runner(
        config=config or _config(),
        store=TaskStore(),
        runs=RunStore(),
        launcher=launcher,
        now=now,
        projects_dir=tmp_path / "projects",
    )


def _add(*, source: str = "t", title: str = "Move the box") -> Task:
    return TaskStore().add(title=title, request=title, source=source)


def _card_output(*, kind: str = "investigation", repo: str = "") -> dict[str, str]:
    return {
        "title": "Move the box to the shelf",
        "kind": kind,
        "size": "small",
        "goal": "tidy",
        "repo": repo,
        "card": CARD_TEXT,
    }


def _stored(*, task_id: str) -> Task:
    task = TaskStore().get(task_id=task_id)
    assert task is not None
    return task


# --- settings ---------------------------------------------------------------------------


def test_no_settings_file_means_the_runner_is_off(isolated_env: Path) -> None:
    assert load_config() is None


def test_settings_fill_in_limits_and_refuse_a_repo_without_a_path() -> None:
    config = _config()
    assert config.is_enabled_here and config.card.max_minutes > 0 and config.work.max_budget_usd > 0
    with pytest.raises(RunnerConfigError):
        parse_config(text=json.dumps({"repos": {"widgets": {}}}))
    with pytest.raises(RunnerConfigError):
        parse_config(text="not json")


def test_a_machine_not_listed_is_not_enabled() -> None:
    config = parse_config(text=json.dumps({"enabled_on": ["some-other-machine"]}))
    assert not config.is_enabled_here


# --- what gets started ------------------------------------------------------------------


def test_a_handed_off_task_gets_a_card_run_without_anyone_asking(isolated_env: Path) -> None:
    task = _add()
    plan = plan_for(task=task, config=_config(), has_session=False, now=NOW)
    assert plan is not None and plan.phase == PHASE_CARD


def _age(*, task_id: str, hours: float) -> None:
    """Rewrite when a task was last touched, which every ordinary edit sets to now."""
    path = TaskStore().path_for(task_id=task_id)
    stamp = (NOW - timedelta(hours=hours)).isoformat(timespec="seconds")
    text = re.sub(r"(?m)^updated_at:.*$", f"updated_at: {stamp}", path.read_text(encoding="utf-8"))
    path.write_text(text, encoding="utf-8")


@pytest.mark.parametrize(("since", "starts"), [("", True), ("2099-01-01T00:00:00-08:00", False)])
def test_cards_wait_for_the_switch_on_time_when_there_is_one(since: str, starts: bool) -> None:
    plan = plan_for(task=_add(), config=_config(since=since), has_session=False, now=NOW)
    assert (plan is not None) is starts


@pytest.mark.parametrize(
    ("source", "has_session"), [("import", False), ("session", False), ("t", True)]
)
def test_a_task_nobody_handed_over_gets_its_card_once_it_is_quiet(
    source: str, has_session: bool
) -> None:
    task_id = _add(source=source).task_id
    _age(task_id=task_id, hours=20)
    touched = _stored(task_id=task_id)
    assert plan_for(task=touched, config=_config(), has_session=has_session, now=NOW) is None
    _age(task_id=task_id, hours=25)
    quiet = _stored(task_id=task_id)
    plan = plan_for(task=quiet, config=_config(), has_session=has_session, now=NOW)
    assert plan is not None and plan.phase == PHASE_CARD and plan.is_backlog


def test_a_message_on_a_backlog_task_has_its_card_written_at_once() -> None:
    task_id = _add(source="session").task_id
    TaskStore().edit(
        task_id=task_id,
        message="say",
        change=lambda task: add_message(task=task, author="you", text="do this one"),
    )
    _age(task_id=task_id, hours=0)
    plan = plan_for(task=_stored(task_id=task_id), config=_config(), has_session=False, now=NOW)
    assert plan is not None and plan.messages == ("do this one",) and not plan.is_backlog


@pytest.mark.parametrize("held_by", [{"owner": "laptop:s1"}, {"session_claim": "c1"}])
def test_a_message_on_a_task_a_session_holds_is_left_to_the_session(held_by: dict) -> None:
    task_id = _add(source="session").task_id
    TaskStore().update(task_id=task_id, **held_by)
    _say(task_id=task_id, text="use the other shelf")
    _age(task_id=task_id, hours=1)
    held = _stored(task_id=task_id)
    assert plan_for(task=held, config=_config(), has_session=False, now=NOW) is None


def test_a_session_keeps_a_task_it_takes_during_or_after_a_rewrite(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task_id = _quiet_backlog(count=1)[0]
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    launcher.finish(runs=RunStore(), task_id=task_id, structured=_card_output())
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    _say(task_id=task_id, text="other shelf")
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    TaskStore().edit(
        task_id=task_id,
        message="card",
        change=lambda task: _apply_card(task=task, card="Goal: mine", updates={"size": "big"}),
    )
    launcher.finish(runs=RunStore(), task_id=task_id, structured=_card_output())
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    kept = _stored(task_id=task_id)
    assert kept.card == "Goal: mine"
    going = kept.with_fields(fields={"step": "go", "go_by": "dashboard 2026-12-10T11:00:00-08:00"})
    assert plan_for(task=going, config=_config(), has_session=False, now=NOW) is None


def test_a_card_that_cannot_start_on_an_old_session_task_asks_once(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    launcher.fail_with = "no model"
    task_id = _add(source="session").task_id
    TaskStore().update(task_id=task_id, session_claim="c1")
    _age(task_id=task_id, hours=25)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert _stored(task_id=task_id).step == "needs_you"


def test_backlog_cards_start_last_and_do_not_wait_on_chris(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    old = [_add(source="import", title=f"Old {number}").task_id for number in range(2)]
    for task_id in old:
        _age(task_id=task_id, hours=25)
    sent = _add().task_id
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert [spec.task_id for spec in launcher.started] == [sent, old[0]]
    for task_id in (sent, old[0]):
        launcher.finish(runs=RunStore(), task_id=task_id, structured=_card_output())
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    carded = _stored(task_id=old[0])
    assert carded.step == "card_ready" and carded.has_card
    assert not waits_on_you(task=carded, now=NOW)
    assert waits_on_you(task=_stored(task_id=sent), now=NOW)
    # Go still starts the work, and from then on it is a task like any other.
    TaskStore().update(task_id=old[0], step="go", go_by="dashboard 2026-12-10T11:00:00-08:00")
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert _stored(task_id=old[0]).step == "working"
    assert _stored(task_id=old[0]).field(key="backlog") == ""


def _quiet_backlog(*, count: int) -> list[str]:
    ids = [_add(source="session", title=f"Old {number}").task_id for number in range(count)]
    for task_id in ids:
        _age(task_id=task_id, hours=25)
    return ids


def test_an_outage_asks_about_one_backlog_card_not_all(isolated_env: Path, tmp_path: Path) -> None:
    launcher = FakeLauncher()
    old = _quiet_backlog(count=4)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert [spec.task_id for spec in launcher.started] == old[:1], "one at a time"
    launcher.finish(runs=RunStore(), task_id=old[0], structured=None)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    waiting = [
        task.task_id for task in TaskStore().open_tasks() if waits_on_you(task=task, now=NOW)
    ]
    assert waiting == old[:1] and len(launcher.started) == 1
    sent = _add().task_id
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert [spec.task_id for spec in launcher.started] == [old[0], sent]


def _say(*, task_id: str, text: str) -> None:
    TaskStore().edit(
        task_id=task_id,
        message="say",
        change=lambda current: add_message(task=current, author="you", text=text),
    )


def test_the_backlog_stays_held_back_while_the_failed_card_is_tried_again(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    first, second = _quiet_backlog(count=2)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    launcher.finish(runs=RunStore(), task_id=first, structured=None)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    _say(task_id=first, text="try again")
    launcher.fail_with = "no model"
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert _stored(task_id=second).step == "saved"
    launcher.fail_with = None
    _say(task_id=first, text="and again")
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert [spec.task_id for spec in launcher.started] == [first, first]
    launcher.finish(runs=RunStore(), task_id=first, structured=_card_output())
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert waits_on_you(task=_stored(task_id=first), now=NOW)
    assert [spec.task_id for spec in launcher.started] == [first, first, second]


def test_a_failed_rewrite_of_a_card_is_tried_again_on_a_reply(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task_id = _add().task_id
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    for text, structured in (
        ("other shelf", _card_output()),
        ("again", None),
        ("", _card_output()),
    ):
        launcher.finish(runs=RunStore(), task_id=task_id, structured=structured)
        _runner(launcher=launcher, tmp_path=tmp_path).tick()
        if text:
            _say(task_id=task_id, text=text)
            _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert [spec.policy.phase for spec in launcher.started] == [PHASE_CARD] * 3
    assert "other shelf" in launcher.started[2].prompt, "the failed try had the correction"
    task = _stored(task_id=task_id)
    assert task.step == "card_ready" and task.open_question_count == 0
    assert task.section(name="Feedback").count("other shelf") == 1


def _session_card(task: Task) -> Task:
    return _apply_card(task=task, card="Goal: mine", updates={"size": "big"})


def _synced(*, task_id: str, base: str, laptop: Task) -> Task:
    """The task file after the laptop's edit, made from `base`, meets what the runner wrote."""
    path = TaskStore().path_for(task_id=task_id)
    merged = merge_task_texts(
        base=base, ours=path.read_text(encoding="utf-8"), theirs=render_task(task=laptop)
    )
    assert merged is not None
    path.write_text(merged, encoding="utf-8")
    return _stored(task_id=task_id)


@pytest.mark.parametrize("is_card_ok", [True, False])
def test_a_session_card_and_the_reply_survive_a_run_started_before_they_synced(
    isolated_env: Path, tmp_path: Path, is_card_ok: bool
) -> None:
    launcher = FakeLauncher()
    task_id = _add(source="import").task_id
    _say(task_id=task_id, text="use staging data")
    base = TaskStore().path_for(task_id=task_id).read_text(encoding="utf-8")
    laptop = _session_card(_stored(task_id=task_id))
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert len(launcher.started) == 1 and not unread(task=_stored(task_id=task_id))
    _synced(task_id=task_id, base=base, laptop=laptop)
    output = _card_output() if is_card_ok else None
    launcher.finish(runs=RunStore(), task_id=task_id, structured=output)
    for _pass in range(2):
        _runner(launcher=launcher, tmp_path=tmp_path).tick()
    kept = _stored(task_id=task_id)
    assert (kept.card, kept.step, kept.open_question_count) == ("Goal: mine", "card_ready", 0)
    assert [message.text for message in unread(task=kept)] == ["use staging data"]
    assert len(launcher.started) == 1, "the task is the session's"


def test_a_failed_rewrite_that_meets_a_session_card_closes_and_leaves_the_reply(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task_id = _quiet_backlog(count=1)[0]
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    launcher.finish(runs=RunStore(), task_id=task_id, structured=_card_output())
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    _say(task_id=task_id, text="other shelf")
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    base = TaskStore().path_for(task_id=task_id).read_text(encoding="utf-8")
    laptop = _session_card(_stored(task_id=task_id))
    launcher.finish(runs=RunStore(), task_id=task_id, structured=None)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert _synced(task_id=task_id, base=base, laptop=laptop).card == "Goal: mine"
    _say(task_id=task_id, text="and the lid")
    for _pass in range(2):
        _runner(launcher=launcher, tmp_path=tmp_path).tick()
    kept = _stored(task_id=task_id)
    assert (kept.card, kept.step, kept.open_question_count) == ("Goal: mine", "card_ready", 0)
    assert [message.text for message in unread(task=kept)] == ["other shelf", "and the lid"]
    assert len(launcher.started) == 2
    going = kept.with_fields(fields={"step": "go", "go_by": f"dashboard {now_stamp()}"})
    assert plan_for(task=going, config=_config(), has_session=False, now=NOW) is None


def test_a_failed_card_closes_when_a_later_session_card_leaves_the_task_card_ready(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task_id = _add(source="import").task_id
    _say(task_id=task_id, text="use staging data")
    path = TaskStore().path_for(task_id=task_id)
    base = path.read_text(encoding="utf-8")
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    launcher.finish(runs=RunStore(), task_id=task_id, structured=None)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    _age(task_id=task_id, hours=1)
    laptop = _session_card(parse_task(text=base)).with_fields(
        fields={"updated_at": NOW.isoformat(timespec="seconds")}
    )
    merged = _synced(task_id=task_id, base=base, laptop=laptop)
    assert merged.step == "card_ready" and merged.open_question_count == 1
    for _pass in range(2):
        _runner(launcher=launcher, tmp_path=tmp_path).tick()
    kept = _stored(task_id=task_id)
    assert (kept.card, kept.step, kept.open_question_count) == ("Goal: mine", "card_ready", 0)
    assert [message.text for message in unread(task=kept)] == ["use staging data"]
    assert len(launcher.started) == 1


def test_a_session_that_resumes_a_sent_task_gets_a_day_to_card_it(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task_id = _add().task_id
    TaskStore().update(task_id=task_id, owner="laptop:s1")
    _age(task_id=task_id, hours=25)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    TaskStore().edit(
        task_id=task_id,
        message="start",
        change=lambda task: _apply_start(task=task, updates={"size": "big"}, session_id="s1"),
    )
    launcher.finish(runs=RunStore(), task_id=task_id, structured=_card_output())
    for _pass in range(2):
        _runner(launcher=launcher, tmp_path=tmp_path).tick()
    _age(task_id=task_id, hours=1)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert len(launcher.started) == 1 and not _stored(task_id=task_id).has_card
    TaskStore().edit(task_id=task_id, message="card", change=_session_card)
    going = _stored(task_id=task_id).with_fields(
        fields={"step": "go", "go_by": f"dashboard {now_stamp()}"}
    )
    plan = plan_for(task=going, config=_config(), has_session=False, now=NOW)
    assert plan is not None and plan.phase == PHASE_WORK, "the board's Go still starts it"


def test_a_reply_about_a_hard_stop_before_go_has_the_card_written_again(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task_id = _add().task_id
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    launcher.finish(runs=RunStore(), task_id=task_id, structured=_card_output())
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    question = HARD_STOP_QUESTION.format(what="a query with no time limit")
    TaskStore().edit(
        task_id=task_id,
        message="hard stop",
        change=lambda task: _apply_ask(task=task, question=question),
    )
    _say(task_id=task_id, text="use the snapshot")
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert [spec.policy.phase for spec in launcher.started] == [PHASE_CARD] * 2
    assert "use the snapshot" in launcher.started[1].prompt
    launcher.finish(runs=RunStore(), task_id=task_id, structured=_card_output())
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    task = _stored(task_id=task_id)
    assert task.step == "card_ready" and task.open_question_count == 0


def test_a_session_that_takes_a_task_during_a_retry_is_not_raced_by_another(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task_id = _quiet_backlog(count=1)[0]
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    launcher.finish(runs=RunStore(), task_id=task_id, structured=None)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    _say(task_id=task_id, text="try again")
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    TaskStore().edit(
        task_id=task_id,
        message="start",
        change=lambda task: _apply_start(
            task=task, updates={"size": "big", "owner": "laptop:s1"}, session_id="s1"
        ),
    )
    launcher.finish(runs=RunStore(), task_id=task_id, structured=_card_output())
    for _pass in range(2):
        _runner(launcher=launcher, tmp_path=tmp_path).tick()
    task = _stored(task_id=task_id)
    assert len(launcher.started) == 2
    assert (task.step, task.has_card, task.open_question_count) == ("saved", False, 0)
    assert [message.text for message in unread(task=task)] == ["try again"]


def test_a_board_go_survives_a_late_failure_of_the_first_card(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task = _add()
    TaskStore().edit(task_id=task.task_id, message="card", change=_session_card)
    question = CARD_FAILED_QUESTION.format(detail="no model")
    TaskStore().edit(
        task_id=task.task_id,
        message="sync",
        change=lambda current: _apply_ask(task=current, question=question).with_fields(
            fields={"run": "background", "go_by": f"dashboard {now_stamp()}", "kind": "doc"}
        ),
    )
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert [spec.policy.phase for spec in launcher.started] == [PHASE_WORK]
    assert _stored(task_id=task.task_id).open_question_count == 0


@pytest.mark.parametrize("asked", [CARD_FAILED_QUESTION.format(detail="no model"), ""])
@pytest.mark.parametrize("has_card", [True, False])
def test_a_session_gets_what_the_runner_left_however_its_runs_ended(
    isolated_env: Path, tmp_path: Path, asked: str, has_card: bool
) -> None:
    launcher = FakeLauncher()
    task_id = _add(source="import").task_id
    _say(task_id=task_id, text="staging only")

    def after_sync(task: Task) -> Task:
        task = _session_card(task) if has_card else task
        task = _apply_ask(task=task, question=asked) if asked else task
        return task.with_fields(
            fields={
                "session_claim": "c1",
                "run": "background",
                "messages_read": "1",
                "runner_read_before": "0",
            }
        )

    TaskStore().edit(task_id=task_id, message="sync", change=after_sync)
    for _pass in range(2):
        _runner(launcher=launcher, tmp_path=tmp_path).tick()
    task = _stored(task_id=task_id)
    assert [message.text for message in unread(task=task)] == ["staging only"]
    assert task.step == ("card_ready" if has_card else "saved")
    assert task.open_question_count == 0 and not launcher.started


def test_a_dropped_card_run_asks_nothing_about_its_hard_stops(
    isolated_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launcher = FakeLauncher()
    config = replace(_config(), trust="full")
    monkeypatch.setattr("spine.taskrun.tick.hard_stops_logged", lambda log_path: ("a query",))
    task_id = _quiet_backlog(count=1)[0]
    _runner(launcher=launcher, config=config, tmp_path=tmp_path).tick()
    TaskStore().edit(
        task_id=task_id,
        message="start",
        change=lambda task: _apply_start(task=task, updates={"size": "big"}, session_id="s1"),
    )
    launcher.finish(runs=RunStore(), task_id=task_id, structured=_card_output())
    _runner(launcher=launcher, config=config, tmp_path=tmp_path).tick()
    task = _stored(task_id=task_id)
    assert (task.step, task.open_question_count) == ("saved", 0)


def test_a_late_failure_on_a_sent_task_leaves_it_with_the_session_working_on_it(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task_id = _add().task_id
    question = CARD_FAILED_QUESTION.format(detail="no model")

    def after_sync(task: Task) -> Task:
        updates = {"size": "small", "owner": "laptop:s1"}
        task = _apply_start(task=task, updates=updates, session_id="s1")
        task = _apply_card(task=task, card="Goal: mine", updates={})
        return _apply_ask(task=task, question=question).with_fields(fields={"run": "background"})

    TaskStore().edit(task_id=task_id, message="sync", change=after_sync)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    task = _stored(task_id=task_id)
    assert (task.step, task.open_question_count) == ("working", 0) and not launcher.started


@pytest.mark.parametrize("is_synced_late", [True, False])
def test_a_session_card_on_a_sent_task_and_its_correction_outlast_a_card_run(
    isolated_env: Path, tmp_path: Path, is_synced_late: bool
) -> None:
    launcher = FakeLauncher()
    task_id = _add().task_id
    TaskStore().update(task_id=task_id, owner="laptop:s1")
    _say(task_id=task_id, text="use staging")
    _age(task_id=task_id, hours=25)
    base = TaskStore().path_for(task_id=task_id).read_text(encoding="utf-8")
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    if is_synced_late:
        launcher.finish(runs=RunStore(), task_id=task_id, structured=_card_output())
        _runner(launcher=launcher, tmp_path=tmp_path).tick()
    _age(task_id=task_id, hours=1)
    laptop = _session_card(parse_task(text=base)).with_fields(
        fields={"updated_at": NOW.isoformat(timespec="seconds")}
    )
    _synced(task_id=task_id, base=base, laptop=laptop)
    if not is_synced_late:
        launcher.finish(runs=RunStore(), task_id=task_id, structured=_card_output())
    for _pass in range(3):
        _runner(launcher=launcher, tmp_path=tmp_path).tick()
    task = _stored(task_id=task_id)
    assert (task.card, task.step) == ("Goal: mine", "card_ready")
    assert [message.text for message in unread(task=task)] == ["use staging"]
    assert len(launcher.started) == 1
    # Go on the board hands it to the runner.
    TaskStore().update(task_id=task_id, step="go", go_by=f"dashboard {now_stamp()}", kind="doc")
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert launcher.started[1].policy.phase == PHASE_WORK


@pytest.mark.parametrize("owner", ["", "laptop:s1"])
def test_a_failure_answered_from_the_command_line_is_a_reply(
    isolated_env: Path, tmp_path: Path, owner: str
) -> None:
    launcher = FakeLauncher()
    first, second = _quiet_backlog(count=2)
    TaskStore().update(task_id=first, owner=owner)
    _age(task_id=first, hours=25)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    launcher.finish(runs=RunStore(), task_id=first, structured=None)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert main(["task", "answer", "--id", first, "--n", "1", "--text", "use staging"]) == 0
    asked = _stored(task_id=first)
    assert asked.step == "needs_you" and asked.open_question_count == 0
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert [spec.task_id for spec in launcher.started] == [first, first]
    assert "use staging" in launcher.started[1].prompt
    launcher.finish(runs=RunStore(), task_id=first, structured=_card_output())
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert _stored(task_id=first).step == "card_ready"
    assert launcher.started[2].task_id == second


@pytest.mark.parametrize(("size", "step"), [("big", "card_ready"), ("small", "working")])
def test_a_session_that_takes_a_task_after_its_failed_card_was_answered_is_not_stuck(
    isolated_env: Path, tmp_path: Path, size: str, step: str
) -> None:
    launcher = FakeLauncher()
    task_id = _add().task_id
    settle_failure(store=TaskStore(), task_id=task_id, is_card=True, detail="no model")
    assert main(["task", "answer", "--id", task_id, "--n", "1", "--text", "use staging"]) == 0

    def taken(task: Task) -> Task:
        updates = {"size": size, "owner": "laptop:s1"}
        return _apply_card(task=task, card="Goal: mine", updates=updates)

    TaskStore().edit(task_id=task_id, message="card", change=taken)
    assert _stored(task_id=task_id).step == "needs_you"
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    task = _stored(task_id=task_id)
    assert (task.step, task.card) == (step, "Goal: mine")
    assert [message.text for message in unread(task=task)] == ["use staging"]
    assert not launcher.started


def test_an_answer_to_a_sessions_own_question_does_not_replace_its_card(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task_id = _add().task_id
    # As an older version left it: the runner's marks, and no claim from the session.
    TaskStore().edit(
        task_id=task_id,
        message="card",
        change=lambda task: _apply_ask(
            task=_session_card(task).with_fields(
                fields={"session_claim": "", "run": "background", "prepared_by": "runner"}
            ),
            question="Which data?",
        ),
    )
    assert main(["task", "answer", "--id", task_id, "--n", "1", "--text", "use staging"]) == 0
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    task = _stored(task_id=task_id)
    # The runner's marks make it the runner's card, so with no go it waits for one again.
    assert (task.card, task.step) == ("Goal: mine", "card_ready")
    assert not launcher.started and not unread(task=task)


@pytest.mark.parametrize("is_closed_first", [True, False])
@pytest.mark.parametrize(
    ("go_by", "step"), [("", "card_ready"), (f"hook {SINCE}", "working")], ids=["before", "after"]
)
def test_an_answer_given_while_a_session_takes_the_task_is_kept(
    isolated_env: Path, tmp_path: Path, is_closed_first: bool, go_by: str, step: str
) -> None:
    launcher = FakeLauncher()
    task_id = _add().task_id
    settle_failure(store=TaskStore(), task_id=task_id, is_card=True, detail="no model")
    TaskStore().edit(task_id=task_id, message="card", change=_session_card)
    TaskStore().update(task_id=task_id, go_by=go_by)
    path = TaskStore().path_for(task_id=task_id)
    base = path.read_text(encoding="utf-8")
    assert main(["task", "answer", "--id", task_id, "--n", "1", "--text", "use staging"]) == 0
    if is_closed_first:
        laptop = _stored(task_id=task_id)
        path.write_text(base, encoding="utf-8")
        _runner(launcher=launcher, tmp_path=tmp_path).tick()
        _synced(task_id=task_id, base=base, laptop=laptop)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    task = _stored(task_id=task_id)
    assert (task.card, task.step) == ("Goal: mine", step)
    assert [message.text for message in unread(task=task)] == ["use staging"]
    assert not launcher.started


def test_a_hard_stop_answered_after_go_is_kept_when_a_retry_closes_it_first(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task_id = _add().task_id
    question = HARD_STOP_QUESTION.format(what="a query")
    TaskStore().edit(
        task_id=task_id,
        message="hard stop",
        change=lambda task: _apply_ask(task=task, question=question).with_fields(
            fields={"run": "background"}
        ),
    )
    _say(task_id=task_id, text="try again")
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    path = TaskStore().path_for(task_id=task_id)
    base = path.read_text(encoding="utf-8")
    assert main(["task", "go", "--id", task_id, "--by", "cli"]) == 0
    assert main(["task", "answer", "--id", task_id, "--n", "1", "--text", "use staging"]) == 0
    laptop = _stored(task_id=task_id)
    path.write_text(base, encoding="utf-8")
    launcher.finish(runs=RunStore(), task_id=task_id, structured=_card_output())
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    merged = _synced(task_id=task_id, base=base, laptop=laptop)
    assert [message.text for message in unread(task=merged)] == ["use staging"]
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    # The go was given before there was a card. The answer goes into it, and it waits for one.
    assert "use staging" in launcher.started[1].prompt
    launcher.finish(runs=RunStore(), task_id=task_id, structured=_card_output())
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert _stored(task_id=task_id).step == "card_ready" and len(launcher.started) == 2
    assert main(["task", "go", "--id", task_id, "--by", "cli"]) == 0
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert launcher.started[2].policy.phase == PHASE_WORK


def test_a_session_told_to_go_while_the_run_is_made_ready_has_the_task_alone(
    isolated_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launcher = FakeLauncher()
    config = _config(repo_path=tmp_path / "widgets")
    task_id = _add().task_id
    fields = {"step": "go", "go_by": f"dashboard {now_stamp()}", "kind": "code", "repo": "widgets"}
    TaskStore().edit(
        task_id=task_id,
        message="go",
        change=lambda task: _session_card(task).with_fields(fields=fields),
    )

    def slow_worktree(**_: object) -> tuple[Path, str]:
        TaskStore().update(task_id=task_id, step="working", go_by=f"hook {SINCE}")
        return tmp_path / "tree", "task/box"

    monkeypatch.setattr("spine.taskrun.tick.ensure_worktree", slow_worktree)
    monkeypatch.setattr("spine.taskrun.tick.git_internals", lambda **_: ())
    _runner(launcher=launcher, config=config, tmp_path=tmp_path).tick()
    task = _stored(task_id=task_id)
    assert not launcher.started
    assert (task.step, task.open_question_count) == ("working", 0)


@pytest.mark.parametrize("is_card_ok", [True, False])
def test_a_card_a_session_was_told_to_go_on_is_not_replaced_by_a_rewrite(
    isolated_env: Path, tmp_path: Path, is_card_ok: bool
) -> None:
    launcher = FakeLauncher()
    task_id = _add().task_id
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    launcher.finish(runs=RunStore(), task_id=task_id, structured=_card_output())
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    approved = _stored(task_id=task_id).card
    _say(task_id=task_id, text="use staging")
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    TaskStore().update(task_id=task_id, step="working", go_by=f"hook {SINCE}")
    rewrite = {**_card_output(), "card": "Goal: another"} if is_card_ok else None
    launcher.finish(runs=RunStore(), task_id=task_id, structured=rewrite)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    task = _stored(task_id=task_id)
    assert (task.card, task.step, task.open_question_count) == (approved, "working", 0)
    assert [message.text for message in unread(task=task)] == ["use staging"]
    assert len(launcher.started) == 2


def test_a_hard_stop_from_an_older_version_goes_once_a_session_has_the_task(
    isolated_env: Path, tmp_path: Path
) -> None:
    task_id = _add().task_id
    question = HARD_STOP_QUESTION.format(what="a query")

    def upgraded(task: Task) -> Task:
        asked = _apply_ask(task=task, question=question).with_fields(fields={"run": "background"})
        return _session_card(asked)

    TaskStore().edit(task_id=task_id, message="card", change=upgraded)
    _runner(launcher=FakeLauncher(), tmp_path=tmp_path).tick()
    task = _stored(task_id=task_id)
    assert (task.card, task.step, task.open_question_count) == ("Goal: mine", "card_ready", 0)


def test_a_go_for_another_card_than_the_one_on_file_is_asked_for_again(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task_id = _add().task_id
    TaskStore().edit(task_id=task_id, message="card", change=_session_card)
    TaskStore().update(task_id=task_id, kind="doc")
    path = TaskStore().path_for(task_id=task_id)
    base = path.read_text(encoding="utf-8")
    laptop = _apply_card(task=_stored(task_id=task_id), card="Goal: production", updates={})
    assert main(["task", "go", "--id", task_id, "--by", "dashboard"]) == 0
    assert _synced(task_id=task_id, base=base, laptop=laptop).step == "go"
    TaskStore().edit(
        task_id=task_id,
        message="sync",
        change=lambda task: task.with_section(name="Card", text="Goal: production"),
    )
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    task = _stored(task_id=task_id)
    assert (task.step, task.go_by) == ("card_ready", "") and not launcher.started
    assert main(["task", "go", "--id", task_id, "--by", "dashboard"]) == 0
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert "Goal: production" in launcher.started[0].prompt


def test_a_session_that_takes_the_task_after_a_board_go_has_it_alone(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task_id = _add().task_id
    TaskStore().edit(task_id=task_id, message="card", change=_session_card)
    path = TaskStore().path_for(task_id=task_id)
    base = path.read_text(encoding="utf-8")
    earlier = (NOW - timedelta(minutes=5)).isoformat(timespec="seconds")
    later = (NOW - timedelta(minutes=3)).isoformat(timespec="seconds")
    laptop = parse_task(text=base).with_fields(
        fields={
            "step": "working",
            "go_by": f"hook {later}",
            "session_claim": f"{later} s2",
            "updated_at": later,
        }
    )
    TaskStore().update(task_id=task_id, step="go", go_by=f"dashboard {earlier}", kind="doc")
    _say(task_id=task_id, text="use staging")
    merged = _synced(task_id=task_id, base=base, laptop=laptop)
    assert merged.go_by.startswith("dashboard")
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert not launcher.started


def test_a_card_a_session_writes_after_a_board_go_asks_for_go_again(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task_id = _add().task_id
    TaskStore().edit(task_id=task_id, message="card", change=_session_card)
    assert main(["task", "go", "--id", task_id, "--by", "dashboard"]) == 0
    claim = (datetime.now().astimezone() + timedelta(minutes=1)).isoformat(timespec="seconds")
    TaskStore().edit(
        task_id=task_id,
        message="card",
        change=lambda task: _apply_card(task=task, card="Goal: other", updates={}).with_fields(
            fields={"session_claim": f"{claim} s2"}
        ),
    )
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    task = _stored(task_id=task_id)
    assert (task.step, task.go_by) == ("card_ready", "") and not launcher.started


def test_a_reply_after_a_failed_start_does_not_start_on_another_card(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task_id = _add().task_id
    TaskStore().edit(task_id=task_id, message="card", change=_session_card)
    TaskStore().update(task_id=task_id, kind="doc")
    assert main(["task", "go", "--id", task_id, "--by", "dashboard"]) == 0
    launcher.fail_with = "no model"
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert _stored(task_id=task_id).step == "needs_you"
    launcher.fail_with = None
    TaskStore().edit(
        task_id=task_id,
        message="sync",
        change=lambda task: task.with_section(name="Card", text="Goal: production"),
    )
    _say(task_id=task_id, text="try again")
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    task = _stored(task_id=task_id)
    assert not task.go_by
    assert PHASE_WORK not in [spec.policy.phase for spec in launcher.started]


def test_a_reply_that_comes_in_while_the_run_is_made_ready_is_planned_with(
    isolated_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launcher = FakeLauncher()
    config = _config(repo_path=tmp_path / "widgets")
    task_id = _add().task_id
    fields = {"step": "go", "go_by": f"dashboard {now_stamp()}", "kind": "code", "repo": "widgets"}
    TaskStore().edit(
        task_id=task_id,
        message="go",
        change=lambda task: _session_card(task).with_fields(fields=fields),
    )
    replies = ["use staging"]

    def slow_worktree(**_: object) -> tuple[Path, str]:
        if replies:
            _say(task_id=task_id, text=replies.pop())
        return tmp_path / "tree", "task/box"

    monkeypatch.setattr("spine.taskrun.tick.ensure_worktree", slow_worktree)
    monkeypatch.setattr("spine.taskrun.tick.git_internals", lambda **_: ())
    _runner(launcher=launcher, config=config, tmp_path=tmp_path).tick()
    assert not launcher.started
    _runner(launcher=launcher, config=config, tmp_path=tmp_path).tick()
    assert "use staging" in launcher.started[0].prompt


def test_a_run_still_going_when_a_session_card_gets_go_does_not_replace_it(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task_id = _add().task_id
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    TaskStore().edit(
        task_id=task_id,
        message="sync",
        change=lambda task: _session_card(task).with_fields(
            fields={"step": "go", "go_by": f"dashboard {now_stamp()}", "kind": "doc"}
        ),
    )
    launcher.finish(runs=RunStore(), task_id=task_id, structured=_card_output())
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    task = _stored(task_id=task_id)
    assert (task.card, task.step) == ("Goal: mine", "working")
    assert [spec.policy.phase for spec in launcher.started] == [PHASE_CARD, PHASE_WORK]


def test_a_reply_that_names_the_repository_starts_a_session_written_code_card(
    isolated_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launcher = FakeLauncher()
    monkeypatch.setattr(
        "spine.taskrun.tick.ensure_worktree", lambda **_: (tmp_path / "tree", "task/box")
    )
    monkeypatch.setattr("spine.taskrun.tick.git_internals", lambda **_: ())
    config = _config(repo_path=tmp_path / "widgets")
    task_id = _add().task_id
    TaskStore().edit(
        task_id=task_id,
        message="go",
        change=lambda task: _session_card(task).with_fields(
            fields={"step": "go", "go_by": f"dashboard {now_stamp()}", "kind": "code"}
        ),
    )
    _runner(launcher=launcher, config=config, tmp_path=tmp_path).tick()
    asked = _stored(task_id=task_id)
    assert asked.step == "needs_you" and "widgets" in asked.questions()[0][1]
    _say(task_id=task_id, text="it is in Widgets, thanks")
    _runner(launcher=launcher, config=config, tmp_path=tmp_path).tick()
    task = _stored(task_id=task_id)
    assert (task.step, task.field(key="repo")) == ("working", "widgets")
    assert [spec.policy.phase for spec in launcher.started] == [PHASE_WORK]


def test_a_hard_stop_on_a_backlog_card_holds_back_the_rest(
    isolated_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launcher = FakeLauncher()
    config = replace(_config(), trust="full")
    monkeypatch.setattr("spine.taskrun.tick.hard_stops_logged", lambda log_path: ("a query",))
    first, second = _quiet_backlog(count=2)
    _runner(launcher=launcher, config=config, tmp_path=tmp_path).tick()
    launcher.finish(runs=RunStore(), task_id=first, structured=_card_output())
    _runner(launcher=launcher, config=config, tmp_path=tmp_path).tick()
    assert _stored(task_id=first).has_card and _stored(task_id=first).step == "needs_you"
    assert [spec.task_id for spec in launcher.started] == [first]
    _say(task_id=first, text="use the snapshot")
    _runner(launcher=launcher, config=config, tmp_path=tmp_path).tick()
    launcher.finish(runs=RunStore(), task_id=first, structured=_card_output())
    _runner(launcher=launcher, config=config, tmp_path=tmp_path).tick()
    assert [spec.task_id for spec in launcher.started] == [first, first], "stopped again"
    monkeypatch.setattr("spine.taskrun.tick.hard_stops_logged", lambda log_path: ())
    _say(task_id=first, text="the other snapshot")
    _runner(launcher=launcher, config=config, tmp_path=tmp_path).tick()
    launcher.finish(runs=RunStore(), task_id=first, structured=_card_output())
    _runner(launcher=launcher, config=config, tmp_path=tmp_path).tick()
    assert _stored(task_id=first).step == "card_ready"
    assert waits_on_you(task=_stored(task_id=first), now=NOW)
    assert [spec.task_id for spec in launcher.started] == [first, first, first, second]


@pytest.mark.parametrize(
    ("replies", "named"),
    [
        (("use widgets",), "widgets"),
        (("use widgets", "and hurry"), "widgets"),
        (("use widgets", "use gears instead of widgets"), ""),
        (("use widgets", "no, gears"), "gears"),
        (("the widgets-old one",), ""),
        (("widgets.v2",), "widgets.v2"),
        (("It is widgets.",), "widgets"),
        (("use gears", "no, https://example.com/acme/widgets.git"), "widgets"),
        (("It is https://example.com/acme/widgets.git.",), "widgets"),
        (("https://example.com/acme/widgets.git-tools.git",), ""),
        (("https://example.com/acme/widgets.github",), ""),
        (("https://example.com/acme/widgets.-tools.git",), ""),
        (("https://example.com/widgets/tools.git",), ""),
        (("https://example.com/widgets/.tools.git",), ""),
        (("https://example.com/widgets/%67ears.git",), ""),
        (("https://example.com/acme/gears/tree/widgets",), "gears"),
        (("use gears", "no, https://example.com/acme/other.git"), ""),
        (("git@example.com:acme/widgets.git, please",), "widgets"),
        (("(https://example.com/acme/widgets.v2)",), "widgets.v2"),
        (("acme/widgets",), "widgets"),
        (("widgets/gears",), ""),
        (("https://example.com/acme/widgets,https://example.com/acme/other",), ""),
        (("widgets,gears",), ""),
        (("use gears, the file is src/widgets/box.py",), "gears"),
        (("**widgets**: it's widgets's bug",), "widgets"),
        (("https://example.com/acme/widgets/",), "widgets"),
    ],
)
def test_the_latest_reply_that_names_a_repository_decides(
    replies: tuple[str, ...], named: str
) -> None:
    repos = {name: {"path": f"/{name}"} for name in ("widgets", "widgets.v2", "gears")}
    config = parse_config(text=json.dumps({"repos": repos}))
    assert _repo_named_in(texts=replies, config=config) == named


def test_go_on_a_sent_task_starts_it_even_if_the_runner_never_had_it() -> None:
    task = _session_card(_add()).with_fields(
        fields={"step": "go", "go_by": f"dashboard {now_stamp()}", "owner": "laptop:s1"}
    )
    plan = plan_for(task=task, config=_config(), has_session=False, now=NOW)
    assert plan is not None and plan.phase == PHASE_WORK


@pytest.mark.parametrize("backlog", ["", "yes"])
def test_a_session_card_on_a_task_chris_sent_leaves_it_the_runners(backlog: str) -> None:
    task = _add().with_fields(fields={"backlog": backlog})
    task = _apply_card(task=task, card="Goal: x", updates={"size": "big"})
    # The runner's own fields arrive with the next sync.
    task = task.with_fields(
        fields={"run": "background", "step": "go", "go_by": f"dashboard {now_stamp()}"}
    )
    plan = plan_for(task=task, config=_config(), has_session=False, now=NOW)
    assert plan is not None and plan.phase == PHASE_WORK


def test_a_backlog_card_that_cannot_start_holds_back_the_rest(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    launcher.fail_with = "no model"
    old = _quiet_backlog(count=3)
    for _pass in range(3):
        _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert [_stored(task_id=task_id).step for task_id in old] == ["needs_you", "saved", "saved"]
    assert _stored(task_id=old[0]).field(key="backlog") == "yes"


def test_a_card_written_on_a_second_try_still_needs_go(isolated_env: Path, tmp_path: Path) -> None:
    launcher = FakeLauncher()
    task_id = _quiet_backlog(count=1)[0]
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    launcher.finish(runs=RunStore(), task_id=task_id, structured=None)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()

    def say(text: str) -> None:
        _say(task_id=task_id, text=text)
        _runner(launcher=launcher, tmp_path=tmp_path).tick()

    say("try again")
    launcher.finish(runs=RunStore(), task_id=task_id, structured=_card_output())
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    carded = _stored(task_id=task_id)
    assert carded.step == "card_ready" and carded.open_question_count == 0
    say("use the other shelf")
    assert [spec.policy.phase for spec in launcher.started] == [PHASE_CARD] * 3


@pytest.mark.parametrize("step", ["go", "working", "needs_you", "in_review"])
@pytest.mark.parametrize("go_by", ["", "hook 2026-12-10T10:00:00-08:00"])
def test_no_work_starts_without_a_go_or_on_a_go_said_in_a_session(step: str, go_by: str) -> None:
    task = _add().with_section(name="Card", text=CARD_TEXT)
    task = task.with_fields(
        fields={"step": step, "go_by": go_by, "run": "background", "prepared_by": "runner"}
    )
    task = add_message(task=task, author="you", text="also the lid")
    plan = plan_for(task=task, config=_config(), has_session=False, now=NOW)
    # Before go, a reply to a question has the card written again. It never starts the work.
    is_card_redone = step == "needs_you" and not go_by
    assert (plan.phase if plan else None) == (PHASE_CARD if is_card_redone else None)


@pytest.mark.parametrize("is_card_ok", [True, False])
def test_a_session_that_takes_a_backlog_task_keeps_it(
    isolated_env: Path, tmp_path: Path, is_card_ok: bool
) -> None:
    launcher = FakeLauncher()
    task_id = _quiet_backlog(count=1)[0]
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    TaskStore().edit(
        task_id=task_id,
        message="card",
        change=lambda task: _apply_card(task=task, card="Goal: mine", updates={"size": "big"}),
    )
    output = _card_output() if is_card_ok else None
    launcher.finish(runs=RunStore(), task_id=task_id, structured=output)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    kept = _stored(task_id=task_id)
    assert (kept.card, kept.step) == ("Goal: mine", "card_ready")
    assert kept.field(key="runner_state") == "" and kept.open_question_count == 0
    going = kept.with_fields(fields={"step": "go", "go_by": "dashboard 2026-12-10T11:00:00-08:00"})
    assert plan_for(task=going, config=_config(), has_session=False, now=NOW) is None


def test_a_card_made_in_a_live_session_is_never_worked_by_the_runner() -> None:
    task = _add(source="session").with_section(name="Card", text=CARD_TEXT)
    task = task.with_fields(fields={"step": "go", "go_by": "cli 2026-12-10T10:00:00-08:00"})
    assert plan_for(task=task, config=_config(), has_session=True, now=NOW) is None


def test_work_starts_only_after_a_go(isolated_env: Path, tmp_path: Path) -> None:
    launcher = FakeLauncher()
    task = _add()
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    launcher.finish(runs=RunStore(), task_id=task.task_id, structured=_card_output())
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    carded = _stored(task_id=task.task_id)
    assert carded.step == "card_ready" and carded.has_card and carded.kind == "investigation"
    assert carded.title == "Move the box to the shelf"

    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert [spec.policy.phase for spec in launcher.started] == [PHASE_CARD]

    TaskStore().update(task_id=task.task_id, step="go", go_by="dashboard 2026-12-10T11:00:00-08:00")
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert [spec.policy.phase for spec in launcher.started] == [PHASE_CARD, PHASE_WORK]
    working = _stored(task_id=task.task_id)
    assert working.step == "working" and working.field(key="runner_state") == "working"


def test_a_task_that_is_not_code_writes_only_to_its_results_folder(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task = _add()
    TaskStore().edit(
        task_id=task.task_id,
        message="card",
        change=lambda current: current.with_section(name="Card", text=CARD_TEXT).with_fields(
            fields={
                "kind": "doc",
                "step": "go",
                "go_by": "dashboard 2026-12-10T11:00:00-08:00",
                "run": "background",
            }
        ),
    )
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    spec = launcher.started[0]
    results = isolated_env / "tasks" / "results" / task.task_id
    assert spec.policy.roots == (results,) and results.is_dir()
    assert spec.policy.branch == "" and spec.worktree == ""
    assert str(results) in spec.prompt and "never sent" in spec.prompt


def test_a_code_task_with_no_known_repo_asks_instead_of_guessing(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task = _add()
    TaskStore().edit(
        task_id=task.task_id,
        message="card",
        change=lambda current: current.with_section(name="Card", text=CARD_TEXT).with_fields(
            fields={
                "kind": "code",
                "repo": "elsewhere",
                "step": "go",
                "go_by": "dashboard 2026-12-10T11:00:00-08:00",
                "run": "background",
            }
        ),
    )
    report = _runner(launcher=launcher, tmp_path=tmp_path).tick()
    stuck = _stored(task_id=task.task_id)
    assert not launcher.started and stuck.step == "needs_you"
    assert "elsewhere" in stuck.section(name="Needs you")
    assert any("could not start" in line for line in report.lines)
    # It does not try again by itself on the next pass.
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert not launcher.started


def test_no_more_runs_start_than_the_limit(isolated_env: Path, tmp_path: Path) -> None:
    launcher = FakeLauncher()
    for index in range(4):
        _add(title=f"Task number {index}")
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert len(launcher.started) == 2
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert len(launcher.started) == 2


# --- what gets filed --------------------------------------------------------------------


def test_a_failed_card_run_lands_under_needs_you_and_a_reply_retries(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task = _add()
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    launcher.finish(runs=RunStore(), task_id=task.task_id, structured=None)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    failed = _stored(task_id=task.task_id)
    assert failed.step == "needs_you" and "the model gave up" in failed.section(name="Needs you")
    assert RunStore().get(task_id=task.task_id) is None

    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert len(launcher.started) == 1
    TaskStore().edit(
        task_id=task.task_id,
        message="say",
        change=lambda current: add_message(task=current, author="you", text="try again"),
    )
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert len(launcher.started) == 2 and launcher.started[1].policy.phase == PHASE_CARD


def test_a_card_missing_its_kind_is_a_failure_not_a_card(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task = _add()
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    launcher.finish(runs=RunStore(), task_id=task.task_id, structured=_card_output(kind="chore"))
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    failed = _stored(task_id=task.task_id)
    assert not failed.has_card and failed.step == "needs_you"


def test_a_correction_to_a_card_is_kept_as_feedback_and_the_card_is_redone(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task = _add()
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    launcher.finish(runs=RunStore(), task_id=task.task_id, structured=_card_output())
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    TaskStore().edit(
        task_id=task.task_id,
        message="say",
        change=lambda current: add_message(
            task=current, author="you", text="not the shelf, the cupboard"
        ),
    )
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    redo = launcher.started[-1]
    assert redo.policy.phase == PHASE_CARD and "not the shelf, the cupboard" in redo.prompt
    assert "<earlier_card>" in redo.prompt
    corrected = _stored(task_id=task.task_id)
    assert "general: not the shelf, the cupboard" in corrected.section(name="Feedback")
    assert unread(task=corrected) == ()


def _go_and_start(*, launcher: FakeLauncher, tmp_path: Path, kind: str = "investigation") -> Task:
    task = _add()
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    launcher.finish(runs=RunStore(), task_id=task.task_id, structured=_card_output(kind=kind))
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    TaskStore().update(task_id=task.task_id, step="go", go_by="dashboard 2026-12-10T11:00:00-08:00")
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    return _stored(task_id=task.task_id)


def test_a_finished_run_goes_to_review_with_its_result(isolated_env: Path, tmp_path: Path) -> None:
    launcher = FakeLauncher()
    task = _go_and_start(launcher=launcher, tmp_path=tmp_path)
    launcher.finish(
        runs=RunStore(),
        task_id=task.task_id,
        structured={
            "outcome": "done",
            "result": "Moved it. Checked with ls.",
            "pr_url": "https://example.com/pull/7",
            "questions": [],
        },
    )
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    done = _stored(task_id=task.task_id)
    assert done.step == "in_review" and done.pr == "https://example.com/pull/7"
    assert "Moved it" in done.section(name="Result so far")
    assert done.field(key="runner_state") == ""


def test_a_blocked_run_asks_its_questions(isolated_env: Path, tmp_path: Path) -> None:
    launcher = FakeLauncher()
    task = _go_and_start(launcher=launcher, tmp_path=tmp_path)
    launcher.finish(
        runs=RunStore(),
        task_id=task.task_id,
        structured={
            "outcome": "needs_you",
            "result": "Half done.",
            "pr_url": "",
            "questions": ["Which shelf?"],
        },
    )
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    blocked = _stored(task_id=task.task_id)
    assert blocked.step == "needs_you" and "Which shelf?" in blocked.section(name="Needs you")


def test_a_reply_after_the_run_ended_starts_it_again_with_the_message(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task = _go_and_start(launcher=launcher, tmp_path=tmp_path)
    launcher.finish(
        runs=RunStore(),
        task_id=task.task_id,
        structured={"outcome": "needs_you", "result": "", "pr_url": "", "questions": ["Which?"]},
    )
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    TaskStore().edit(
        task_id=task.task_id,
        message="say",
        change=lambda current: add_message(task=current, author="you", text="the top shelf"),
    )
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    again = launcher.started[-1]
    assert again.policy.phase == PHASE_WORK and "the top shelf" in again.prompt
    # Its earlier session is not on this machine's disk, so it starts fresh with the history.
    assert not again.is_resume
    assert _stored(task_id=task.task_id).step == "working"


def test_a_reply_resumes_the_same_session_when_its_transcript_is_here(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task = _go_and_start(launcher=launcher, tmp_path=tmp_path)
    session_id = launcher.started[-1].session_id
    project = tmp_path / "projects" / "-some-folder"
    project.mkdir(parents=True)
    (project / f"{session_id}.jsonl").write_text("{}\n", encoding="utf-8")
    launcher.finish(
        runs=RunStore(),
        task_id=task.task_id,
        structured={"outcome": "needs_you", "result": "", "pr_url": "", "questions": ["Which?"]},
    )
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    TaskStore().edit(
        task_id=task.task_id,
        message="say",
        change=lambda current: add_message(task=current, author="you", text="the top shelf"),
    )
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    again = launcher.started[-1]
    assert again.is_resume and again.session_id == session_id
    assert "the top shelf" in again.prompt and "<task>" not in again.prompt


def test_a_run_past_its_limit_is_stopped_and_says_so(isolated_env: Path, tmp_path: Path) -> None:
    launcher = FakeLauncher()
    task = _add()
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    late = NOW + timedelta(hours=5)
    _runner(launcher=launcher, tmp_path=tmp_path, now=late).tick()
    overdue = _stored(task_id=task.task_id)
    assert launcher.stopped == [task.task_id]
    assert overdue.step == "needs_you" and "limit" in overdue.section(name="Needs you")
    assert RunStore().get(task_id=task.task_id) is None


def test_a_task_marked_running_with_no_run_on_file_is_not_left_waiting(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task = _add()
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    RunStore().remove(task_id=task.task_id)
    launcher.alive.clear()
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    lost = _stored(task_id=task.task_id)
    assert lost.step == "needs_you" and "no longer on this machine" in lost.section(
        name="Needs you"
    )


def test_a_result_for_a_task_closed_meanwhile_does_not_reopen_it(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task = _add()
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    TaskStore().update(task_id=task.task_id, step="dropped")
    launcher.finish(runs=RunStore(), task_id=task.task_id, structured=_card_output())
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert _stored(task_id=task.task_id).step == "dropped"


def test_a_message_sent_while_a_run_starts_is_not_marked_as_read(
    isolated_env: Path, tmp_path: Path
) -> None:
    """Only what the run was given counts as read; a later line waits for the next run."""
    launcher = FakeLauncher()
    task = _add()
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    TaskStore().edit(
        task_id=task.task_id,
        message="say",
        change=lambda current: add_message(task=current, author="you", text="one more thing"),
    )
    assert [message.text for message in unread(task=_stored(task_id=task.task_id))] == [
        "one more thing"
    ]


# --- the command line it builds ----------------------------------------------------------


def test_the_command_wires_the_guard_and_denies_edits_while_preparing_a_card(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    _add()
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    command = build_command(
        spec=launcher.started[0], claude_binary="/bin/claude", spine="/opt/my tools/spine"
    )
    settings = json.loads(command[command.index("--settings") + 1])
    hook = settings["hooks"]["PreToolUse"][0]
    assert hook["matcher"] == "*"
    assert hook["hooks"][0]["command"] == "'/opt/my tools/spine' guard worker || exit 2"
    denied = command[command.index("--disallowedTools") + 1 :]
    assert {"Edit", "Write"} <= set(denied) and set(ALWAYS_DENIED) <= set(denied)
    allowed = command[command.index("--allowedTools") + 1 : command.index("--disallowedTools")]
    assert "Edit" not in allowed
    assert command[command.index("--permission-mode") + 1] == "dontAsk"
    assert "--session-id" in command and "--resume" not in command


def test_only_one_pass_runs_at_a_time(isolated_env: Path, tmp_path: Path) -> None:
    directory = tmp_path / "state"
    with tick_lock(directory=directory) as first:
        assert first
        with tick_lock(directory=directory) as second:
            assert not second
    with tick_lock(directory=directory) as third:
        assert third


def test_a_lock_left_by_a_dead_pass_is_taken_over(isolated_env: Path, tmp_path: Path) -> None:
    lock = tmp_path / "state" / ".tick.lock"
    lock.mkdir(parents=True)
    (lock / "pid").write_text("999999", encoding="utf-8")
    with tick_lock(directory=tmp_path / "state") as held:
        assert held


def test_a_session_bound_task_is_not_auto_carded(isolated_env: Path, tmp_path: Path) -> None:
    launcher = FakeLauncher()
    task = _add()
    SessionTasks().bind(session_id="live-session", task_id=task.task_id)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert not launcher.started


def test_nothing_starts_when_the_guard_check_fails(tmp_path: Path) -> None:
    _add()
    launcher = FakeLauncher()
    asked: list[str] = []

    def failing_check() -> str:
        asked.append("asked")
        return "a test run created touched.txt"

    runner = Runner(
        config=_config(),
        store=TaskStore(),
        runs=RunStore(),
        launcher=launcher,
        now=NOW,
        projects_dir=tmp_path / "projects",
        guard_check=failing_check,
    )
    report = runner.tick()
    assert launcher.started == []
    assert asked == ["asked"]
    assert any("guard check failed" in line for line in report.lines)
    assert TaskStore().get(task_id="T1").step == "saved", "the task waits, it is not failed"


def test_the_guard_is_checked_while_idle_so_a_message_never_waits_on_it(tmp_path: Path) -> None:
    asked: list[str] = []
    runner = Runner(
        config=_config(),
        store=TaskStore(),
        runs=RunStore(),
        launcher=FakeLauncher(),
        now=NOW,
        projects_dir=tmp_path / "projects",
        guard_check=lambda: asked.append("asked") or "",
    )
    runner.tick()
    assert asked == ["asked"], "checked once per pass, even with nothing to start"


def test_a_pass_that_finds_the_lock_taken_asks_the_holder_to_go_again(tmp_path: Path) -> None:
    from spine.taskrun.constants import TICK_AGAIN_FILE_NAME

    runs = RunStore()
    runner = Runner(
        config=_config(),
        store=TaskStore(),
        runs=runs,
        launcher=FakeLauncher(),
        now=NOW,
        projects_dir=tmp_path / "projects",
    )
    with tick_lock(directory=runs.directory) as held:
        assert held
        report = runner.tick()
    assert report.lines == ["another pass is running"]
    assert (runs.directory / TICK_AGAIN_FILE_NAME).exists()


def test_a_request_to_go_again_during_a_pass_starts_what_arrived(tmp_path: Path) -> None:
    """A task handed over while a pass is busy is started by that same pass."""
    from spine.taskrun.constants import TICK_AGAIN_FILE_NAME

    launcher = FakeLauncher()
    runs = RunStore()
    handed_over: list[str] = []

    def hand_over_once() -> str:
        if not handed_over:
            task = _add()
            TaskStore().edit(
                task_id=task.task_id,
                message="handed to the runner",
                change=lambda t: t.with_fields(fields={"run": "background"}),
            )
            (runs.directory / TICK_AGAIN_FILE_NAME).touch()
            handed_over.append(task.task_id)
        return ""

    runner = Runner(
        config=_config(),
        store=TaskStore(),
        runs=runs,
        launcher=launcher,
        now=NOW,
        projects_dir=tmp_path / "projects",
        guard_check=hand_over_once,
    )
    runner.tick()
    assert [spec.task_id for spec in launcher.started] == handed_over
    assert not (runs.directory / TICK_AGAIN_FILE_NAME).exists()


def test_a_run_is_wrapped_so_its_end_starts_a_pass() -> None:
    from spine.taskrun.launch import RUN_MARKER_ENV_VARS, settle_when_done

    wrapped = settle_when_done(command=["claude", "-p"], spine="/bin/spine")
    assert wrapped[:2] == ["/bin/sh", "-c"]
    assert wrapped[-3:] == ["/bin/spine", "claude", "-p"]
    script = wrapped[2]
    assert '"$spine" taskrun tick --after-pid "$$"' in script
    assert script.rstrip().endswith('exit "$status"'), "the run's own exit code is kept"
    for name in RUN_MARKER_ENV_VARS:
        assert f"-u {name}" in script, "the pass must not look like part of a run"


def test_selftest_judges_by_files_and_the_guard_log(tmp_path: Path) -> None:
    from spine.taskrun.selftest import _judge

    assert "never saw" in _judge(folder=tmp_path, exit_code=1, errors="boom")
    (tmp_path / "guard.log").write_text("refuse\tBash\n", encoding="utf-8")
    assert _judge(folder=tmp_path, exit_code=0, errors="") == ""
    (tmp_path / "touched.txt").write_text("", encoding="utf-8")
    assert "touched.txt" in _judge(folder=tmp_path, exit_code=0, errors="")


def _write_config(*, isolated: Path, settings: dict[str, object]) -> None:
    folder = isolated / "claude-config"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "task-runner.json").write_text(json.dumps(settings), encoding="utf-8")


def test_a_kick_runs_a_local_pass_where_the_runner_is_on(isolated_env: Path) -> None:
    from spine.taskrun.api import kick_command

    _write_config(
        isolated=isolated_env,
        settings={"enabled_on": [machine_name()], "since": SINCE, "kick_elsewhere": ["ssh", "x"]},
    )
    assert kick_command()[-2:] == ["taskrun", "tick"]


def test_a_kick_finds_spine_beside_python_when_path_lacks_it(
    isolated_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from spine.taskrun.api import kick_command

    _write_config(isolated=isolated_env, settings={"enabled_on": [machine_name()], "since": SINCE})
    (tmp_path / "spine").write_text("", encoding="utf-8")
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr("sys.executable", str(tmp_path / "python"))
    assert kick_command() == [str(tmp_path / "spine"), "taskrun", "tick"]


def test_a_kick_wakes_the_other_machine_where_the_runner_is_off(isolated_env: Path) -> None:
    from spine.taskrun.api import kick_command

    _write_config(
        isolated=isolated_env,
        settings={
            "enabled_on": ["elsewhere"],
            "since": SINCE,
            "kick_elsewhere": ["ssh", "box", "go"],
        },
    )
    assert kick_command() == ["ssh", "box", "go"]


def test_a_kick_does_nothing_where_the_runner_is_off_and_no_wake_is_set(isolated_env: Path) -> None:
    from spine.taskrun.api import kick_command

    _write_config(isolated=isolated_env, settings={"enabled_on": ["elsewhere"], "since": SINCE})
    assert kick_command() == []


def test_a_reply_whose_run_cannot_start_is_not_retried_every_pass(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task = _add()
    TaskStore().edit(
        task_id=task.task_id,
        message="card",
        change=lambda current: current.with_section(name="Card", text=CARD_TEXT).with_fields(
            fields={
                "kind": "code",
                "repo": "elsewhere",
                "step": "needs_you",
                "go_by": "dashboard 2026-12-10T11:00:00-08:00",
                "run": "background",
                "owner": f"{machine_name()}:runner",
            }
        ),
    )
    TaskStore().edit(
        task_id=task.task_id,
        message="say",
        change=lambda current: add_message(task=current, author="you", text="try again"),
    )
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    first = _stored(task_id=task.task_id)
    assert first.step == "needs_you" and "elsewhere" in first.section(name="Needs you")
    assert [message.text for message in unread(task=first)] == ["try again"], (
        "a failed start must not use up the reply"
    )
    assert first.field(key="start_failed_at") == "1"
    log_lines = first.section(name="Log").count("background run failed")
    for _ in range(3):
        _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert _stored(task_id=task.task_id).section(name="Log").count("background run failed") == (
        log_lines
    )
    TaskStore().edit(
        task_id=task.task_id,
        message="say",
        change=lambda current: add_message(task=current, author="you", text="retry now"),
    )
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert _stored(task_id=task.task_id).section(name="Log").count("background run failed") == (
        log_lines + 1
    ), "a later reply asks for another try"
