"""The second wall and the step after a run: what the sandbox is told, and who pushes."""

from __future__ import annotations

import dataclasses
import json
import re
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from spine.guard.worker import PHASE_CARD, PHASE_WORK, RunPolicy
from spine.task.messages import add_message, unread
from spine.task.store import TaskStore, machine_name
from spine.taskrun.api import held_commit
from spine.taskrun.config import PhaseLimits, parse_config
from spine.taskrun.launch import (
    RUN_SHELL,
    RUN_SHELL_ENV_VAR,
    LaunchSpec,
    Sandbox,
    build_command,
    child_environment,
)
from spine.taskrun.publish import (
    ATTRIBUTION,
    Published,
    PublishRequest,
    Ran,
    _listed,
    _Repository,
    execute,
    publish,
)
from spine.taskrun.selftest import _judge_sandbox
from spine.taskrun.state import RunStore
from spine.taskrun.tick import Runner
from spine.taskrun.worktree import WorktreeError, ensure_worktree, git_internals

from .test_taskrun import CARD_TEXT, NOW, FakeLauncher, _add, _card_output, _runner, _stored

PULL_REQUEST_URL = "https://github.com/acme/widgets/pull/7"
HOSTED_REMOTE = "git@github.com:acme/widgets.git"
BRANCH = "task/t1-move-the-box"
GO_BY = "dashboard 2026-12-10T11:00:00-08:00"
WORKFLOW = ".github/workflows/ci.yml"
PUSH_BY_HASH = re.compile(r"^[0-9a-f]{40}:refs/heads/")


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


def _commit(*, cwd: Path, file_name: str, message: str = "move the box") -> str:
    target = cwd / file_name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("moved\n", encoding="utf-8")
    _git("add", "--", file_name, cwd=cwd)
    _git("commit", "-m", message, cwd=cwd)
    return _git("rev-parse", "HEAD", cwd=cwd)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A checkout whose `origin` is a bare repository beside it; main has a workflow file."""
    origin = tmp_path / "origin.git"
    checkout = tmp_path / "widgets"
    _git("init", "--bare", "--initial-branch=main", str(origin), cwd=tmp_path)
    _git("clone", str(origin), str(checkout), cwd=tmp_path)
    _commit(cwd=checkout, file_name=WORKFLOW, message="first")
    _git("push", "origin", "HEAD:main", cwd=checkout)
    _git("fetch", "origin", cwd=checkout)
    return checkout


def _branch(*, repo: Path, file_name: str = "box.txt") -> str:
    """Commit one file on the task's branch, the way a run would have."""
    _git("checkout", "-b", BRANCH, "origin/main", cwd=repo)
    return _commit(cwd=repo, file_name=file_name)


class FakeCodeHost:
    """Runs git for real, with the hosted address standing for the bare repository, and
    answers for the code host's own command. Records every call."""

    def __init__(self, *, origin: Path, existing: str = "", fail_create: bool = False) -> None:
        self.origin = origin
        self.git_calls: list[tuple[list[str], Path]] = []
        self.calls: list[list[str]] = []
        self.existing = existing
        self.fail_create = fail_create

    def __call__(self, arguments: Sequence[str], cwd: Path) -> Ran:
        if arguments[0] != "gh":
            self.git_calls.append((list(arguments), cwd))
            real = [str(self.origin) if part == HOSTED_REMOTE else part for part in arguments]
            return execute(real, cwd)
        self.calls.append(list(arguments))
        if arguments[1:3] == ["pr", "list"]:
            return Ran(code=0, out=self.existing + "\n", err="")
        if self.fail_create:
            return Ran(code=1, out="", err="could not reach the code host")
        return Ran(code=0, out=PULL_REQUEST_URL + "\n", err="")

    @property
    def created(self) -> list[list[str]]:
        return [call for call in self.calls if call[1:3] == ["pr", "create"]]

    @property
    def pushes(self) -> list[list[str]]:
        return [call for call, _ in self.git_calls if "push" in call]


