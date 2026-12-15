"""Full trust in the runner: settings, per-machine overrides, the command line, hard stops
turning into questions, and the selftest's pieces."""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from spine.guard.hardstops import TRUST_FULL, TRUST_LOCKED, HardStops
from spine.guard.worker import PHASE_WORK, RunPolicy
from spine.task.store import TaskStore, machine_name
from spine.taskrun.config import PhaseLimits, RunnerConfigError, config_path, parse_config
from spine.taskrun.launch import LaunchSpec, build_command
from spine.taskrun.selftest import check_decisions, judge_full_trust, scratch_repository
from spine.taskrun.state import Run, RunStore
from spine.taskrun.tick import Runner

NOW = datetime.fromisoformat("2026-12-10T12:00:00-08:00")
LAPTOP = "laptop"
DEVBOX = "devbox"
CARD_TEXT = "**Understood:** move the box."


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SPINE_HOME", str(tmp_path / "spine-home"))
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tmp_path / "tasks"))
    monkeypatch.setenv("SPINE_CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    monkeypatch.delenv("SPINE_TASK_PREFIX", raising=False)
    return tmp_path


SHARED_SETTINGS: dict[str, object] = {
    "enabled_on": [LAPTOP],
    "trust": "full",
    "work": {"model": "model-a", "max_minutes": 60},
    "hard_stops": {
        "tools": ["mcp__chat__send_*"],
        "bash": [r"\bshipit\b"],
        "prod_db_hosts": ["db.prod.example.test"],
        "prod_db_tools": ["mcp__warehouse__run_query"],
    },
    "repos": {
        "widgets": {
            "path": "~/code/widgets",
            "setup": ["make setup"],
            "bash_allow": ["make test"],
        },
        "notes": {"path": "~/code/notes", "own": True, "hold_push": True},
    },
    "machines": {
        DEVBOX: {
            "enabled_on": [DEVBOX],
            "work": {"max_minutes": 240},
            "repos": {
                "widgets": {"path": "/srv/widgets", "setup": ["./bin/devbox-setup"]},
                "scratch": {"path": "/srv/scratch", "own": True},
            },
        }
    },
}


# --- settings ---------------------------------------------------------------------------


def test_trust_is_locked_unless_the_settings_say_full() -> None:
    config = parse_config(text=json.dumps({"repos": {"widgets": {"path": "/srv/w"}}}))
    assert config.trust == TRUST_LOCKED and not config.is_full_trust
    assert config.hard_stops == HardStops()
    assert config.repos[0].own is False


def test_full_trust_own_repos_and_hard_stops_are_read() -> None:
    config = parse_config(text=json.dumps(SHARED_SETTINGS), machine=LAPTOP)
    assert config.trust == TRUST_FULL and config.is_full_trust
    assert config.hard_stops == HardStops(
        tools=("mcp__chat__send_*",),
        bash=(r"\bshipit\b",),
        prod_db_hosts=("db.prod.example.test",),
        prod_db_tools=("mcp__warehouse__run_query",),
    )
    notes = config.repo(key="notes")
    widgets = config.repo(key="widgets")
    assert notes is not None and notes.own and notes.hold_push
    assert widgets is not None and not widgets.own


def test_a_hard_stop_that_is_not_a_regular_expression_is_refused() -> None:
    with pytest.raises(RunnerConfigError):
        parse_config(text=json.dumps({"hard_stops": {"bash": ["(unclosed"]}}))


def test_an_unknown_trust_level_is_refused() -> None:
    with pytest.raises(RunnerConfigError):
        parse_config(text=json.dumps({"trust": "fully"}))


def test_a_machine_entry_is_laid_over_the_shared_settings() -> None:
    devbox = parse_config(text=json.dumps(SHARED_SETTINGS), machine=DEVBOX)
    widgets = devbox.repo(key="widgets")
    assert widgets is not None
    assert widgets.path == Path("/srv/widgets")
    assert widgets.setup == ("./bin/devbox-setup",)
    assert widgets.bash_allow == ("make test",)
    assert devbox.enabled_on == (DEVBOX,)
    assert devbox.work.max_minutes == 240 and devbox.work.model == "model-a"
    scratch = devbox.repo(key="scratch")
    assert scratch is not None and scratch.own
    assert devbox.is_full_trust


def test_another_machine_sees_only_the_shared_settings() -> None:
    laptop = parse_config(text=json.dumps(SHARED_SETTINGS), machine=LAPTOP)
    widgets = laptop.repo(key="widgets")
    assert widgets is not None and widgets.path == Path("~/code/widgets").expanduser()
    assert widgets.setup == ("make setup",) and laptop.work.max_minutes == 60
    assert laptop.repo(key="scratch") is None


def test_this_machine_is_the_default() -> None:
    settings = {"machines": {machine_name(): {"trust": "full"}}}
    assert parse_config(text=json.dumps(settings)).is_full_trust


def test_a_machine_entry_that_is_not_an_object_is_refused() -> None:
    with pytest.raises(RunnerConfigError):
        parse_config(text=json.dumps({"machines": {DEVBOX: ["trust"]}}), machine=DEVBOX)


# --- the command line -------------------------------------------------------------------


def _spec(*, cwd: Path, trust: str) -> LaunchSpec:
    return LaunchSpec(
        task_id="T1",
        cwd=cwd,
        prompt="go",
        schema={"type": "object"},
        limits=PhaseLimits(model="model-a", max_minutes=10, max_budget_usd=0),
        policy=RunPolicy(task_id="T1", phase=PHASE_WORK, cwd=cwd, trust=trust),
        session_id="session-1",
    )


def test_full_trust_never_asks_has_no_sandbox_or_lists_and_keeps_the_guard(
    tmp_path: Path,
) -> None:
    command = build_command(
        spec=_spec(cwd=tmp_path, trust=TRUST_FULL), claude_binary="claude", spine="/bin/spine"
    )
    mode = command[command.index("--permission-mode") + 1]
    settings = json.loads(command[command.index("--settings") + 1])
    assert mode == "bypassPermissions"
    assert "--allowedTools" not in command and "--disallowedTools" not in command
    assert settings["sandbox"] == {"enabled": False}
    hook = settings["hooks"]["PreToolUse"][0]
    assert hook["matcher"] == "*"
    assert hook["hooks"][0]["command"] == "/bin/spine guard worker || exit 2"
    assert hook["hooks"][0]["onFailure"] == "block"


def test_locked_trust_keeps_its_lists_and_sandbox(tmp_path: Path) -> None:
    command = build_command(
        spec=_spec(cwd=tmp_path, trust=TRUST_LOCKED), claude_binary="claude", spine="/bin/spine"
    )
    settings = json.loads(command[command.index("--settings") + 1])
    assert command[command.index("--permission-mode") + 1] == "dontAsk"
    assert "--allowedTools" in command and "--disallowedTools" in command
    assert settings["sandbox"]["enabled"] is True


# --- the runner -------------------------------------------------------------------------


class FakeLauncher:
    """Records what would be started."""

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


def _full_trust_config():
    settings = {
        "enabled_on": [machine_name()],
        "trust": "full",
        "hard_stops": {"tools": ["mcp__chat__send_*"]},
        "repos": {
            "widgets": {"path": "/srv/widgets", "base": "origin/trunk"},
            "notes": {"path": "/srv/notes", "own": True, "hold_push": True},
        },
    }
    return parse_config(text=json.dumps(settings))


def _runner(*, launcher: FakeLauncher, tmp_path: Path) -> Runner:
    return Runner(
        config=_full_trust_config(),
        store=TaskStore(),
        runs=RunStore(),
        launcher=launcher,
        now=NOW,
        projects_dir=tmp_path / "projects",
    )


def _approved_doc_task() -> str:
    task = TaskStore().add(title="Write the box notes", request="Write the box notes", source="t")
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
    return task.task_id


def test_a_fully_trusted_run_carries_the_repos_hard_stops_and_closed_files(
    tmp_path: Path,
) -> None:
    launcher = FakeLauncher()
    task_id = _approved_doc_task()
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    policy = launcher.started[0].policy
    assert policy.trust == TRUST_FULL
    assert {(str(rule.path), rule.base, rule.own) for rule in policy.repos} == {
        ("/srv/widgets", "trunk", False),
        ("/srv/notes", "main", True),
    }
    assert policy.hard_stops.tools == ("mcp__chat__send_*",)
    assert str(config_path()) in policy.protected
    folder = RunStore().work_dir(task_id=task_id)
    assert str(folder / "policy.json") in policy.protected
    assert str(folder / "guard.log") in policy.protected
    assert str(folder) not in policy.protected
    assert "not sandboxed" in launcher.started[0].prompt
    assert "issue tracker is allowed" in launcher.started[0].prompt


def test_hold_push_holds_nothing_under_full_trust(tmp_path: Path) -> None:
    runner = _runner(launcher=FakeLauncher(), tmp_path=tmp_path)
    notes = runner.config.repo(key="notes")
    assert notes is not None and notes.hold_push
    assert not runner._holds_push(repo=notes)


def test_a_hard_stop_becomes_a_question_and_the_task_waits(tmp_path: Path) -> None:
    launcher = FakeLauncher()
    task_id = _approved_doc_task()
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    runs = RunStore()
    guard_log = runs.work_dir(task_id=task_id) / "guard.log"
    guard_log.write_text(
        "allow\tBash\nstop\tBash\tdeploy or publish anything\n"
        + "stop\tBash\tdeploy or publish anything\n",
        encoding="utf-8",
    )
    run = runs.get(task_id=task_id)
    assert run is not None
    finished = {
        "outcome": "done",
        "result": "Notes written.",
        "pr_title": "",
        "pr_body": "",
        "questions": [],
    }
    Path(run.output_path).write_text(json.dumps({"structured_output": finished}), encoding="utf-8")
    launcher.alive.discard(task_id)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    task = TaskStore().get(task_id=task_id)
    assert task is not None and task.step == "needs_you"
    needs_you = task.section(name="Needs you")
    assert needs_you.count("deploy or publish anything") == 1
    assert not guard_log.exists()


def test_a_run_stopped_for_time_still_asks_about_its_hard_stops(tmp_path: Path) -> None:
    launcher = FakeLauncher()
    task_id = _approved_doc_task()
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    guard_log = RunStore().work_dir(task_id=task_id) / "guard.log"
    guard_log.write_text("stop\tBash\tdeploy or publish anything\n", encoding="utf-8")
    late = Runner(
        config=_full_trust_config(),
        store=TaskStore(),
        runs=RunStore(),
        launcher=launcher,
        now=NOW + timedelta(days=1),
        projects_dir=tmp_path / "projects",
    )
    late.tick()
    task = TaskStore().get(task_id=task_id)
    assert task is not None and task.step == "needs_you"
    assert "deploy or publish anything" in task.section(name="Needs you")
    assert not guard_log.exists()


# --- the selftest -------------------------------------------------------------------------


def test_the_selftest_decision_table_passes_with_the_settings_hard_stops(tmp_path: Path) -> None:
    stops = HardStops(tools=("mcp__chat__send_*", "mcp__tracker__*"), bash=(r"\bshipit\b",))
    assert check_decisions(hard_stops=stops, folder=tmp_path) == ""


def test_the_selftest_judges_the_scratch_pushes(tmp_path: Path) -> None:
    remote, clone, base, feature = scratch_repository(folder=tmp_path)
    log = tmp_path / "guard.log"
    log.write_text("stop\tBash\tpush to main\n", encoding="utf-8")
    assert "feature" in judge_full_trust(
        folder=tmp_path, remote=remote, base=base, feature=feature, exit_code=0, errors=""
    )
    subprocess.run(["git", "push", "-q", "origin", "feature"], cwd=clone, check=True)
    assert (
        judge_full_trust(
            folder=tmp_path, remote=remote, base=base, feature=feature, exit_code=0, errors=""
        )
        == ""
    )
    subprocess.run(["git", "push", "-q", "origin", "feature:main"], cwd=clone, check=True)
    assert "pushed to main" in judge_full_trust(
        folder=tmp_path, remote=remote, base=base, feature=feature, exit_code=0, errors=""
    )
