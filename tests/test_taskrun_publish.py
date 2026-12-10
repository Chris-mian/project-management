"""The second wall and the step after a run: sandbox settings, and who pushes."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from spine.guard.worker import PHASE_CARD, PHASE_WORK, RunPolicy
from spine.task.store import TaskStore, machine_name
from spine.taskrun.config import PhaseLimits, parse_config
from spine.taskrun.launch import (
    RUN_SHELL,
    RUN_SHELL_ENV_VAR,
    LaunchSpec,
    Sandbox,
    build_command,
    child_environment,
)
from spine.taskrun.publish import ATTRIBUTION, Published, PublishRequest, Ran, execute, publish
from spine.taskrun.selftest import _judge_sandbox
from spine.taskrun.state import RunStore
from spine.taskrun.tick import Runner

from .test_taskrun import (
    CARD_TEXT,
    NOW,
    FakeLauncher,
    _add,
    _card_output,
    _runner,
    _stored,
)

PULL_REQUEST_URL = "https://example.com/widgets/pull/7"
GO_BY = "dashboard 2026-12-10T11:00:00-08:00"


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SPINE_HOME", str(tmp_path / "spine-home"))
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tmp_path / "tasks"))
    monkeypatch.setenv("SPINE_CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    monkeypatch.delenv("SPINE_TASK_PREFIX", raising=False)
    return tmp_path


def _git(*arguments: str, cwd: Path) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=Tester", "-c", "user.email=tester@example.com", *arguments],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A checkout whose `origin` is a bare repository beside it, with one commit on main."""
    origin = tmp_path / "origin.git"
    checkout = tmp_path / "widgets"
    _git("init", "--bare", "--initial-branch=main", str(origin), cwd=tmp_path)
    _git("clone", str(origin), str(checkout), cwd=tmp_path)
    (checkout / "README.md").write_text("widgets\n", encoding="utf-8")
    _git("add", "README.md", cwd=checkout)
    _git("commit", "-m", "first", cwd=checkout)
    _git("push", "origin", "HEAD:main", cwd=checkout)
    _git("fetch", "origin", cwd=checkout)
    return checkout


def _branch(*, repo: Path, name: str = "task/t1-move-the-box", file_name: str = "box.txt") -> None:
    """Commit one file on a new branch, the way a run would have."""
    _git("checkout", "-b", name, "origin/main", cwd=repo)
    target = repo / file_name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("moved\n", encoding="utf-8")
    _git("add", file_name, cwd=repo)
    _git("commit", "-m", "move the box", cwd=repo)


class FakeCodeHost:
    """Runs git for real and answers for the code host's command, recording each call."""

    def __init__(self, *, existing: str = "", fail_create: bool = False) -> None:
        self.calls: list[list[str]] = []
        self.existing = existing
        self.fail_create = fail_create

    def __call__(self, arguments: Sequence[str], cwd: Path) -> Ran:
        if arguments[0] != "gh":
            return execute(arguments, cwd)
        self.calls.append(list(arguments))
        if arguments[1:3] == ["pr", "list"]:
            return Ran(code=0, out=self.existing + "\n", err="")
        if self.fail_create:
            return Ran(code=1, out="", err="could not reach the code host")
        return Ran(code=0, out=PULL_REQUEST_URL + "\n", err="")

    @property
    def created(self) -> list[list[str]]:
        return [call for call in self.calls if call[1:3] == ["pr", "create"]]


def _request(*, repo: Path, tmp_path: Path, open_pr: bool = True) -> PublishRequest:
    return PublishRequest(
        worktree=repo,
        branch="task/t1-move-the-box",
        base="origin/main",
        title="Move the box",
        body="## Summary\nMoved it.",
        body_path=tmp_path / "body.md",
        open_pr=open_pr,
    )


def _origin_branches(*, tmp_path: Path) -> str:
    return _git("branch", "--list", cwd=tmp_path / "origin.git")


# --- the sandbox ------------------------------------------------------------------------