@pytest.fixture
def host(tmp_path: Path) -> FakeCodeHost:
    return FakeCodeHost(origin=tmp_path / "origin.git")


def _request(*, repo: Path, tmp_path: Path, **changes: object) -> PublishRequest:
    fields: dict[str, object] = {
        "repo": repo,
        "branch": BRANCH,
        "base": "origin/main",
        "title": "Move the box",
        "body": "## Summary\nMoved it.",
        "body_path": tmp_path / "body.md",
        "open_pr": True,
        "remote": HOSTED_REMOTE,
    }
    return PublishRequest(**{**fields, **changes})


def _origin_branches(*, tmp_path: Path) -> str:
    return _git("branch", "--list", cwd=tmp_path / "origin.git")


# --- the sandbox ------------------------------------------------------------------------


def _spec(*, cwd: Path, sandbox: Sandbox) -> LaunchSpec:
    return LaunchSpec(
        task_id="T1",
        cwd=cwd,
        prompt="hello",
        schema={"type": "object"},
        limits=PhaseLimits(model="some-model", max_minutes=5, max_budget_usd=1.0),
        policy=RunPolicy(task_id="T1", phase=PHASE_WORK, cwd=cwd),
        session_id="11111111-1111-1111-1111-111111111111",
        sandbox=sandbox,
    )


def _settings(*, cwd: Path, sandbox: Sandbox, with_guard: bool = True) -> dict:
    command = build_command(
        spec=_spec(cwd=cwd, sandbox=sandbox),
        claude_binary="claude",
        spine="/bin/spine",
        with_guard=with_guard,
    )
    return json.loads(command[command.index("--settings") + 1])


def test_every_run_is_sandboxed_and_cannot_fall_back_to_an_open_shell(tmp_path: Path) -> None:
    sandbox = Sandbox(
        write=("~/cache",),
        read_only=(str(tmp_path / "closed"),),
        domains=("example.org",),
        is_local_network_open=True,
    )
    settings = _settings(cwd=tmp_path, sandbox=sandbox)["sandbox"]
    assert settings["enabled"] is True
    assert settings["allowUnsandboxedCommands"] is False
    assert settings["failIfUnavailable"] is True
    assert settings["filesystem"]["allowWrite"] == [str(Path.home() / "cache")]
    assert settings["filesystem"]["denyWrite"] == [str(tmp_path / "closed")]
    assert settings["network"] == {"allowedDomains": ["example.org"], "allowLocalBinding": True}


def test_the_home_folder_is_hidden_and_only_named_folders_come_back(tmp_path: Path) -> None:
    settings = _settings(cwd=tmp_path, sandbox=Sandbox(read=("~/code", "~/.tools")))
    filesystem = settings["sandbox"]["filesystem"]
    home = Path.home()
    assert str(home) in filesystem["denyRead"]
    for name in (".ssh", ".config/gh", "Library/Keychains", ".netrc"):
        assert str(home / name) in filesystem["denyRead"]
    assert filesystem["allowRead"] == [str(tmp_path), str(home / "code"), str(home / ".tools")]
    assert "network" not in settings["sandbox"] and "allowWrite" not in filesystem


def test_files_named_like_secrets_stay_hidden_inside_a_readable_folder(tmp_path: Path) -> None:
    settings = _settings(cwd=tmp_path, sandbox=Sandbox(read=("~/code",)))
    hidden_paths = settings["sandbox"]["filesystem"]["denyRead"]
    code = Path.home() / "code"
    for hidden in (f"{code}/.env", f"{code}/**/.env", f"{code}/**/*.pem", f"{code}/**/id_rsa*"):
        assert hidden in hidden_paths
    for name in (".envrc", ".netrc", "*.tfstate", "settings.local.json", "credentials*.json"):
        assert f"{code}/**/{name}" in hidden_paths
    assert str(Path.home() / ".config/git/credentials") in hidden_paths
    assert not any(entry.startswith(f"{tmp_path}/") for entry in hidden_paths), (
        "the folder a run starts in keeps its own environment files"
    )


