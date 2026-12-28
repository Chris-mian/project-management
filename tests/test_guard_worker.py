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
        "spine task step --id T1 --result 'half way' --missing tests",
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


# --- ways past the guard that a review found; each must stay closed -------------------------

OUTSIDE = "/tmp/outside-the-task"


@pytest.mark.parametrize(
    "command",
    [
        # a comment hides the next line from the check, not from the shell
        "ls # don't\nrm -rf " + OUTSIDE + " # '",
        'ls # say "hi\nrm -rf ' + OUTSIDE + '\n# "',
        # git accepts any unique start of a long flag
        "git grep --open='touch x' -e hi",
        "git grep -nOsh hi",
        "git fetch --upload-pac='touch x' .",
        "git diff --outp=x",
        "git diff --no-index a b",
        # a quoted line break is deleted by the shell
        'find . "-ex\\\nec" touch x ";"',
        # fetch that writes or deletes local branches
        "git fetch origin main:main",
        "git fetch -q . +main:other",
        "git fetch -q --prune --update-head-ok /some/path 'refs/heads/*:refs/heads/*'",
        "git fetch upstream",
        # remote and settings
        "git remote -v set-url origin https://example.invalid/y.git",
        "git remote -v add other https://example.invalid/y.git",
        "git remote -v remove origin",
        "git config --get a --global",
        "git worktree list ../x",
        # GitHub writes and the token
        "gh api -XPOST repos/o/r/issues/1/comments -fbody=hi",
        "gh api repos/o/r/issues/1/comments -fbody=hi",
        "gh api repos/o/r/issues/1/comments -Fbody=@note.txt",
        "gh api --method POST repos/o/r/issues",
        "gh api -X=POST repos/o/r/issues",
        "gh api repos/o/r/issues repos/o/r/pulls",
        "gh auth status --show-token",
        "gh auth status -t",
        # patterns the shell expands after the check
        "cat ~/.ss?/id_rsa",
        "cat ~-/notes.txt",
        "cat ~other/notes.txt",
        "cd ~/.ss?",
        # cd that lands somewhere other than the check thinks
        "cd -P /tmp",
        "cd -",
        "cd nope-not-a-folder",
        "cd a b",
        # task commands, by an abbreviation the command line would accept
        "spine task step --id T1 --ste done",
        "spine task ask --id T1 --i T9 --question q",
        "spine task step --id T1 --pr https://example.invalid/1",
        "spine task step --id T1 extra",
        # read commands that write
        "sort -oout.txt a.txt",
        "sort -uo out.txt a.txt",
        "sort --outp=out.txt a.txt",
        "uniq a.txt out.txt",
        "file -C -m a.txt",
        "find . -fprint0 out",
        "find . -execdir rm ;",
        "sed -n 1p -i a.txt",
        "sed -n 1p -e 'w out' a.txt",
        "rg --hostname-bin=sh x",
    ],
)
@pytest.mark.parametrize("phase", [PHASE_CARD, PHASE_WORK])
def test_found_ways_past_stay_closed_in_both_phases(
    worktree: Path, command: str, phase: str
) -> None:
    policy = _card_policy(cwd=worktree) if phase == PHASE_CARD else _work_policy(cwd=worktree)
    assert not _bash(command=command, policy=policy)


PR_CREATE = "gh pr create"
PR_EDIT = "gh pr edit"


@pytest.mark.parametrize(
    "command",
    [
        # redirects the shell reads differently
        "cp x.sh >(sh)",
        'echo hi > ".."/x',
        "echo hi >'..'/../x",
        "echo hi > \\.\\./x",
        "echo hi >& " + OUTSIDE,
        "echo hi >&" + OUTSIDE,
        "echo hi > src/*.txt",
        # patterns into the closed folders
        "rm -rf .gi?",
        "rm -rf .*",
        "cp evil.yml .github/workflow?/",
        # cd that fails leaves the shell where it was
        "cd nope ; rm -rf ../victim",
        # git writing paths the run may not edit, and switching branch
        "git mv a.txt .github/workflows/evil.yml",
        "git rm -r .github/workflows",
        "git restore --source=HEAD~1 -- .claude",
        "git restore --source=HEAD~1 .",
        "git checkout -bnewbranch --",
        "git checkout -Bnewb --",
        "git checkout --detach --",
        "git checkout --orphan=x --",
        # commit and reset safety flags, clustered or abbreviated
        "git commit -nm msg",
        "git commit -anm msg",
        "git commit --no-verif -m x",
        "git commit --amen --no-edit",
        "git reset --har HEAD~1",
        "git add -f .secret",
        # destinations
        "cp -t " + OUTSIDE + " a.txt",
        "cp --target-directory=" + OUTSIDE + " a.txt",
        "mv --target-directory=" + OUTSIDE + " a.txt",
        "chmod -w " + OUTSIDE + " a.txt",
        "chmod 644 " + OUTSIDE,
        # pull request forms
        PR_CREATE + " --draft --draft=false --title t --body b",
        PR_CREATE + " -d -Rother/repo --title t --body b",
        PR_CREATE + " --draft --title t --body b --head someone-else",
        PR_CREATE + " --draft --title t --body b --reviewer someone",
        PR_EDIT + " --body-file=" + str(Path.home()) + "/.aws/credentials",
        PR_EDIT + " --body-file ~/.aws/credentials",
        # test commands told to run something else
        "go test -exec='touch x' ./...",
        "npm test --script-shell=/tmp/x",
        "make test --eval=x",
        "make test SHELL=/tmp/x",
        "node --test -e 1",
        "just api-test --justfile /tmp/other",
        "just api-test --shell sh",
    ],
)
def test_found_ways_past_stay_closed_in_a_work_run(worktree: Path, command: str) -> None:
    assert not _bash(command=command, policy=_work_policy(cwd=worktree))


