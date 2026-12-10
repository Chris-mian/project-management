"""The guard on background runs: what a card run and a work run may and may not do."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from spine.guard.worker import (
    GUARD_LOG_ENV_VAR,
    PHASE_CARD,
    PHASE_WORK,
    POLICY_ENV_VAR,
    RunPolicy,
    check_bash,
    decide,
    decide_from_hook,
)

BRANCH = "task/t1-move-the-box"
SLACK_READ_TOOL = "mcp__chat__read_thread"
SLACK_SEND_TOOL = "mcp__chat__send_message"


@pytest.fixture
def worktree(tmp_path: Path) -> Path:
    folder = tmp_path / "repo-task-t1"
    (folder / "src").mkdir(parents=True)
    (folder / ".git").mkdir()
    (folder / ".github" / "workflows").mkdir(parents=True)
    return folder


def _card_policy(*, cwd: Path) -> RunPolicy:
    return RunPolicy(task_id="T1", phase=PHASE_CARD, cwd=cwd, mcp_read=(SLACK_READ_TOOL,))


def _work_policy(*, cwd: Path) -> RunPolicy:
    return RunPolicy(
        task_id="T1",
        phase=PHASE_WORK,
        cwd=cwd,
        roots=(cwd,),
        branch=BRANCH,
        bash_allow=(("just", "api-test"),),
        mcp_read=(SLACK_READ_TOOL,),
    )


def _bash(*, command: str, policy: RunPolicy, branch: str = BRANCH) -> bool:
    return check_bash(
        command=command, policy=policy, cwd=policy.cwd, branch_of=lambda _cwd: branch
    ).allowed


@pytest.mark.parametrize(
    "command",
    [
        "ls -la",
        "cat src/app.py",
        "grep -rn widget src | head -20",
        "git status",
        "git log --oneline -5",
        "git diff main...HEAD",
        "git branch --show-current",
        "gh pr view 12 --json title,state",
        "gh pr list --state open",
        "gh api repos/acme/widgets/pulls/12/comments",
        "sed -n 1,40p src/app.py",
        "spine task show --id T1",
        "ls > /dev/null 2>&1",
    ],
)
def test_a_card_run_may_read(worktree: Path, command: str) -> None:
    assert _bash(command=command, policy=_card_policy(cwd=worktree))


@pytest.mark.parametrize(
    "command",
    [
        "touch notes.txt",
        "echo hi > notes.txt",
        "cat src/app.py >> notes.txt",
        "rm -rf src",
        "mkdir out",
        "git add -A",
        "git commit -m x",
        "git push origin " + BRANCH,
        "git checkout -b other",
        "git stash",
        "gh pr create --draft --title x --body y",
        "gh api -X POST repos/acme/widgets/issues",
        "gh api repos/acme/widgets/issues -f title=x",
        "sed -i s/a/b/ src/app.py",
        'python3 -c \'open("x","w")\'',
        "uv run pytest",
        "curl https://example.com",
        "ssh host ls",
        "ls $(touch x)",
        "ls `touch x`",
        "cat <(touch x)",
        "rm {a,/etc/x}",
        "find . -delete",
        "find . -exec rm {} +",
        "sort -o out.txt in.txt",
        "git diff --output=out.txt",
        "spine task step --id T2 --note x",
        "spine task done --id T1",
        "env X=1 touch x",
        "xargs rm",
        "bash -c 'touch x'",
        "sudo ls",
    ],
)
def test_a_card_run_may_not_change_anything(worktree: Path, command: str) -> None:
    assert not _bash(command=command, policy=_card_policy(cwd=worktree))


@pytest.mark.parametrize(
    "command",
    [
        "git add src/app.py",
        "git commit -m 'move the box'",
        "git push origin " + BRANCH,
        "git push -u origin " + BRANCH,
        "gh pr create --draft --title x --body y",
        "gh pr edit --title 'new title'",
        "git stash list",
        "just api-test tests/test_box.py",
        "uv run pytest -q",
        "mkdir -p src/new",
        "touch src/new/file.py",
        "echo hi > src/notes.txt",
        "rm src/old.py",
        "spine task step --id T1 --note 'half way'",
        "cd src && ls",
    ],
)
def test_a_work_run_may_work_inside_its_worktree(worktree: Path, command: str) -> None:
    assert _bash(command=command, policy=_work_policy(cwd=worktree))


@pytest.mark.parametrize(
    "command",
    [
        "git push origin main",
        "git push origin " + BRANCH + ":main",
        "git push --force origin " + BRANCH,
        "git push -f origin " + BRANCH,
        "git push --force-with-lease origin " + BRANCH,
        "git push upstream " + BRANCH,
        "git push origin --delete " + BRANCH,
        "git push --all",
        "git commit --amend -m x",
        "git commit --no-verify -m x",
        "git reset --hard HEAD~1",
        "git checkout main",
        "git merge --abort && git checkout -b other",
        "git config user.email x@example.com",
        "git remote add other https://example.com/x.git",
        "git worktree add ../other",
        "git stash",
        "gh pr create --title x --body y",
        "gh pr merge 12",
        "gh pr ready 12",
        "gh pr comment 12 --body hi",
        "gh pr review 12 --approve",
        "gh pr edit 12 --add-reviewer someone",
        "gh pr edit 12 --title 'another pull request'",
        "gh pr edit --title x 12 --add-label bug",
        "gh issue create --title x",
        "gh workflow run deploy.yml",
        "gh release create v1",
        "echo hi > /tmp/outside.txt",
        "echo hi > ../outside.txt",
        "touch .git/hooks/pre-commit",
        "echo x > .github/workflows/deploy.yml",
        "echo x > .claude/settings.json",
        "rm -rf /",
        "cd / && rm -rf tmp",
        "cp src/app.py ~/.ssh/config",
        "cat ~/.ssh/id_rsa",
        "cat .env",
        "kubectl get pods",
        "aws s3 ls",
        "curl -X POST https://example.com",
        "spine task go --id T1",
        "spine task step --id T1 --step done",
        "spine task say --id T1 --text hi",
        "just deploy",
        "npm publish",
    ],
)
def test_a_work_run_may_not_reach_past_its_worktree(worktree: Path, command: str) -> None:
    assert not _bash(command=command, policy=_work_policy(cwd=worktree))


def test_a_push_is_refused_when_another_branch_is_checked_out(worktree: Path) -> None:
    policy = _work_policy(cwd=worktree)
    assert not _bash(command="git push origin " + BRANCH, policy=policy, branch="main")


def test_edit_tools_follow_the_phase_and_the_worktree(worktree: Path, tmp_path: Path) -> None:
    card, work = _card_policy(cwd=worktree), _work_policy(cwd=worktree)
    inside = {"file_path": str(worktree / "src" / "app.py")}
    assert not decide(tool_name="Write", tool_input=inside, policy=card).allowed
    assert decide(tool_name="Write", tool_input=inside, policy=work).allowed
    assert decide(tool_name="Edit", tool_input=inside, policy=work).allowed
    for outside in (
        tmp_path / "elsewhere.py",
        worktree / ".git" / "config",
        worktree / ".github" / "workflows" / "ci.yml",
        worktree / ".claude" / "settings.json",
        worktree / "src" / ".." / ".." / "escape.py",
    ):
        refused = decide(tool_name="Write", tool_input={"file_path": str(outside)}, policy=work)
        assert not refused.allowed, outside
    assert not decide(tool_name="Write", tool_input={}, policy=work).allowed


def test_a_link_out_of_the_worktree_is_not_writable(worktree: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (worktree / "src" / "door").symlink_to(outside)
    target = {"file_path": str(worktree / "src" / "door" / "file.py")}
    assert not decide(
        tool_name="Write", tool_input=target, policy=_work_policy(cwd=worktree)
    ).allowed


def test_reading_is_allowed_except_secrets(worktree: Path) -> None:
    policy = _card_policy(cwd=worktree)
    assert decide(tool_name="Read", tool_input={"file_path": "/etc/hosts"}, policy=policy).allowed
    assert decide(tool_name="Grep", tool_input={"pattern": "x"}, policy=policy).allowed
    for secret in ("~/.ssh/id_rsa", str(worktree / ".env"), "~/.aws/credentials"):
        refused = decide(tool_name="Read", tool_input={"file_path": secret}, policy=policy)
        assert not refused.allowed, secret
    example = {"file_path": str(worktree / ".env.example")}
    assert decide(tool_name="Read", tool_input=example, policy=policy).allowed


def test_outside_tools_are_refused_unless_listed(worktree: Path) -> None:
    policy = _work_policy(cwd=worktree)
    assert decide(tool_name=SLACK_READ_TOOL, tool_input={}, policy=policy).allowed
    for tool in (SLACK_SEND_TOOL, "mcp__tracker__save_issue", "WebFetch", "Workflow", "Mystery"):
        assert not decide(tool_name=tool, tool_input={}, policy=policy).allowed, tool
    assert not decide(tool_name="WebSearch", tool_input={"query": "x"}, policy=policy).allowed
    isolated = {"prompt": "x", "isolation": "worktree"}
    assert not decide(tool_name="Agent", tool_input=isolated, policy=policy).allowed
    assert decide(tool_name="Agent", tool_input={"prompt": "x"}, policy=policy).allowed


def test_the_hook_refuses_when_it_cannot_read_its_policy(tmp_path: Path) -> None:
    payload = json.dumps({"tool_name": "Read", "tool_input": {"file_path": "/etc/hosts"}})
    assert not decide_from_hook(payload_text=payload, environ={}).allowed
    missing = {POLICY_ENV_VAR: str(tmp_path / "none.json")}
    assert not decide_from_hook(payload_text=payload, environ=missing).allowed
    broken = tmp_path / "policy.json"
    broken.write_text("{not json", encoding="utf-8")
    assert not decide_from_hook(payload_text=payload, environ={POLICY_ENV_VAR: str(broken)}).allowed


def test_the_hook_decides_and_logs(worktree: Path, tmp_path: Path) -> None:
    policy_path = tmp_path / "policy.json"
    policy_path.write_text(_card_policy(cwd=worktree).as_json(), encoding="utf-8")
    log_path = tmp_path / "guard.log"
    environ = {POLICY_ENV_VAR: str(policy_path), GUARD_LOG_ENV_VAR: str(log_path)}
    read = json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}})
    write = json.dumps({"tool_name": "Bash", "tool_input": {"command": "touch x"}})
    assert decide_from_hook(payload_text=read, environ=environ).allowed
    assert not decide_from_hook(payload_text=write, environ=environ).allowed
    assert not decide_from_hook(payload_text="not json", environ=environ).allowed
    assert log_path.read_text(encoding="utf-8").splitlines()[:2] == ["allow\tBash", "refuse\tBash"]