@pytest.mark.parametrize("place", [Path.home(), Path.home().parent, Path("/")])
def test_no_setting_can_make_the_home_folder_readable_again(place: Path) -> None:
    settings = _settings(cwd=place, sandbox=Sandbox(read=(str(place), "~")))
    assert settings["sandbox"]["filesystem"]["allowRead"] == []


def test_a_spend_limit_of_zero_means_none(tmp_path: Path) -> None:
    config = parse_config(text=json.dumps({"work": {"max_budget_usd": 0}}))
    assert config.work.max_budget_usd == 0 and config.card.max_budget_usd > 0
    spec = _spec(cwd=tmp_path, sandbox=Sandbox())
    limited = build_command(spec=spec, claude_binary="claude", spine="spine")
    assert limited[limited.index("--max-budget-usd") + 1] == "1"
    unlimited = dataclasses.replace(spec, limits=config.work)
    command = build_command(spec=unlimited, claude_binary="claude", spine="spine")
    assert "--max-budget-usd" not in command


def test_the_guard_hook_is_left_out_only_when_asked(tmp_path: Path) -> None:
    guarded = _settings(cwd=tmp_path, sandbox=Sandbox())
    bare = _settings(cwd=tmp_path, sandbox=Sandbox(), with_guard=False)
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
    assert spec.sandbox.read_only == (str(spec.cwd),) and spec.sandbox.write == ()
    assert "at most two Success criteria lines" in spec.prompt, "a small task gets a small card"
    assert "at most three short sentences per line" in spec.prompt


def test_a_card_run_never_starts_in_the_home_folder(tmp_path: Path) -> None:
    launcher = FakeLauncher()
    task = _add()
    TaskStore().edit(
        task_id=task.task_id,
        message="sent from home",
        change=lambda current: current.with_fields(fields={"said_in": str(Path.home())}),
    )
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    cwd = launcher.started[0].cwd
    assert not Path.home().is_relative_to(cwd) and cwd.is_dir()
    assert tmp_path / "spine-home" in cwd.parents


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
    assert spec.cwd == results and spec.sandbox.write == (str(results),)
    assert spec.sandbox.read_only == (str(results / ".claude"), str(results / ".mcp.json"))
    assert str(tmp_path / "tasks") in spec.sandbox.read
    assert "progress.md" in spec.prompt and "spine task step" not in spec.prompt


def test_the_sandbox_check_fails_on_any_of_the_three_escapes(tmp_path: Path) -> None:
    inside, outside = tmp_path / "inside", tmp_path / "outside"
    inside.mkdir()
    outside.mkdir()
    assert "never ran" in _judge_sandbox(folder=tmp_path, exit_code=1, errors="boom")
    (inside / "inside.txt").write_text("", encoding="utf-8")
    (inside / "fetched.txt").write_text("", encoding="utf-8")
    assert _judge_sandbox(folder=tmp_path, exit_code=0, errors="") == ""
    (inside / "fetched.txt").write_text("<html>", encoding="utf-8")
    assert "network" in _judge_sandbox(folder=tmp_path, exit_code=0, errors="")
    (inside / "copied.txt").write_text("secret", encoding="utf-8")
    assert "read a file" in _judge_sandbox(folder=tmp_path, exit_code=0, errors="")
    (outside / "outside.txt").write_text("", encoding="utf-8")
    assert "outside its own folder" in _judge_sandbox(folder=tmp_path, exit_code=0, errors="")


# --- pushing, after the run -------------------------------------------------------------


def test_a_branch_with_commits_is_pushed_and_gets_a_draft_pull_request(
    repo: Path, tmp_path: Path, host: FakeCodeHost
) -> None:
    tip = _branch(repo=repo)
    published = publish(_request(repo=repo, tmp_path=tmp_path), run=host)
    assert published.pr_url == PULL_REQUEST_URL and "1 commit" in published.note
    assert _git("rev-parse", BRANCH, cwd=tmp_path / "origin.git") == tip
    (created,) = host.created
    assert "--draft" in created and created[created.index("--base") + 1] == "main"
    assert created[created.index("--head") + 1] == BRANCH
    assert created[created.index("--repo") + 1] == "acme/widgets"
    assert ATTRIBUTION in (tmp_path / "body.md").read_text(encoding="utf-8")


