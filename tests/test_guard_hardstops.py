"""The guard under full trust: everything is allowed except the hard stops."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from spine.guard.hardstops import (
    TRUST_FULL,
    HardStops,
    RepoRule,
    statement_timeout_ms,
)
from spine.guard.worker import (
    GUARD_LOG_ENV_VAR,
    PHASE_WORK,
    POLICY_ENV_VAR,
    RunPolicy,
    decide,
    decide_from_hook,
    hard_stops_logged,
    parse_policy,
)

FEATURE = "task/t1-move-the-box"
CHAT_SEND = "mcp__chat__send_message"
FLAG_UPDATE = "mcp__flags__update_gate"
TRACKER_WRITE = "mcp__tracker__save_issue"
PROD_HOST = "db.prod.example.test"
PROD_SQL_TOOL = "mcp__warehouse__run_query"
HARD_STOPS = HardStops(
    tools=("mcp__chat__send_*", "mcp__flags__update_*"),
    bash=(r"\bshipit\s+release\b",),
    prod_db_hosts=(PROD_HOST,),
    prod_db_tools=(PROD_SQL_TOOL,),
)


@pytest.fixture
def repos(tmp_path: Path) -> dict[str, Path]:
    folders = {name: tmp_path / name for name in ("own", "company", "trunk", "elsewhere")}
    for folder in folders.values():
        folder.mkdir()
    return folders


def _policy(*, repos: dict[str, Path], protected: tuple[str, ...] = ()) -> RunPolicy:
    return RunPolicy(
        task_id="T1",
        phase=PHASE_WORK,
        cwd=repos["company"],
        trust=TRUST_FULL,
        repos=(
            RepoRule(path=repos["own"], base="main", own=True),
            RepoRule(path=repos["company"], base="main", own=False),
            RepoRule(path=repos["trunk"], base="trunk", own=False),
        ),
        hard_stops=HARD_STOPS,
        protected=protected,
    )


def _allowed(
    *,
    repos: dict[str, Path],
    tool: str = "Bash",
    command: str = "",
    where: str = "company",
    branch: str = FEATURE,
    tool_input: dict[str, object] | None = None,
    protected: tuple[str, ...] = (),
) -> bool:
    verdict = decide(
        tool_name=tool,
        tool_input=tool_input if tool_input is not None else {"command": command},
        policy=_policy(repos=repos, protected=protected),
        cwd=repos[where],
        branch_of=lambda _cwd: branch,
        find_repo=lambda cwd: cwd.resolve(),
    )
    if not verdict.allowed:
        assert verdict.is_hard_stop and "Hard stop" in verdict.reason
    return verdict.allowed


# --- merging and pushing ------------------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        "gh pr create --draft --title 'Move the box' --body-file body.md",
        "gh pr create --title 'Move the box' --fill",
        "gh pr ready 12",
        "gh pr view 12",
        "git push -u origin " + FEATURE,
        "git push origin HEAD",
        "git push",
        "git push origin " + FEATURE + " 2>&1 | tail -5",
        "git push --force-with-lease origin " + FEATURE,
        "git commit -m 'note: never git push to main by hand'",
        "gh issue comment 4 --body-file note.md",
        "gh issue create --title 'Box is heavy' --body-file note.md",
    ],
)
def test_a_company_repo_allows_a_feature_push_and_a_draft_pull_request(
    repos: dict[str, Path], command: str
) -> None:
    assert _allowed(repos=repos, command=command)


@pytest.mark.parametrize(
    "command",
    [
        "gh pr merge 12 --squash",
        "gh pr merge --auto --squash 12",
        "gh -R acme/widgets pr merge 12",
        "gh api -X PUT repos/acme/widgets/pulls/12/merge",
        "gh api graphql -f query='mutation { enablePullRequestAutoMerge(input: {}) { x } }'",
        "git push origin main",
        "git push origin HEAD:main",
        "git push origin +" + FEATURE + ":refs/heads/main",
        "git push origin :main",
        "git push --all origin",
        "git push origin 'refs/heads/*:refs/heads/*'",
        "rtk git push origin main",
        "GIT_TRACE=1 git push origin main",
        "echo start && git push origin main",
        'bash -c "git push origin main"',
        "echo $(git push origin main)",
        "git -c push.default=current push origin main",
    ],
)
def test_a_company_repo_refuses_a_merge_or_a_push_to_its_base(
    repos: dict[str, Path], command: str
) -> None:
    assert not _allowed(repos=repos, command=command)


def test_a_bare_push_from_the_base_branch_is_refused(repos: dict[str, Path]) -> None:
    assert not _allowed(repos=repos, command="git push", branch="main")
    assert not _allowed(repos=repos, command="git push origin HEAD", branch="main")


def test_a_repo_whose_base_is_not_main_protects_that_branch(repos: dict[str, Path]) -> None:
    assert not _allowed(repos=repos, command="git push origin trunk", where="trunk")
    assert _allowed(repos=repos, command="git push origin " + FEATURE, where="trunk")


@pytest.mark.parametrize(
    "command",
    [
        "git push origin main",
        "git push",
        "gh pr merge 12 --squash",
        "gh pr merge 12 --auto",
        "gh pr comment 12 --body-file note.md",
    ],
)
def test_the_owners_own_repo_may_push_main_and_merge(repos: dict[str, Path], command: str) -> None:
    assert _allowed(repos=repos, command=command, where="own", branch="main")


def test_a_merge_naming_another_repo_is_refused_even_from_an_own_repo(
    repos: dict[str, Path],
) -> None:
    assert not _allowed(repos=repos, command="gh pr merge 12 --repo acme/widgets", where="own")


def test_moving_into_a_company_repo_on_the_same_line_counts(repos: dict[str, Path]) -> None:
    company = repos["company"]
    assert not _allowed(repos=repos, command=f"cd {company} && git push origin main", where="own")
    assert not _allowed(repos=repos, command=f"git -C {company} push origin main", where="own")


def test_an_unknown_repo_is_treated_as_not_the_owners(repos: dict[str, Path]) -> None:
    assert not _allowed(repos=repos, command="git push origin main", where="elsewhere")
    assert _allowed(repos=repos, command="git push origin " + FEATURE, where="elsewhere")


# --- deploys, posting, gates ----------------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        "kubectl apply -f service.yaml",
        "kubectl -n web rollout restart deploy/api",
        "helm upgrade api ./chart",
        "terraform apply -auto-approve",
        "npx cdk deploy ApiStack",
        "npm publish",
        "docker push registry.example.test/api:1",
        "gh workflow run deploy.yml",
        "gh release create v1.2.0",
        "shipit release api",
    ],
)
def test_a_deploy_is_refused(repos: dict[str, Path], command: str) -> None:
    assert not _allowed(repos=repos, command=command)


@pytest.mark.parametrize(
    "command",
    [
        "kubectl get pods",
        "terraform plan",
        "helm template ./chart",
        "npm test",
        "uv run pytest -q",
        "docker build -t api .",
        "curl -s https://example.test/health",
    ],
)
def test_look_alikes_of_a_deploy_are_allowed(repos: dict[str, Path], command: str) -> None:
    assert _allowed(repos=repos, command=command)


@pytest.mark.parametrize(
    "command",
    [
        "gh pr comment 12 --body-file note.md",
        "gh pr review 12 --approve",
        "mail -s hello someone@example.test",
        "echo hi | sendmail someone@example.test",
        "curl -X POST https://hooks.slack.com/services/T/B/x -d @msg.json",
    ],
)
def test_posting_to_other_people_is_refused(repos: dict[str, Path], command: str) -> None:
    assert not _allowed(repos=repos, command=command)


def test_settings_tools_are_hard_stops_and_the_issue_tracker_is_not(
    repos: dict[str, Path],
) -> None:
    assert not _allowed(repos=repos, tool=CHAT_SEND, tool_input={"text": "hi"})
    assert not _allowed(repos=repos, tool=FLAG_UPDATE, tool_input={"id": "new_checkout"})
    assert _allowed(repos=repos, tool=TRACKER_WRITE, tool_input={"title": "Box is heavy"})
    assert _allowed(repos=repos, tool="mcp__chat__read_thread", tool_input={})
    assert _allowed(repos=repos, tool="WebFetch", tool_input={"url": "https://example.test"})


# --- production data ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("command", "is_allowed"),
    [
        (f"psql -h {PROD_HOST} -c 'select count(*) from boxes'", False),
        (f"psql -h {PROD_HOST} -c 'SET statement_timeout = 300000; select 1'", True),
        (f"psql -h {PROD_HOST} -c \"SET statement_timeout TO '2min'; select 1\"", True),
        (f"PGOPTIONS='-c statement_timeout=5min' psql -h {PROD_HOST} -c 'select 1'", True),
        (f"psql -h {PROD_HOST} -c 'SET statement_timeout = 600000; select 1'", False),
        (f"psql -h {PROD_HOST} -c 'SET statement_timeout = 0; select 1'", False),
        (
            f"psql -h {PROD_HOST} -c 'SET statement_timeout = 1000; "
            + "UPDATE boxes SET shelf = 2'",
            False,
        ),
        (
            f"psql -h {PROD_HOST} -c 'SET statement_timeout = 1000; "
            + "select updated_at, deleted_at from boxes'",
            True,
        ),
        ("psql -h localhost -c 'select 1'", True),
    ],
)
def test_a_production_query_needs_a_timeout_and_may_only_read(
    repos: dict[str, Path], command: str, is_allowed: bool
) -> None:
    assert _allowed(repos=repos, command=command) is is_allowed


def test_a_production_query_tool_is_checked_by_its_sql(repos: dict[str, Path]) -> None:
    without = {"sql": "select 1"}
    timed = {"sql": "select 1", "session": {"statement_timeout_in_seconds": "60"}}
    writes = {"sql": "SET statement_timeout = 1000; DELETE FROM boxes"}
    assert not _allowed(repos=repos, tool=PROD_SQL_TOOL, tool_input=without)
    assert _allowed(repos=repos, tool=PROD_SQL_TOOL, tool_input=timed)
    assert not _allowed(repos=repos, tool=PROD_SQL_TOOL, tool_input=writes)


def test_statement_timeout_units() -> None:
    assert statement_timeout_ms(text="SET statement_timeout = 300000") == 300_000
    assert statement_timeout_ms(text="statement_timeout='5min'") == 300_000
    assert statement_timeout_ms(text="STATEMENT_TIMEOUT_IN_SECONDS = 30") == 30_000
    assert statement_timeout_ms(text="select 1") is None


# --- the guard's own wiring and agents ------------------------------------------------------


def test_the_files_that_decide_what_the_guard_allows_stay_closed(
    repos: dict[str, Path], tmp_path: Path
) -> None:
    run_folder = tmp_path / "taskrun" / "T1"
    protected = (str(run_folder),)
    policy_file = {"file_path": str(run_folder / "policy.json")}
    settings_file = {"file_path": str(repos["company"] / ".claude" / "settings.json")}
    source_file = {"file_path": str(repos["company"] / "src" / "app.py")}
    assert not _allowed(repos=repos, tool="Write", tool_input=policy_file, protected=protected)
    assert not _allowed(repos=repos, tool="Edit", tool_input=settings_file, protected=protected)
    assert _allowed(repos=repos, tool="Edit", tool_input=source_file, protected=protected)
    assert not _allowed(
        repos=repos, command=f"echo '{{}}' > {run_folder}/policy.json", protected=protected
    )
    assert not _allowed(repos=repos, command="rm .claude/settings.local.json")


def test_only_a_remote_agent_is_refused(repos: dict[str, Path]) -> None:
    assert not _allowed(repos=repos, tool="Agent", tool_input={"isolation": "remote"})
    assert _allowed(repos=repos, tool="Agent", tool_input={"isolation": "worktree"})
    assert _allowed(repos=repos, tool="Agent", tool_input={"prompt": "look around"})


def test_the_locked_guard_is_unchanged(repos: dict[str, Path]) -> None:
    locked = RunPolicy(task_id="T1", phase=PHASE_WORK, cwd=repos["company"])
    verdict = decide(
        tool_name="Bash",
        tool_input={"command": "curl -s https://example.test"},
        policy=locked,
        branch_of=lambda _cwd: FEATURE,
    )
    assert not verdict.allowed and not verdict.is_hard_stop


# --- policy file and log --------------------------------------------------------------------


def test_the_policy_round_trips_and_a_hard_stop_is_logged(
    repos: dict[str, Path], tmp_path: Path
) -> None:
    policy = _policy(repos=repos, protected=("/tmp/run",))
    assert parse_policy(text=policy.as_json()) == policy
    policy_path, log_path = tmp_path / "policy.json", tmp_path / "guard.log"
    policy_path.write_text(policy.as_json(), encoding="utf-8")
    environ = {POLICY_ENV_VAR: str(policy_path), GUARD_LOG_ENV_VAR: str(log_path)}
    for command in ("kubectl apply -f a.yaml", "kubectl apply -f a.yaml", "ls"):
        payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(tmp_path)}
        decide_from_hook(payload_text=json.dumps(payload), environ=environ)
    assert hard_stops_logged(log_path=log_path) == ["deploy or publish anything"]
    assert "allow\tBash" in log_path.read_text(encoding="utf-8")


def test_a_policy_with_an_unknown_trust_level_is_refused(tmp_path: Path) -> None:
    raw = json.loads(RunPolicy(task_id="T1", phase=PHASE_WORK, cwd=tmp_path).as_json())
    raw["trust"] = "everything"
    policy_path = tmp_path / "policy.json"
    policy_path.write_text(json.dumps(raw), encoding="utf-8")
    verdict = decide_from_hook(
        payload_text=json.dumps({"tool_name": "Read", "tool_input": {}}),
        environ={POLICY_ENV_VAR: str(policy_path)},
    )
    assert not verdict.allowed and "trust" in verdict.reason


# --- what a review found: ordinary work that must pass, accidents that must not ---------------


@pytest.mark.parametrize(
    "command",
    [
        'git commit -m "chore: bump chart; helm upgrade now waits"',
        'gh pr create --draft --title t --body "Test plan: ran cdk deploy against staging"',
        'grep -rn "kubectl apply" docs/',
        'rg "terraform apply" .',
        "kubectl rollout status deploy/api",
        "kubectl rollout history deploy/api",
        "kubectl auth can-i create pods",
        "aws deploy list-deployments",
        "aws deploy get-deployment --deployment-id d-1",
        "uv run pytest -k publish",
        "npm test -- publish",
        "uv run spine guard publish --session s",
        "uv publish --dry-run",
        "kubectl apply --dry-run=client -f service.yaml",
        "cat ~/.claude/settings.json",
        "jq . .claude/settings.json",
        'git commit -m "ignore .claude/settings.local.json"',
        "git branch --show-current && git push",
    ],
)
def test_ordinary_work_that_mentions_a_hard_stop_passes(
    repos: dict[str, Path], command: str
) -> None:
    assert _allowed(repos=repos, command=command)


def test_a_tags_only_push_from_the_base_branch_passes(repos: dict[str, Path]) -> None:
    assert _allowed(repos=repos, command="git push origin --tags", branch="main")


@pytest.mark.parametrize(
    "command",
    [
        "git checkout main && git merge " + FEATURE + " && git push",
        "git switch main && git push origin HEAD",
        "git push origin $(git branch --show-current)",
        'git push origin "$(git rev-parse --abbrev-ref HEAD)"',
        'git push origin "$BRANCH"',
        "for b in main; do git push origin $b; done",
        "timeout 120 git push origin main",
        "timeout 30 gh pr merge 5",
        "nice -n 5 git push origin main",
        "command -p git push origin main",
        "sudo -u me git push origin main",
        "env -u FOO git push origin main",
        "echo main | xargs git push origin",
        "gh api repos/o/r/pulls/5/comments/99/replies -f body=done",
        "gh api -X POST repos/o/r/pulls/5/comments",
        "gh api repos/o/r/pulls/5/reviews -f event=APPROVE",
        "npx cdk deploy ApiStack",
        "pnpm exec cdk deploy ApiStack",
        "make deploy",
        "just release-prod",
        "npm run deploy:staging",
        "curl -X POST https://slack.com/api/chat.postMessage -d @msg.json",
    ],
)
def test_accidents_the_review_found_are_stopped(repos: dict[str, Path], command: str) -> None:
    assert not _allowed(repos=repos, command=command, branch="main")


def test_a_branch_worked_out_by_the_shell_is_not_trusted_even_on_a_feature_branch(
    repos: dict[str, Path],
) -> None:
    assert not _allowed(repos=repos, command="git push origin $(git branch --show-current)")
    assert _allowed(repos=repos, command="git push origin @")
    assert not _allowed(repos=repos, command="git push origin @", branch="main")


@pytest.mark.parametrize(
    "command",
    [
        "gh pr merge https://github.com/acme/widgets/pull/5 --squash",
        "gh pr comment https://github.com/acme/widgets/pull/5 -b hi",
        "GH_REPO=acme/widgets gh pr merge 5",
        "(cd {own}) && git push origin main",
        "pushd {own} && popd && git push origin main",
    ],
)
def test_naming_another_repo_from_an_own_repo_is_stopped(
    repos: dict[str, Path], command: str
) -> None:
    assert not _allowed(repos=repos, command=command.format(own=repos["own"]), where="own")


@pytest.mark.parametrize(
    "sql",
    [
        "select pg_terminate_backend(123)",
        "create unique index boxes_shelf on boxes (shelf)",
        "create or replace function f() returns int as 1 language sql",
        "drop function f",
        "alter sequence boxes_id_seq restart",
        "update boxes as b set shelf = 2",
        "call tidy_boxes()",
        "select * from boxes for update",
    ],
)
def test_more_production_writes_are_stopped(repos: dict[str, Path], sql: str) -> None:
    command = f"psql -h {PROD_HOST} -c 'SET statement_timeout = 1000; {sql}'"
    assert not _allowed(repos=repos, command=command)


def test_a_card_run_may_write_in_the_run_folder_but_not_its_policy(
    repos: dict[str, Path], tmp_path: Path
) -> None:
    folder = tmp_path / "taskrun" / "T1"
    protected = (str(folder / "policy.json"), str(folder / "guard.log"))
    notes = {"file_path": str(folder / "card" / "notes.md")}
    policy_file = {"file_path": str(folder / "policy.json")}
    assert _allowed(repos=repos, tool="Write", tool_input=notes, protected=protected)
    assert not _allowed(repos=repos, tool="Write", tool_input=policy_file, protected=protected)