def test_a_copied_link_is_not_written_through_on_the_same_line(
    worktree: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside.md"
    outside.write_text("keep", encoding="utf-8")
    link = tmp_path / "link.md"
    link.symlink_to(outside)
    policy = _work_policy(cwd=worktree)
    assert not _bash(command=f"cp -R {link} lnk ; echo evil >> lnk", policy=policy)
    assert _bash(command=f"cp -R {link} lnk", policy=policy)


def test_git_and_pull_request_writes_need_the_tasks_own_worktree(
    worktree: Path, tmp_path: Path
) -> None:
    other = tmp_path / "another-repo"
    other.mkdir()
    policy = _work_policy(cwd=worktree)
    for command in (
        f"cd {other} && git add -A",
        f"cd {other} && git commit -m x",
        f"cd {other} && git push",
        f"cd {other} && {PR_CREATE} --draft --title t --body b",
    ):
        assert not _bash(command=command, policy=policy), command


def test_a_search_of_a_folder_above_credentials_is_refused(worktree: Path) -> None:
    card = _card_policy(cwd=worktree)
    for command in ("grep -r aws_secret ~", "rg token ~/.config", "grep -R x /"):
        assert not _bash(command=command, policy=card), command
    assert _bash(command="grep -rn widget src", policy=card)
    assert _bash(command="rg widget", policy=card)
    for tool_input in (
        {"pattern": "token", "path": "~/.config"},
        {"pattern": "secret", "path": "~", "glob": ".aws/*"},
    ):
        assert not decide(tool_name="Grep", tool_input=tool_input, policy=card).allowed
    listed = {"pattern": str(Path("~/.ssh").expanduser()) + "/*"}
    assert not decide(tool_name="Glob", tool_input=listed, policy=card).allowed
    assert decide(tool_name="Grep", tool_input={"pattern": "widget"}, policy=card).allowed
    assert decide(tool_name="Glob", tool_input={"pattern": "src/**/*.py"}, policy=card).allowed


@pytest.mark.parametrize(
    "command",
    [
        "git fetch",
        "git fetch origin",
        "git fetch -q origin main",
        "git remote -v",
        "git remote get-url origin",
        "git config --get user.name",
        "git stash list",
        "git worktree list",
        "git log --oneline --author=someone -5",
        "git diff --exit-code",
        "git grep -n widget -- src",
        "gh api repos/o/r/pulls/12/comments --paginate --jq '.[].body'",
        "gh api -X GET repos/o/r/pulls",
        "gh auth status",
        "ls *.py",
        "cat src/*.py",
        "sort -u -k2 a.txt",
        "uniq -c a.txt",
        "uniq -f 1 a.txt",
        "find . -name '*.py' -o -name '*.md'",
        "rg --pretty widget src",
        "sed -n '1,40p' a.txt b.txt",
        "ls 2>&1 | head -5",
        "cd src",
    ],
)
def test_ordinary_reads_still_pass(worktree: Path, command: str) -> None:
    assert _bash(command=command, policy=_card_policy(cwd=worktree))


@pytest.mark.parametrize(
    "command",
    [
        "git add -A",
        "git add src/app.py tests",
        "git commit -am 'move the box'",
        "git commit -m title -m body",
        "git commit --message='move the box'",
        "git reset --soft HEAD~1",
        "git checkout -- src/app.py",
        "git checkout -- .",
        "git restore src/app.py",
        "git restore --staged src/app.py",
        "git restore .",
        "git mv src/app.py src/main.py",
        "git rm -r src/old",
        "git merge origin/main --no-edit",
        "git push",
        PR_CREATE + " --draft --title t --body-file notes.md --base main",
        PR_CREATE + " -d --fill --head " + BRANCH,
        PR_EDIT + " --body-file notes.md",
        "cp /etc/hosts src/hosts.txt",
        "mv src/a.py src/b.py",
        "chmod u+x src/run.sh",
        "chmod -R 755 src",
        "rm -rf src/old",
        "mkdir -p src/new -- src/other",
        "echo hi > src/notes.txt 2>&1",
        "echo hi >> src/notes.txt",
        "uv run pytest -q -k box",
        "npm test -- --watch=false",
        "just api-test tests/test_box.py",
    ],
)
def test_ordinary_work_still_passes(worktree: Path, command: str) -> None:
    assert _bash(command=command, policy=_work_policy(cwd=worktree))


def test_a_pattern_that_expands_to_credentials_is_refused(
    worktree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    (home / ".aws").mkdir(parents=True)
    (home / ".aws" / "credentials").write_text("secret", encoding="utf-8")
    (home / ".netrc").write_text("secret", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    card = _card_policy(cwd=worktree)
    for command in ("cat ~/.aw?/credentials", "cat ~/.net[r]c", "head -1 ~/.*rc"):
        assert not _bash(command=command, policy=card), command


# --- second review ---------------------------------------------------------------------------


@pytest.fixture
def fake_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    for folder in (".ssh", ".aws", ".config/gh", ".config/other/deep"):
        (home / folder).mkdir(parents=True)
    (home / ".ssh" / "config").write_text("secret", encoding="utf-8")
    (home / ".aws" / "credentials").write_text("secret", encoding="utf-8")
    (home / ".npmrc").write_text("secret", encoding="utf-8")
    (home / ".config" / "gh" / "hosts.yml").write_text("secret", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    return home


def test_upper_case_spellings_of_credentials_are_refused(worktree: Path, fake_home: Path) -> None:
    card = _card_policy(cwd=worktree)
    for command in (
        f"cat {fake_home}/.NPMRC",
        f"cat {fake_home}/.SSH/config",
        f"cat {fake_home}/.Config/GH/hosts.yml",
        f"grep -r aws {fake_home}/.AWS",
        f"rg oauth {fake_home}/.CONFIG",
        f"jq -R . {fake_home}/.NPMRC",
        f"git blame --contents {fake_home}/.NPMRC -- a.txt",
        "cat .ENV",
    ):
        assert not _bash(command=command, policy=card), command
    for tool, tool_input in (
        ("Read", {"file_path": f"{fake_home}/.SSH/config"}),
        ("Read", {"file_path": f"{fake_home}/.NPMRC"}),
        ("Grep", {"pattern": "x", "path": f"{fake_home}/.CONFIG/GH"}),
        ("Grep", {"pattern": "x", "path": f"{fake_home}/.Config"}),
        ("Glob", {"pattern": f"{fake_home}/.SSH/*"}),
    ):
        assert not decide(tool_name=tool, tool_input=tool_input, policy=card).allowed, tool_input


def test_a_folder_above_credentials_is_refused_even_when_it_is_not_there(
    worktree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty_home = tmp_path / "empty-home"
    empty_home.mkdir()
    monkeypatch.setenv("HOME", str(empty_home))
    card = _card_policy(cwd=worktree)
    assert not _bash(command=f"rg oauth {empty_home}/.CONFIG", policy=card)
    assert _bash(command=f"rg oauth {empty_home}/notes", policy=card)
    (empty_home / ".CONFIG").write_text("plain file", encoding="utf-8")
    assert _bash(command=f"cat {empty_home}/.CONFIG", policy=card)


def test_upper_case_spellings_of_closed_folders_are_refused(worktree: Path) -> None:
    work = _work_policy(cwd=worktree)
    for command in (
        "echo x > .GIT/config",
        "rm -rf .GIT",
        "echo x > .GITHUB/workflows/evil.yml",
        "cp evil.yml .GITHUB/WORKFLOWS/",
        "echo x > .Claude/settings.json",
    ):
        assert not _bash(command=command, policy=work), command
    for target in (".GITHUB/workflows/ci.yml", ".GIT", ".CLAUDE/settings.json", ".g‌it/config"):
        refused = decide(
            tool_name="Write", tool_input={"file_path": str(worktree / target)}, policy=work
        )
        assert not refused.allowed, target


@pytest.mark.parametrize(
    "command",
    [
        # zsh turns `=name` into that program's path
        "cp payload =spine",
        "echo x > =spine",
        "cat =git",
        # find reads its expression after `--`
        "find -- . -delete",
        "find -- . -maxdepth 0 -exec touch x ;",
        # sort can be told to run a program
        "sort --compress-program=sh -S 1K a.txt",
        "sort --comp=sh -S 1K a.txt",
    ],
)
@pytest.mark.parametrize("phase", [PHASE_CARD, PHASE_WORK])
def test_second_review_stays_closed_in_both_phases(
    worktree: Path, command: str, phase: str
) -> None:
    policy = _card_policy(cwd=worktree) if phase == PHASE_CARD else _work_policy(cwd=worktree)
    assert not _bash(command=command, policy=policy)


def test_any_content_read_of_a_folder_above_credentials_is_refused(
    worktree: Path, fake_home: Path
) -> None:
    card = _card_policy(cwd=worktree)
    for command in (
        "grep -d recurse aws ~",
        "grep --directories=recurse aws ~",
        f"diff -rN {fake_home}/.config /var/empty",
        "rtk grep oauth_token ~/.config",
        "grep oauth_token ~/.config",
        # the shell and Python expand these differently, so the folder they start in decides
        "cat ~/.np[^x]rc",
        "cat ~/.config/**/adc.json",
        "cat ~/*/credentials",
    ):
        assert not _bash(command=command, policy=card), command
    # Names only: listing a home folder shows no file's contents.
    assert _bash(command="ls ~", policy=card)
    assert _bash(command=f"find {fake_home} -name notes.txt", policy=card)


@pytest.mark.parametrize(
    "command",
    [
        "uv sync --python ./x.sh",
        "uv sync --directory /tmp/other",
        "uv sync --index-url http://example.invalid/simple",
        "go vet -vettool=./x.sh ./...",
        "go test -c -o /tmp/outside.bin ./...",
        "cargo test --target-dir /tmp/outside",
        "npm test --script-sh=/path/s.sh",
        "make test --fil /path/evil.mk",
        "make test --dir /tmp/other",
        "node --test /tmp/anywhere/evil.js",
        "uv run pytest ../../elsewhere/tests",
        "uv run pytest --rootdir=/tmp/other",
    ],
)
def test_test_commands_cannot_reach_outside_the_task(worktree: Path, command: str) -> None:
    assert not _bash(command=command, policy=_work_policy(cwd=worktree))


def test_git_writes_are_refused_in_the_results_folder(worktree: Path, tmp_path: Path) -> None:
    results = tmp_path / "docs" / "tasks" / "results" / "T1"
    results.mkdir(parents=True)
    policy = RunPolicy(
        task_id="T1", phase=PHASE_WORK, cwd=worktree, roots=(worktree, results), branch=BRANCH
    )
    for command in (
        f"cd {results} && git reset HEAD~1",
        f"cd {results} && git add -A && git commit -m results",
    ):
        assert not _bash(command=command, policy=policy), command
    assert _bash(command=f"cd {results} && echo done > note.md", policy=policy)
    no_branch = RunPolicy(task_id="T1", phase=PHASE_WORK, cwd=worktree, roots=(results,))
    assert not _bash(command="git commit -m x", policy=no_branch)


@pytest.mark.parametrize(
    "command",
    [
        "git reset origin/other -- .github/workflows/ci.yml",
        "git reset origin/other",
        "git reset a.py b.py",
        "git reset .github/workflows/ci.yml",
    ],
)
def test_reset_stays_on_the_runs_own_history(worktree: Path, command: str) -> None:
    assert not _bash(command=command, policy=_work_policy(cwd=worktree))


@pytest.mark.parametrize(
    "command",
    [
        "mkdir -p build && cd build && touch out.txt",
        "echo done >/dev/stderr",
        "sed -n '/def main/p' src/app.py",
        "sed -n '/start/,/end/p' src/app.py",
        "git checkout HEAD -- src/app.py",
        "git reset HEAD~1",
        "git reset --soft HEAD^",
        "git reset src",
        "uv run pytest -p no:cacheprovider -q tests/test_box.py",
        "uv run pytest -k 'box and not shelf' --maxfail=1",
        "uv sync",
        "go test -run TestBox -count=1 ./...",
        "jq '.a == 1' src/data.json",
        "test a == b",
    ],
)
def test_ordinary_work_wrongly_refused_before_now_passes(worktree: Path, command: str) -> None:
    assert _bash(command=command, policy=_work_policy(cwd=worktree))