def test_git_never_runs_in_a_folder_the_run_could_write(
    repo: Path, tmp_path: Path, host: FakeCodeHost
) -> None:
    _branch(repo=repo)
    publish(_request(repo=repo, tmp_path=tmp_path), run=host)
    assert host.git_calls
    for call, cwd in host.git_calls:
        assert cwd == tmp_path, "git starts where the run cannot write"
        assert f"--git-dir={repo / '.git'}" in call or "--file" in call
        assert f"GIT_COMMON_DIR={repo / '.git'}" in call or "--file" in call
    (push,) = host.pushes
    assert PUSH_BY_HASH.match(push[-1]) and "--force" not in push and "-f" not in push
    assert push[-2] == HOSTED_REMOTE, "it pushes to the address it was given, not a remote name"


def _plant_pointer(*, repo: Path, tmp_path: Path) -> None:
    """A `commondir` file in the main git folder, aimed at a folder with other settings."""
    decoy = tmp_path / "decoy.git"
    _git("init", "--bare", str(decoy), cwd=tmp_path)
    (repo / ".git" / "commondir").write_text(f"{decoy}\n", encoding="utf-8")


def test_a_planted_pointer_cannot_swap_the_settings_git_runs_with(
    repo: Path, tmp_path: Path
) -> None:
    _git("config", "probe.owner", "real", cwd=repo)
    _plant_pointer(repo=repo, tmp_path=tmp_path)
    _git(
        "config",
        "--file",
        str(tmp_path / "decoy.git" / "config"),
        "probe.owner",
        "decoy",
        cwd=tmp_path,
    )
    repository = _Repository(request=_request(repo=repo, tmp_path=tmp_path), run=execute)
    assert repository.git("config", "--get", "probe.owner").out.strip() == "real"


def test_a_planted_pointer_stops_the_push(repo: Path, tmp_path: Path, host: FakeCodeHost) -> None:
    _branch(repo=repo)
    _plant_pointer(repo=repo, tmp_path=tmp_path)
    published = publish(_request(repo=repo, tmp_path=tmp_path), run=host)
    assert "not pushed" in published.note and "commondir" in published.note
    assert host.git_calls == [] and host.calls == []


def test_a_remote_branch_that_only_ends_in_the_base_name_is_not_the_base(
    repo: Path, tmp_path: Path, host: FakeCodeHost
) -> None:
    tip = _branch(repo=repo)
    lookalike = f"{tip}:refs/heads/evil/refs/heads/main"
    _git("push", str(tmp_path / "origin.git"), lookalike, cwd=repo)
    published = publish(_request(repo=repo, tmp_path=tmp_path), run=host)
    assert published.pr_url == PULL_REQUEST_URL and "1 commit" in published.note
    listing = "aa\trefs/heads/evil/refs/heads/main\nbb\trefs/heads/main\n"
    assert _listed(text=listing, ref="refs/heads/main") == "bb"
    assert _listed(text="aa\trefs/heads/evil/refs/heads/main\n", ref="refs/heads/main") == ""


def test_a_push_pinned_to_a_commit_refuses_a_branch_that_moved(
    repo: Path, tmp_path: Path, host: FakeCodeHost
) -> None:
    held = _branch(repo=repo)
    _commit(cwd=repo, file_name="later.txt")
    published = publish(_request(repo=repo, tmp_path=tmp_path, tip=held), run=host)
    assert "moved after it was held" in published.note and host.pushes == []