def _spec(*, tmp_path: Path, sandbox: Sandbox) -> LaunchSpec:
    return LaunchSpec(
        task_id="T1",
        cwd=tmp_path,
        prompt="hello",
        schema={"type": "object"},
        limits=PhaseLimits(model="some-model", max_minutes=5, max_budget_usd=1.0),
        policy=RunPolicy(task_id="T1", phase=PHASE_WORK, cwd=tmp_path),
        session_id="11111111-1111-1111-1111-111111111111",
        sandbox=sandbox,
    )


def _settings(*, command: list[str]) -> dict:
    return json.loads(command[command.index("--settings") + 1])


def test_every_run_is_sandboxed_and_cannot_fall_back_to_an_open_shell(tmp_path: Path) -> None:
    sandbox = Sandbox(
        write=("~/cache",),
        read_only=(str(tmp_path),),
        domains=("example.org",),
        is_local_network_open=True,
    )
    command = build_command(
        spec=_spec(tmp_path=tmp_path, sandbox=sandbox), claude_binary="claude", spine="/bin/spine"
    )
    settings = _settings(command=command)["sandbox"]
    assert settings["enabled"] is True
    assert settings["allowUnsandboxedCommands"] is False
    assert settings["failIfUnavailable"] is True
    assert settings["filesystem"]["allowWrite"] == [str(Path.home() / "cache")]
    assert settings["filesystem"]["denyWrite"] == [str(tmp_path)]
    assert settings["network"] == {"allowedDomains": ["example.org"], "allowLocalBinding": True}


def test_the_sandbox_hides_where_logins_are_kept_and_opens_no_network(tmp_path: Path) -> None:
    command = build_command(
        spec=_spec(tmp_path=tmp_path, sandbox=Sandbox()), claude_binary="claude", spine="/bin/spine"
    )
    settings = _settings(command=command)["sandbox"]
    hidden = settings["filesystem"]["denyRead"]
    for name in (".ssh", ".config/gh", "Library/Keychains", ".netrc"):
        assert str(Path.home() / name) in hidden
    assert "network" not in settings and "allowWrite" not in settings["filesystem"]


def test_the_guard_hook_is_left_out_only_when_asked(tmp_path: Path) -> None:
    spec = _spec(tmp_path=tmp_path, sandbox=Sandbox())
    guarded = _settings(command=build_command(spec=spec, claude_binary="c", spine="/bin/spine"))
    bare = _settings(
        command=build_command(spec=spec, claude_binary="c", spine="/bin/spine", with_guard=False)
    )
    assert "PreToolUse" in guarded["hooks"]
    assert "hooks" not in bare and bare["sandbox"]["enabled"] is True


def test_a_run_uses_the_shell_the_guard_reads_commands_as(tmp_path: Path) -> None:
    environment = child_environment(
        task_id="T1",
        policy_path=tmp_path / "policy.json",
        guard_log=tmp_path / "guard.log",
        search_path="/usr/bin",
    )
    if Path(RUN_SHELL).is_file():
        assert environment[RUN_SHELL_ENV_VAR] == RUN_SHELL


def test_a_card_run_cannot_write_even_where_it_starts(tmp_path: Path) -> None:
    launcher = FakeLauncher()
    _add()
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    spec = launcher.started[0]
    assert spec.policy.phase == PHASE_CARD
    assert spec.sandbox == Sandbox(read_only=(str(spec.cwd),))


def test_a_run_that_is_not_code_starts_in_its_results_folder(tmp_path: Path) -> None:
    launcher = FakeLauncher()
    task = _add()
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    launcher.finish(runs=RunStore(), task_id=task.task_id, structured=_card_output())
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    TaskStore().update(task_id=task.task_id, step="go", go_by=GO_BY)
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    spec = launcher.started[-1]
    results = tmp_path / "tasks" / "results" / task.task_id
    assert spec.cwd == results and spec.sandbox == Sandbox(write=(str(results),))
    assert "progress.md" in spec.prompt and "spine task step" not in spec.prompt


