"""The background runner: what it starts, what it files, and what it never does."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from spine.cli import main
from spine.guard.worker import PHASE_CARD, PHASE_WORK
from spine.task import _apply_ask
from spine.task.messages import add_message, unread
from spine.task.model import Task
from spine.task.store import SessionTasks, TaskStore, machine_name
from spine.taskrun.api import request_card
from spine.taskrun.config import RunnerConfigError, load_config, parse_config
from spine.taskrun.launch import ALWAYS_DENIED, LaunchError, LaunchSpec, build_command
from spine.taskrun.state import Run, RunStore
from spine.taskrun.tick import Runner, TickReport, plan_for, tick_lock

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
    plan = plan_for(task=task, config=_config(), has_session=False)
    assert plan is not None and plan.phase == PHASE_CARD


@pytest.mark.parametrize(
    ("source", "since", "has_session"),
    [
        ("import", SINCE, False),  # an imported to-do waits for the Prepare card button
        ("t", "", False),  # no switch-on time on file
        ("t", "2099-01-01T00:00:00-08:00", False),  # handed off before the switch-on
        ("t", SINCE, True),  # a live session already has it
    ],
)
def test_a_task_nobody_handed_to_the_runner_is_left_alone(
    source: str, since: str, has_session: bool
) -> None:
    task = _add(source=source)
    assert plan_for(task=task, config=_config(since=since), has_session=has_session) is None


def test_a_card_made_in_a_live_session_is_never_worked_by_the_runner() -> None:
    task = _add(source="session").with_section(name="Card", text=CARD_TEXT)
    task = task.with_fields(fields={"step": "go", "go_by": "cli 2026-12-10T10:00:00-08:00"})
    assert plan_for(task=task, config=_config(), has_session=True) is None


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


def _answer_first_question(*, task_id: str, text: str = "try it now") -> None:
    assert main(["task", "answer", "--id", task_id, "--n", "1", "--text", text]) == 0


def test_answering_a_failed_card_run_sends_it_back_for_a_card(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task = _add()
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    launcher.finish(runs=RunStore(), task_id=task.task_id, structured=None)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert _stored(task_id=task.task_id).step == "needs_you"

    _answer_first_question(task_id=task.task_id, text="Use blueberry-lab")
    assert _stored(task_id=task.task_id).step == "saved"
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert [spec.policy.phase for spec in launcher.started] == [PHASE_CARD, PHASE_CARD]
    assert "Use blueberry-lab" not in launcher.started[0].prompt
    assert "answer: Use blueberry-lab" in launcher.started[1].prompt


def test_answering_a_carded_task_with_no_go_waits_for_the_go(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task = _add()
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    launcher.finish(runs=RunStore(), task_id=task.task_id, structured=_card_output())
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    TaskStore().edit(
        task_id=task.task_id,
        message="ask",
        change=lambda current: _apply_ask(task=current, question="The re-card failed."),
    )

    _answer_first_question(task_id=task.task_id)
    answered = _stored(task_id=task.task_id)
    assert answered.step == "saved" and answered.has_card and not answered.go_by
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert [spec.policy.phase for spec in launcher.started] == [PHASE_CARD]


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


def test_answering_a_blocked_work_run_starts_the_work_again(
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
    started_before = len(launcher.started)

    _answer_first_question(task_id=task.task_id)
    assert _stored(task_id=task.task_id).step == "go"
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert len(launcher.started) == started_before + 1
    assert launcher.started[-1].policy.phase == PHASE_WORK


def _approved(*, launcher: FakeLauncher, tmp_path: Path) -> Task:
    """A task the runner carded and Chris approved, with no work run started yet."""
    task = _add()
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    launcher.finish(runs=RunStore(), task_id=task.task_id, structured=_card_output())
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    TaskStore().update(task_id=task.task_id, step="go", go_by="dashboard 2026-12-10T11:00:00-08:00")
    return _stored(task_id=task.task_id)


def test_answering_a_failed_re_card_start_prepares_the_card_again(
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
        change=lambda current: add_message(task=current, author="you", text="use the top shelf"),
    )
    launcher.fail_with = "no room"
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    failed = _stored(task_id=task.task_id)
    assert failed.step == "needs_you" and failed.open_question_count == 1
    assert failed.field(key="start_failed_at") == "1"

    launcher.fail_with = None
    _answer_first_question(task_id=task.task_id)
    answered = _stored(task_id=task.task_id)
    assert answered.step == "saved" and answered.field(key="start_failed_at") == ""
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert [spec.policy.phase for spec in launcher.started] == [PHASE_CARD, PHASE_CARD]
    assert "use the top shelf" in launcher.started[-1].prompt


def test_an_approved_task_with_an_open_question_waits_for_its_answer(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task = _approved(launcher=launcher, tmp_path=tmp_path)
    # A sync can merge a question asked on one machine with a go from another.
    TaskStore().edit(
        task_id=task.task_id,
        message="merged question",
        change=lambda current: current.with_section(name="Needs you", text="- [ ] Which shelf?"),
    )
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert [spec.policy.phase for spec in launcher.started] == [PHASE_CARD]

    _answer_first_question(task_id=task.task_id)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert [spec.policy.phase for spec in launcher.started] == [PHASE_CARD, PHASE_WORK]


def _merge_in_question(*, task_id: str, asked_at: str) -> None:
    """What a sync leaves when another machine asked a question beside the go."""
    TaskStore().edit(
        task_id=task_id,
        message="merged question",
        change=lambda current: current.with_section(
            name="Needs you", text="- [ ] Which shelf?"
        ).with_line_appended(name="Log", line=f"- {asked_at} asked"),
    )


def _say(*, task_id: str, text: str) -> None:
    TaskStore().edit(
        task_id=task_id,
        message="say",
        change=lambda current: add_message(task=current, author="you", text=text),
    )


def test_a_reply_after_the_question_starts_an_approved_task(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task = _approved(launcher=launcher, tmp_path=tmp_path)
    _merge_in_question(task_id=task.task_id, asked_at="2026-12-10T11:30:00-08:00")
    _say(task_id=task.task_id, text="the top shelf")
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert [spec.policy.phase for spec in launcher.started] == [PHASE_CARD, PHASE_WORK]
    assert "the top shelf" in launcher.started[-1].prompt


def test_a_message_older_than_the_question_does_not_start_the_work(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task = _approved(launcher=launcher, tmp_path=tmp_path)
    _say(task_id=task.task_id, text="the box is blue")
    _merge_in_question(task_id=task.task_id, asked_at="2099-01-01T00:00:00-08:00")
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert [spec.policy.phase for spec in launcher.started] == [PHASE_CARD]


def test_answering_a_task_a_live_session_took_over_leaves_it_with_that_session(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task = _go_and_start(launcher=launcher, tmp_path=tmp_path)
    launcher.finish(
        runs=RunStore(),
        task_id=task.task_id,
        structured={"outcome": "done", "result": "Moved it.", "pr_url": "", "questions": []},
    )
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    started_before = len(launcher.started)

    assert main(["task", "start", "--id", task.task_id, "--session", "live-1"]) == 0
    assert main(["task", "ask", "--id", task.task_id, "--question", "Which shelf?"]) == 0
    _answer_first_question(task_id=task.task_id, text="the top one")
    answered = _stored(task_id=task.task_id)
    assert answered.is_runner_carried and answered.go_by
    assert answered.step == "working"
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert len(launcher.started) == started_before


def test_the_runner_leaves_an_approved_task_a_live_session_took_over(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task = _approved(launcher=launcher, tmp_path=tmp_path)
    assert main(["task", "bind", "--id", task.task_id, "--session", "live-1"]) == 0
    TaskStore().edit(
        task_id=task.task_id,
        message="take over",
        change=lambda current: current.with_fields(
            fields={"step": "go", "owner": f"{machine_name()}:live-1"}
        ),
    )
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert [spec.policy.phase for spec in launcher.started] == [PHASE_CARD]


def test_an_owner_on_another_machine_holds_the_task_too(isolated_env: Path, tmp_path: Path) -> None:
    launcher = FakeLauncher()
    task = _approved(launcher=launcher, tmp_path=tmp_path)
    TaskStore().edit(
        task_id=task.task_id,
        message="take over elsewhere",
        change=lambda current: current.with_fields(fields={"owner": "another-machine:live-1"}),
    )
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert [spec.policy.phase for spec in launcher.started] == [PHASE_CARD]


def test_a_session_that_moved_to_another_task_no_longer_holds_this_one(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task = _approved(launcher=launcher, tmp_path=tmp_path)
    other = _add(source="import", title="Something else")
    TaskStore().edit(
        task_id=task.task_id,
        message="take over",
        change=lambda current: current.with_fields(fields={"owner": f"{machine_name()}:live-1"}),
    )
    assert main(["task", "bind", "--id", other.task_id, "--session", "live-1"]) == 0
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert [spec.policy.phase for spec in launcher.started] == [PHASE_CARD, PHASE_WORK]


def test_the_runner_rechecks_for_a_live_session_just_before_it_starts(
    isolated_env: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    task = _approved(launcher=launcher, tmp_path=tmp_path)
    plan = plan_for(task=task, config=_config(), has_session=False)
    assert plan is not None and plan.phase == PHASE_WORK
    assert main(["task", "start", "--id", task.task_id, "--session", "live-1"]) == 0

    report = TickReport()
    assert not _runner(launcher=launcher, tmp_path=tmp_path)._start(plan=plan, report=report)
    assert [spec.policy.phase for spec in launcher.started] == [PHASE_CARD]
    assert report.lines == [f"{task.task_id}: not started, a live session has it"]


def test_handing_a_task_to_the_runner_ends_a_live_sessions_claim(isolated_env: Path) -> None:
    task = _add(source="session")
    assert main(["task", "start", "--id", task.task_id, "--session", "live-1"]) == 0
    assert _stored(task_id=task.task_id).owner
    handed = request_card(task_id=task.task_id)
    assert handed.owner == "" and handed.is_runner_carried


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