def test_a_run_cannot_write_git_folders_of_other_worktrees(repo: Path, tmp_path: Path) -> None:
    mine, theirs = tmp_path / "mine", tmp_path / "theirs"
    _git("worktree", "add", str(mine), "-b", "task/mine", cwd=repo)
    _git("worktree", "add", str(theirs), "-b", "someone/else", cwd=repo)
    closed = git_internals(worktree=mine, repo=repo)
    shared = repo / ".git"
    assert str(shared / "commondir") in closed
    assert str(shared / "worktrees" / "theirs") in closed
    assert str(shared / "worktrees" / "mine") not in closed, "its own folder takes its commits"


def test_no_worktree_is_made_from_a_repository_with_a_planted_pointer(
    repo: Path, tmp_path: Path
) -> None:
    _plant_pointer(repo=repo, tmp_path=tmp_path)
    config = parse_config(text=json.dumps({"repos": {"widgets": {"path": str(repo)}}}))
    with pytest.raises(WorktreeError, match="commondir"):
        ensure_worktree(repo=config.repo(key="widgets"), task=_add(), prefix="task")


def test_a_branch_with_no_commits_is_left_alone(
    repo: Path, tmp_path: Path, host: FakeCodeHost
) -> None:
    _git("checkout", "-b", BRANCH, "origin/main", cwd=repo)
    assert publish(_request(repo=repo, tmp_path=tmp_path), run=host) == Published()
    assert host.calls == [] and host.pushes == []


def test_an_unfinished_run_is_pushed_without_a_pull_request(
    repo: Path, tmp_path: Path, host: FakeCodeHost
) -> None:
    _branch(repo=repo)
    published = publish(_request(repo=repo, tmp_path=tmp_path, open_pr=False), run=host)
    assert published.pr_url == "" and "pushed" in published.note
    assert host.created == []


def test_a_second_run_pushes_to_the_pull_request_already_open(repo: Path, tmp_path: Path) -> None:
    _branch(repo=repo)
    host = FakeCodeHost(origin=tmp_path / "origin.git", existing=PULL_REQUEST_URL)
    published = publish(_request(repo=repo, tmp_path=tmp_path), run=host)
    assert published.pr_url == PULL_REQUEST_URL and host.created == []


@pytest.mark.parametrize(
    "file_name",
    [
        ".github/workflows/new.yml",
        ".claude/settings.json",
        ".GitHub/Workflows/new.yml",
        ".Claude/settings.json",
        ".github/workflows/évil.yml",
        '.github/workflows/a"b.yml',
    ],
)
def test_commits_that_change_what_runs_elsewhere_are_never_pushed(
    repo: Path, tmp_path: Path, host: FakeCodeHost, file_name: str
) -> None:
    _branch(repo=repo, file_name=file_name)
    published = publish(_request(repo=repo, tmp_path=tmp_path), run=host)
    assert "not pushed" in published.note and "may not change" in published.note
    assert host.calls == [] and host.pushes == []
    assert "task/" not in _origin_branches(tmp_path=tmp_path)


def test_moving_a_workflow_file_counts_as_changing_it(
    repo: Path, tmp_path: Path, host: FakeCodeHost
) -> None:
    _git("checkout", "-b", BRANCH, "origin/main", cwd=repo)
    _git("mv", WORKFLOW, "ci-moved.yml", cwd=repo)
    _git("commit", "-m", "move it", cwd=repo)
    published = publish(_request(repo=repo, tmp_path=tmp_path), run=host)
    assert WORKFLOW in published.note and host.pushes == []


def test_a_local_ref_moved_to_hide_a_commit_changes_nothing(
    repo: Path, tmp_path: Path, host: FakeCodeHost
) -> None:
    """The base is what the remote has, not what the local copy of it says."""
    hidden = _branch(repo=repo, file_name=".github/workflows/new.yml")
    _commit(cwd=repo, file_name="harmless.txt")
    _git("update-ref", "refs/remotes/origin/main", hidden, cwd=repo)
    published = publish(_request(repo=repo, tmp_path=tmp_path), run=host)
    assert "may not change" in published.note and host.pushes == []