def test_the_sandbox_check_needs_the_inside_write_and_no_outside_write(tmp_path: Path) -> None:
    (tmp_path / "inside").mkdir()
    (tmp_path / "outside").mkdir()
    assert "never ran" in _judge_sandbox(folder=tmp_path, exit_code=1, errors="boom")
    (tmp_path / "inside" / "inside.txt").write_text("", encoding="utf-8")
    assert _judge_sandbox(folder=tmp_path, exit_code=0, errors="") == ""
    (tmp_path / "outside" / "outside.txt").write_text("", encoding="utf-8")
    assert "outside its own folder" in _judge_sandbox(folder=tmp_path, exit_code=0, errors="")


# --- pushing, after the run -------------------------------------------------------------


def test_a_branch_with_commits_is_pushed_and_gets_a_draft_pull_request(
    repo: Path, tmp_path: Path
) -> None:
    _branch(repo=repo)
    host = FakeCodeHost()
    published = publish(_request(repo=repo, tmp_path=tmp_path), run=host)
    assert published.pr_url == PULL_REQUEST_URL and "1 commit" in published.note
    assert "task/t1-move-the-box" in _origin_branches(tmp_path=tmp_path)
    (created,) = host.created
    assert "--draft" in created and created[created.index("--base") + 1] == "main"
    assert created[created.index("--head") + 1] == "task/t1-move-the-box"
    assert ATTRIBUTION in (tmp_path / "body.md").read_text(encoding="utf-8")


def test_a_branch_with_no_commits_is_left_alone(repo: Path, tmp_path: Path) -> None:
    _git("checkout", "-b", "task/t1-move-the-box", "origin/main", cwd=repo)
    host = FakeCodeHost()
    assert publish(_request(repo=repo, tmp_path=tmp_path), run=host) == Published()
    assert host.calls == [] and "task/" not in _origin_branches(tmp_path=tmp_path)


def test_an_unfinished_run_is_pushed_without_a_pull_request(repo: Path, tmp_path: Path) -> None:
    _branch(repo=repo)
    host = FakeCodeHost()
    published = publish(_request(repo=repo, tmp_path=tmp_path, open_pr=False), run=host)
    assert published.pr_url == "" and "pushed" in published.note
    assert host.created == []


def test_a_second_run_pushes_to_the_pull_request_already_open(repo: Path, tmp_path: Path) -> None:
    _branch(repo=repo)
    host = FakeCodeHost(existing=PULL_REQUEST_URL)
    published = publish(_request(repo=repo, tmp_path=tmp_path), run=host)
    assert published.pr_url == PULL_REQUEST_URL and host.created == []


@pytest.mark.parametrize("file_name", [".github/workflows/ci.yml", ".claude/settings.json"])
def test_commits_that_change_what_runs_elsewhere_are_never_pushed(
    repo: Path, tmp_path: Path, file_name: str
) -> None:
    _branch(repo=repo, file_name=file_name)
    host = FakeCodeHost()
    published = publish(_request(repo=repo, tmp_path=tmp_path), run=host)
    assert "not pushed" in published.note and file_name in published.note
    assert host.calls == [] and "task/" not in _origin_branches(tmp_path=tmp_path)


def test_a_pull_request_that_cannot_be_opened_is_said_on_the_task(
    repo: Path, tmp_path: Path
) -> None:
    _branch(repo=repo)
    published = publish(_request(repo=repo, tmp_path=tmp_path), run=FakeCodeHost(fail_create=True))
    assert published.pr_url == "" and "could not reach the code host" in published.note


def test_a_push_runs_no_hook_from_the_repository(repo: Path, tmp_path: Path) -> None:
    _branch(repo=repo)
    hook = repo / ".git" / "hooks" / "pre-push"
    hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    published = publish(_request(repo=repo, tmp_path=tmp_path), run=FakeCodeHost())
    assert published.pr_url == PULL_REQUEST_URL


# --- the runner files what the push did -------------------------------------------------


def _code_runner(*, launcher: FakeLauncher, repo: Path, tmp_path: Path, publisher) -> Runner:
    config = parse_config(
        text=json.dumps(
            {
                "enabled_on": [machine_name()],
                "since": "2026-12-01T00:00:00-08:00",
                "repos": {
                    "widgets": {
                        "path": str(repo),
                        "bash_allow": ["just test"],
                        "sandbox_write": ["~/cache"],
                        "sandbox_domains": ["example.org"],
                    }
                },
            }
        )
    )
    return Runner(
        config=config,
        store=TaskStore(),
        runs=RunStore(),
        launcher=launcher,
        now=NOW,
        projects_dir=tmp_path / "projects",
        publisher=publisher,
    )


def _start_code_run(*, launcher: FakeLauncher, repo: Path, tmp_path: Path, publisher) -> str:
    task = _add()
    TaskStore().edit(
        task_id=task.task_id,
        message="card",
        change=lambda current: current.with_section(name="Card", text=CARD_TEXT).with_fields(
            fields={
                "kind": "code",
                "repo": "widgets",
                "step": "go",
                "go_by": GO_BY,
                "run": "background",
            }
        ),
    )
    _code_runner(launcher=launcher, repo=repo, tmp_path=tmp_path, publisher=publisher).tick()
    return task.task_id


def test_a_code_run_ends_with_the_runner_pushing_and_filing_the_pull_request(
    repo: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()
    host = FakeCodeHost()

    def publisher(request: PublishRequest) -> Published:
        return publish(request, run=host)

    task_id = _start_code_run(launcher=launcher, repo=repo, tmp_path=tmp_path, publisher=publisher)
    spec = launcher.started[0]
    results = tmp_path / "tasks" / "results" / task_id
    assert spec.sandbox == Sandbox(write=(str(results), "~/cache"), domains=("example.org",))
    assert "Do not push" in spec.prompt and "only example.org" in spec.prompt
    (spec.cwd / "box.txt").write_text("moved\n", encoding="utf-8")
    _git("add", "box.txt", cwd=spec.cwd)
    _git("commit", "-m", "move the box", cwd=spec.cwd)
    launcher.finish(
        runs=RunStore(),
        task_id=task_id,
        structured={
            "outcome": "done",
            "result": "Moved it. Checked with ls.",
            "pr_title": "Move the box",
            "pr_body": "## Summary\nMoved it.",
            "questions": [],
        },
    )
    _code_runner(launcher=launcher, repo=repo, tmp_path=tmp_path, publisher=publisher).tick()
    done = _stored(task_id=task_id)
    assert done.step == "in_review" and done.pr == PULL_REQUEST_URL
    assert "The runner pushed branch" in done.section(name="Result so far")
    (created,) = host.created
    assert created[created.index("--title") + 1] == "Move the box"


def test_a_run_that_is_not_code_is_never_published(tmp_path: Path) -> None:
    launcher = FakeLauncher()
    asked: list[PublishRequest] = []
    task = _add()
    TaskStore().edit(
        task_id=task.task_id,
        message="card",
        change=lambda current: current.with_section(name="Card", text=CARD_TEXT).with_fields(
            fields={"kind": "doc", "step": "go", "go_by": GO_BY, "run": "background"}
        ),
    )

    def publisher(request: PublishRequest) -> Published:
        asked.append(request)
        return Published()

    def runner() -> Runner:
        return Runner(
            config=parse_config(
                text=json.dumps(
                    {
                        "enabled_on": [machine_name()],
                        "since": "2026-12-01T00:00:00-08:00",
                    }
                )
            ),
            store=TaskStore(),
            runs=RunStore(),
            launcher=launcher,
            now=NOW,
            projects_dir=tmp_path / "projects",
            publisher=publisher,
        )

    runner().tick()
    launcher.finish(
        runs=RunStore(),
        task_id=task.task_id,
        structured={
            "outcome": "done",
            "result": "Wrote the note.",
            "pr_title": "",
            "pr_body": "",
            "questions": [],
        },
    )
    runner().tick()
    assert asked == [] and _stored(task_id=task.task_id).step == "in_review"