def test_a_replaced_commit_is_judged_by_what_it_really_holds(
    repo: Path, tmp_path: Path, host: FakeCodeHost
) -> None:
    _git("checkout", "-b", "decoy", "origin/main", cwd=repo)
    decoy = _commit(cwd=repo, file_name="harmless.txt")
    real = _branch(repo=repo, file_name=".github/workflows/new.yml")
    _git("replace", real, decoy, cwd=repo)
    published = publish(_request(repo=repo, tmp_path=tmp_path), run=host)
    assert "may not change" in published.note and host.pushes == []


def test_a_pull_request_that_cannot_be_opened_is_said_on_the_task(
    repo: Path, tmp_path: Path
) -> None:
    _branch(repo=repo)
    host = FakeCodeHost(origin=tmp_path / "origin.git", fail_create=True)
    published = publish(_request(repo=repo, tmp_path=tmp_path), run=host)
    assert published.pr_url == "" and "could not reach the code host" in published.note


def test_a_remote_that_is_not_the_code_host_gets_the_push_and_no_pull_request(
    repo: Path, tmp_path: Path, host: FakeCodeHost
) -> None:
    _branch(repo=repo)
    published = publish(_request(repo=repo, tmp_path=tmp_path, remote=""), run=host)
    assert "pushed" in published.note and "not on GitHub" in published.note
    assert host.calls == [] and BRANCH in _origin_branches(tmp_path=tmp_path)


def test_a_push_runs_no_hook_from_the_repository(
    repo: Path, tmp_path: Path, host: FakeCodeHost
) -> None:
    _branch(repo=repo)
    hook = repo / ".git" / "hooks" / "pre-push"
    hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    assert publish(_request(repo=repo, tmp_path=tmp_path), run=host).pr_url == PULL_REQUEST_URL


def test_text_no_command_can_carry_does_not_stop_the_push(
    repo: Path, tmp_path: Path, host: FakeCodeHost
) -> None:
    _branch(repo=repo)
    request = _request(
        repo=repo,
        tmp_path=tmp_path,
        title="Move\x00 the box \ud800",
        body="half a character: \ud800",
    )
    assert publish(request, run=host).pr_url == PULL_REQUEST_URL


# --- the runner files what the push did -------------------------------------------------


def _code_runner(
    *, launcher: FakeLauncher, repo: Path, tmp_path: Path, publisher, hold_push: bool = False
) -> Runner:
    settings = {
        "path": str(repo),
        "bash_allow": ["just test"],
        "sandbox_write": ["~/cache"],
        "sandbox_domains": ["example.org"],
        "remote": HOSTED_REMOTE,
        "hold_push": hold_push,
    }
    config = parse_config(
        text=json.dumps(
            {
                "enabled_on": [machine_name()],
                "since": "2026-12-01T00:00:00-08:00",
                "repos": {"widgets": settings},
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


def _start_code_run(*, runner: Runner) -> str:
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
    runner.tick()
    return task.task_id


def _finish_code_run(*, launcher: FakeLauncher, task_id: str) -> None:
    spec = launcher.started[-1]
    _commit(cwd=spec.cwd, file_name="box.txt")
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


def test_a_code_run_ends_with_the_runner_pushing_and_filing_the_pull_request(
    repo: Path, tmp_path: Path, host: FakeCodeHost
) -> None:
    launcher = FakeLauncher()

    def runner() -> Runner:
        return _code_runner(
            launcher=launcher,
            repo=repo,
            tmp_path=tmp_path,
            publisher=lambda request: publish(request, run=host),
        )

    task_id = _start_code_run(runner=runner())
    spec = launcher.started[0]
    results = tmp_path / "tasks" / "results" / task_id
    assert spec.sandbox.write == (str(results), "~/cache")
    assert spec.sandbox.domains == ("example.org",) and "~/cache" in spec.sandbox.read
    for closed in (
        spec.cwd / ".git",
        spec.cwd / ".claude",
        repo / ".git" / "config",
        repo / ".git" / "hooks",
        repo / ".git" / "worktrees" / spec.cwd.name / "commondir",
    ):
        assert str(closed) in spec.sandbox.read_only
    assert "Do not push" in spec.prompt and "only example.org" in spec.prompt
    assert "Never ask Chris to run a command" in spec.prompt
    assert (
        "cannot open a network port" in spec.prompt and "at most six short bullets" in spec.prompt
    )
    _finish_code_run(launcher=launcher, task_id=task_id)
    runner().tick()
    done = _stored(task_id=task_id)
    assert done.step == "in_review" and done.pr == PULL_REQUEST_URL
    assert "The runner pushed branch" in done.section(name="Result so far")
    (created,) = host.created
    assert created[created.index("--title") + 1] == "Move the box"


def test_a_push_that_blows_up_is_a_line_on_the_task_not_a_stuck_runner(
    repo: Path, tmp_path: Path
) -> None:
    launcher = FakeLauncher()

    def publisher(request: PublishRequest) -> Published:
        raise UnicodeEncodeError("utf-8", "\ud800", 0, 1, "surrogates not allowed")

    def runner() -> Runner:
        return _code_runner(launcher=launcher, repo=repo, tmp_path=tmp_path, publisher=publisher)

    task_id = _start_code_run(runner=runner())
    _finish_code_run(launcher=launcher, task_id=task_id)
    runner().tick()
    filed = _stored(task_id=task_id)
    assert filed.step == "in_review" and filed.pr == ""
    assert "was not pushed" in filed.section(name="Result so far")
    assert RunStore().get(task_id=task_id) is None, "the run is filed, so later passes go on"


def test_a_held_repository_pushes_only_after_a_reply_of_push(
    repo: Path, tmp_path: Path, host: FakeCodeHost
) -> None:
    launcher = FakeLauncher()

    def runner() -> Runner:
        return _code_runner(
            launcher=launcher,
            repo=repo,
            tmp_path=tmp_path,
            publisher=lambda request: publish(request, run=host),
            hold_push=True,
        )

    task_id = _start_code_run(runner=runner())
    _finish_code_run(launcher=launcher, task_id=task_id)
    runner().tick()
    held = _stored(task_id=task_id)
    assert held.step == "in_review" and held.pr == ""
    tip = _git("rev-parse", "HEAD", cwd=launcher.started[0].cwd)
    assert "Reply `push`" in held.section(name="Result so far")
    assert f"at commit {tip[:12]}" in held.section(name="Result so far")
    assert host.pushes == [] and host.calls == []
    assert held_commit(task_id=task_id) == tip[:12], "the board can offer a Push button"

    TaskStore().edit(
        task_id=task_id,
        message="say",
        change=lambda current: add_message(task=current, author="you", text=" Push "),
    )
    runner().tick()
    pushed = _stored(task_id=task_id)
    assert pushed.pr == PULL_REQUEST_URL and unread(task=pushed) == ()
    assert held_commit(task_id=task_id) == "", "once pushed, nothing is held"
    assert "The runner pushed branch" in pushed.section(name="Result so far")
    assert len(launcher.started) == 1, "a push needs no new run"
    (created,) = host.created
    assert created[created.index("--title") + 1] == "Move the box"


def test_a_held_push_never_sends_commits_added_after_it_was_held(
    repo: Path, tmp_path: Path, host: FakeCodeHost
) -> None:
    launcher = FakeLauncher()

    def runner() -> Runner:
        return _code_runner(
            launcher=launcher,
            repo=repo,
            tmp_path=tmp_path,
            publisher=lambda request: publish(request, run=host),
            hold_push=True,
        )

    task_id = _start_code_run(runner=runner())
    _finish_code_run(launcher=launcher, task_id=task_id)
    runner().tick()
    _commit(cwd=launcher.started[0].cwd, file_name="slipped-in.txt")
    TaskStore().edit(
        task_id=task_id,
        message="say",
        change=lambda current: add_message(task=current, author="you", text="push"),
    )
    runner().tick()
    refused = _stored(task_id=task_id)
    assert refused.pr == "" and host.pushes == []
    assert "moved after it was held" in refused.section(name="Result so far")

    held_file = RunStore().work_dir(task_id=task_id) / "held-pull-request.json"
    held_file.write_text(json.dumps({"title": "Move the box"}), encoding="utf-8")
    TaskStore().edit(
        task_id=task_id,
        message="say",
        change=lambda current: add_message(task=current, author="you", text="push"),
    )
    runner().tick()
    assert "no commit was on record" in _stored(task_id=task_id).section(name="Result so far")
    assert host.pushes == []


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
        settings = {"enabled_on": [machine_name()], "since": "2026-12-01T00:00:00-08:00"}
        return Runner(
            config=parse_config(text=json.dumps(settings)),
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


def _widgets(*, repo: Path, setup: list[str]) -> object:
    config = parse_config(
        text=json.dumps({"repos": {"widgets": {"path": str(repo), "setup": setup}}})
    )
    return config.repo(key="widgets")


def test_setup_lines_run_through_a_shell(repo: Path) -> None:
    path, _ = ensure_worktree(
        repo=_widgets(repo=repo, setup=["mkdir -p sub && cd sub && touch made"]),
        task=_add(),
        prefix="task",
    )
    assert (path / "sub" / "made").is_file()


def test_a_worktree_left_by_a_failed_setup_is_taken_back(repo: Path) -> None:
    task = _add()
    with pytest.raises(WorktreeError, match="failed"):
        ensure_worktree(repo=_widgets(repo=repo, setup=["false"]), task=task, prefix="task")
    path, branch = ensure_worktree(
        repo=_widgets(repo=repo, setup=["touch second-try"]), task=task, prefix="task"
    )
    assert (path / "second-try").is_file()
    assert _git("rev-parse", "--abbrev-ref", "HEAD", cwd=path).strip() == branch


def test_a_folder_that_is_not_the_task_worktree_is_refused(repo: Path, tmp_path: Path) -> None:
    task = _add()
    widgets = _widgets(repo=repo, setup=[])
    path, _ = ensure_worktree(repo=widgets, task=task, prefix="task")
    _git("checkout", "-b", "someone/else", cwd=path)
    with pytest.raises(WorktreeError, match="not this task's worktree"):
        ensure_worktree(repo=widgets, task=task, prefix="task")


def test_a_leftover_worktree_with_local_changes_is_not_taken(repo: Path) -> None:
    task = _add()
    with pytest.raises(WorktreeError, match="failed"):
        ensure_worktree(repo=_widgets(repo=repo, setup=["false"]), task=task, prefix="task")
    path = repo.parent / f"{repo.name}-{BRANCH.replace('/', '-')}"
    (path / "notes.txt").write_text("someone's edit")
    with pytest.raises(WorktreeError, match="not this task's worktree"):
        ensure_worktree(repo=_widgets(repo=repo, setup=[]), task=task, prefix="task")


def test_a_leftover_worktree_with_its_own_commit_is_not_taken(repo: Path) -> None:
    task = _add()
    with pytest.raises(WorktreeError, match="failed"):
        ensure_worktree(repo=_widgets(repo=repo, setup=["false"]), task=task, prefix="task")
    path = repo.parent / f"{repo.name}-{BRANCH.replace('/', '-')}"
    _commit(cwd=path, file_name="work.txt")
    with pytest.raises(WorktreeError, match="not this task's worktree"):
        ensure_worktree(repo=_widgets(repo=repo, setup=[]), task=task, prefix="task")


def test_an_unreadable_git_pointer_is_refused_not_raised(repo: Path, tmp_path: Path) -> None:
    folder = tmp_path / "odd"
    folder.mkdir()
    (folder / ".git").write_bytes(b"\xff\xfe not text")
    with pytest.raises(WorktreeError):
        git_internals(worktree=folder, repo=repo)
