"""The pull request review queue: polling, the agent run, the store, and posting."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from spine.reviews.agent import AgentError, agent_command, anchor_comments, parse_agent_output
from spine.reviews.checkout import checkouts_root, commentable_lines
from spine.reviews.config import ReviewConfigError, parse_config
from spine.reviews.constants import (
    DECISION_APPROVED,
    DECISION_DISMISSED,
    EVENT_APPROVE,
    EVENT_COMMENT,
    INLINE_AGENT_NAME,
    NO_REVIEW_FOUND_MESSAGE,
    OUT_OF_DIFF_HEADING,
    OUTDATED_NEW_COMMIT,
    OUTDATED_REQUEST_CLEARED,
    SHORT_SHA_CHARS,
    STATE_DISMISSED,
    STATE_ERROR,
    STATE_POST_UNKNOWN,
    STATE_POSTED,
    STATE_QUEUED,
    STATE_READY,
)
from spine.reviews.model import PullRequest
from spine.reviews.post import PostRefused, post, review_payload
from spine.reviews.shell import CommandError
from spine.reviews.store import ReviewStore
from spine.reviews.tick import read_last_pass, run_pass, sync_requests

REPO = "acme/widgets"
HEAD = "a" * 40
NEWER_HEAD = "b" * 40
BASE = "c" * 40
MERGE_BASE = "d" * 40
DIFF = (
    "diff --git a/src/app.py b/src/app.py\n"
    + "--- a/src/app.py\n"
    + "+++ b/src/app.py\n"
    + "@@ -10,3 +10,4 @@ def handler():\n"
    + " a\n+b\n c\n d\n"
    + "@@ -40 +41 @@\n"
    + "-x\n+y\n"
)
FINDINGS = {
    "description_summary": "adds a cache",
    "risks": [
        {"id": "R1", "severity": "high", "intent_label": "unstated", "title": "stale read"},
        {"id": "R2", "severity": "low", "intent_label": "matches-intent", "title": "by design"},
        {"id": "R3", "severity": "med", "intent_label": "contradicts-intent", "title": "far"},
    ],
    "comments": [
        {"id": "C1", "risk_id": "R1", "path": "src/app.py", "line": 11, "body": "is this stale?"},
        {"id": "C2", "risk_id": "R2", "path": "src/app.py", "line": 12, "body": "settled"},
        {"id": "C3", "risk_id": "R3", "path": "src/other.py", "line": 5, "body": "outside"},
    ],
    "summary_comment": {"body": "one real risk."},
}
RUN_COST = 1.25
AGENT_PROMPT = "Attack the change."
POSTED_URL = "https://github.com/review/1"


@pytest.fixture(autouse=True)
def agent_file(tmp_path: Path) -> None:
    agents = tmp_path / ".claude" / "agents"
    agents.mkdir(parents=True)
    (agents / "impl-pressure-tester.md").write_text(
        "---\nname: impl-pressure-tester\ndescription: attacks diffs\nmodel: opus\n---\n"
        + AGENT_PROMPT
        + "\n",
        encoding="utf-8",
    )


def _agent_output(*, findings: dict[str, object] = FINDINGS, subtype: str = "success") -> str:
    answer = "Findings below.\n```json\n" + json.dumps(findings) + "\n```"
    return json.dumps(
        {"type": "result", "subtype": subtype, "is_error": False, "result": answer}
        | {"total_cost_usd": RUN_COST}
    )


def _config(*, tmp_path: Path, **overrides: object):
    raw = {"login": "reviewer", "repos": {REPO: str(tmp_path / "repo")}, "enabled_on": []}
    return parse_config(text=json.dumps(raw | overrides))


def _pull(*, head_sha: str = HEAD, number: int = 7) -> PullRequest:
    return PullRequest(
        repo=REPO, number=number, head_sha=head_sha, title="Add cache", author="dev", url="u"
    )


class FakeGitHub:
    """Answers the git, gh and agent commands a pass runs; records what was asked."""

    def __init__(self, *, pulls: list[PullRequest], agent_output: str = "") -> None:
        self.pulls = pulls
        self.agent_output = agent_output or _agent_output()
        self.is_agent_failing = False
        self.agent_crash: Exception | None = None
        self.post_failure: CommandError | None = None
        self.is_post_created_before_failure = False
        self.posted: list[dict[str, object]] = []
        self.github_reviews: list[dict[str, object]] = []
        self.search_extra: dict[str, object] = {}
        self.calls: list[list[str]] = []
        self.notified: list[str | None] = []

    def __call__(
        self,
        arguments: Sequence[str],
        *,
        timeout_seconds: int,
        cwd: Path | None = None,
        stdin_text: str | None = None,
    ) -> str:
        words = list(arguments)
        self.calls.append(words)
        if words[0] == "gh":
            return self._gh(words=words, stdin_text=stdin_text)
        if words[0] == "git":
            return self._git(words=words)
        if words[0] == "notify":
            self.notified.append(stdin_text)
            return ""
        if self.agent_crash is not None:
            raise self.agent_crash
        if self.is_agent_failing:
            raise CommandError("agent exited 1: budget")
        self.agent_cwd = cwd
        return self.agent_output

    def _gh(self, *, words: list[str], stdin_text: str | None) -> str:
        if "search/issues" in words:
            items = [
                {
                    "number": pull.number,
                    "title": pull.title,
                    "html_url": pull.url,
                    "user": {"login": pull.author},
                    "repository_url": f"https://api.github.com/repos/{pull.repo}",
                }
                for pull in self.pulls
            ]
            return json.dumps({"items": items} | self.search_extra)
        if words[2] == "-X" and words[3] == "POST":
            return self._post(payload=json.loads(stdin_text or "{}"))
        if "/reviews?" in words[2]:
            return json.dumps(self.github_reviews)
        number = int(words[2].rsplit("/", 1)[1])
        pull = next(pull for pull in self.pulls if pull.number == number)
        return json.dumps(
            {"head": {"sha": pull.head_sha}, "base": {"sha": BASE}, "body": "why", "title": "t"}
        )

    def _post(self, *, payload: dict[str, object]) -> str:
        if self.post_failure is None or self.is_post_created_before_failure:
            self.posted.append(payload)
            self.github_reviews.append(
                {
                    "user": {"login": "reviewer"},
                    "commit_id": payload["commit_id"],
                    "body": payload["body"],
                    "html_url": POSTED_URL,
                }
            )
        if self.post_failure is not None:
            raise self.post_failure
        return json.dumps({"html_url": POSTED_URL})

    def _git(self, *, words: list[str]) -> str:
        if "merge-base" in words:
            return MERGE_BASE + "\n"
        if "diff" in words:
            return DIFF
        if "worktree" in words and "add" in words:
            Path(words[-2]).mkdir(parents=True, exist_ok=True)
        return ""


@pytest.fixture
def store(tmp_path: Path) -> ReviewStore:
    return ReviewStore(db_path=tmp_path / "reviews.sqlite3")


def test_commentable_lines_cover_each_hunk_on_the_new_side() -> None:
    assert commentable_lines(diff=DIFF) == {"src/app.py": {10, 11, 12, 13, 41}}


def test_agent_output_drops_comments_on_settled_risks() -> None:
    result = parse_agent_output(output=_agent_output())
    assert [comment.risk_id for comment in result.comments] == ["R1", "R3"]
    assert result.summary_body == "one real risk."
    assert result.cost_usd == RUN_COST


def test_agent_output_without_a_json_block_is_an_error_that_keeps_the_cost() -> None:
    output = json.dumps(
        {"subtype": "success", "is_error": False, "result": "no block", "total_cost_usd": 2.0}
    )
    with pytest.raises(AgentError) as raised:
        parse_agent_output(output=output)
    assert raised.value.cost_usd == 2.0


def test_agent_stopping_early_is_an_error() -> None:
    with pytest.raises(AgentError, match="error_max_budget_usd"):
        parse_agent_output(output=_agent_output(subtype="error_max_budget_usd"))


def test_comments_off_the_diff_are_not_anchored() -> None:
    result = anchor_comments(
        result=parse_agent_output(output=_agent_output()), commentable=commentable_lines(diff=DIFF)
    )
    assert [comment.is_in_diff for comment in result.comments] == [True, False]


def test_config_needs_a_login() -> None:
    with pytest.raises(ReviewConfigError):
        parse_config(text=json.dumps({"repos": {}}))


def test_a_commit_is_queued_once(store: ReviewStore) -> None:
    sync_requests(store=store, pulls=[_pull()])
    sync_requests(store=store, pulls=[_pull()])
    assert [review.state for review in store.recent(limit=10)] == [STATE_QUEUED]


def test_a_new_commit_queues_a_run_and_drops_the_queued_old_one(store: ReviewStore) -> None:
    sync_requests(store=store, pulls=[_pull()])
    sync_requests(store=store, pulls=[_pull(head_sha=NEWER_HEAD)])
    by_sha = {review.head_sha: review for review in store.recent(limit=10)}
    assert by_sha[NEWER_HEAD].state == STATE_QUEUED
    assert by_sha[HEAD].state == STATE_DISMISSED
    assert by_sha[HEAD].outdated_reason == OUTDATED_NEW_COMMIT


def test_a_cleared_then_renewed_request_runs_again_on_the_same_commit(store: ReviewStore) -> None:
    sync_requests(store=store, pulls=[_pull()])
    first = store.claim_next()
    assert first is not None
    store.finish_error(review_id=first.review_id, error="boom")
    sync_requests(store=store, pulls=[])
    assert store.get(review_id=first.review_id).outdated_reason == OUTDATED_REQUEST_CLEARED
    sync_requests(store=store, pulls=[_pull()])
    attempts = sorted(review.attempt for review in store.recent(limit=10))
    assert attempts == [1, 2]


def test_a_pass_stores_drafts_and_removes_its_checkout(store: ReviewStore, tmp_path: Path) -> None:
    github = FakeGitHub(pulls=[_pull()])
    lines = run_pass(config=_config(tmp_path=tmp_path), store=store, run=github, home=tmp_path)
    review = store.recent(limit=1)[0]
    assert review.state == STATE_READY, lines
    assert review.base_sha == MERGE_BASE
    assert [(comment.path, comment.is_in_diff) for comment in review.comments] == [
        ("src/app.py", True),
        ("src/other.py", False),
    ]
    removed = [call for call in github.calls if "worktree" in call and "remove" in call]
    assert len(removed) == 1
    assert read_last_pass().is_ok


def test_a_failed_run_is_an_error_row_that_counts_against_the_cap(
    store: ReviewStore, tmp_path: Path
) -> None:
    github = FakeGitHub(pulls=[_pull()])
    github.is_agent_failing = True
    config = _config(tmp_path=tmp_path, run_budget_usd=4.0)
    run_pass(config=config, store=store, run=github, home=tmp_path)
    run_pass(config=config, store=store, run=github, home=tmp_path)
    reviews = store.recent(limit=10)
    assert [review.state for review in reviews] == [STATE_ERROR]
    assert reviews[0].cost_usd == 4.0
    assert "budget" in reviews[0].error


def test_the_daily_cap_leaves_runs_queued(store: ReviewStore, tmp_path: Path) -> None:
    github = FakeGitHub(pulls=[_pull(number=1), _pull(number=2)])
    config = _config(tmp_path=tmp_path, run_budget_usd=2.0, daily_cap_usd=3.0)
    lines = run_pass(config=config, store=store, run=github, home=tmp_path)
    states = sorted(review.state for review in store.recent(limit=10))
    assert states == [STATE_QUEUED, STATE_READY]
    assert any("daily cap" in line for line in lines)


def test_notify_gets_ready_and_failed_reviews_without_error_text(
    store: ReviewStore, tmp_path: Path
) -> None:
    github = FakeGitHub(pulls=[_pull(number=1)])
    config = _config(tmp_path=tmp_path, notify_command=["notify"])
    run_pass(config=config, store=store, run=github, home=tmp_path)
    github.pulls = [_pull(number=2)]
    github.is_agent_failing = True
    run_pass(config=config, store=store, run=github, home=tmp_path)
    assert len(github.notified) == 2
    assert github.notified[0].startswith(f"ready {REPO}#1 at ")
    assert github.notified[1] == f"error on {REPO}#2 at {HEAD[:SHORT_SHA_CHARS]}\n"


def test_notify_stays_quiet_when_nothing_new_finished(store: ReviewStore, tmp_path: Path) -> None:
    github = FakeGitHub(pulls=[])
    run_pass(
        config=_config(tmp_path=tmp_path, notify_command=["notify"]),
        store=store,
        run=github,
        home=tmp_path,
    )
    assert github.notified == []


def test_a_failed_search_is_recorded_and_raised(store: ReviewStore, tmp_path: Path) -> None:
    def refuse(arguments: Sequence[str], **_keywords: object) -> str:
        raise CommandError("gh: not logged in")

    with pytest.raises(CommandError):
        run_pass(config=_config(tmp_path=tmp_path), store=store, run=refuse, home=tmp_path)
    assert not read_last_pass().is_ok


def _ready_review(*, store: ReviewStore, tmp_path: Path) -> int:
    run_pass(
        config=_config(tmp_path=tmp_path),
        store=store,
        run=FakeGitHub(pulls=[_pull()]),
        home=tmp_path,
    )
    return store.recent(limit=1)[0].review_id


def test_the_payload_posts_approved_comments_and_folds_the_ones_off_the_diff(
    store: ReviewStore, tmp_path: Path
) -> None:
    review_id = _ready_review(store=store, tmp_path=tmp_path)
    for comment in store.get(review_id=review_id).comments:
        store.set_comment(comment_id=comment.comment_id, decision=DECISION_APPROVED, body=None)
    payload = review_payload(review=store.get(review_id=review_id), event=EVENT_COMMENT)
    assert payload["commit_id"] == HEAD
    assert payload["event"] == EVENT_COMMENT
    assert payload["comments"] == [
        {"path": "src/app.py", "line": 11, "side": "RIGHT", "body": "is this stale?"}
    ]
    assert OUT_OF_DIFF_HEADING in payload["body"]
    assert "`src/other.py:5`: outside" in payload["body"]


def test_dismissed_comments_are_left_out_and_an_empty_review_is_refused(
    store: ReviewStore, tmp_path: Path
) -> None:
    review_id = _ready_review(store=store, tmp_path=tmp_path)
    store.set_summary(review_id=review_id, body="")
    for comment in store.get(review_id=review_id).comments:
        store.set_comment(comment_id=comment.comment_id, decision=DECISION_DISMISSED, body=None)
    with pytest.raises(PostRefused):
        review_payload(review=store.get(review_id=review_id), event=EVENT_COMMENT)


def test_a_review_posts_once(store: ReviewStore, tmp_path: Path) -> None:
    review_id = _ready_review(store=store, tmp_path=tmp_path)
    github = FakeGitHub(pulls=[_pull()])
    config = _config(tmp_path=tmp_path)
    posted = post(review_id=review_id, event=EVENT_COMMENT, store=store, config=config, run=github)
    assert posted.url == "https://github.com/review/1"
    with pytest.raises(PostRefused):
        post(review_id=review_id, event=EVENT_COMMENT, store=store, config=config, run=github)
    assert len(github.posted) == 1
    assert store.get(review_id=review_id).state == STATE_POSTED


def test_a_failed_post_goes_back_to_ready_with_the_error(
    store: ReviewStore, tmp_path: Path
) -> None:
    review_id = _ready_review(store=store, tmp_path=tmp_path)

    def refuse(arguments: Sequence[str], **_keywords: object) -> str:
        raise CommandError("gh: Unprocessable Entity (HTTP 422): line not in diff")

    with pytest.raises(PostRefused):
        post(
            review_id=review_id,
            event=EVENT_COMMENT,
            store=store,
            config=_config(tmp_path=tmp_path),
            run=refuse,
        )
    review = store.get(review_id=review_id)
    assert review.state == STATE_READY
    assert "422" in review.error


def test_edits_stop_once_a_review_is_posted(store: ReviewStore, tmp_path: Path) -> None:
    review_id = _ready_review(store=store, tmp_path=tmp_path)
    post(
        review_id=review_id,
        event=EVENT_COMMENT,
        store=store,
        config=_config(tmp_path=tmp_path),
        run=FakeGitHub(pulls=[_pull()]),
    )
    comment = store.get(review_id=review_id).comments[0]
    assert not store.set_comment(comment_id=comment.comment_id, decision=None, body="late")
    assert not store.set_summary(review_id=review_id, body="late")


def test_an_unknown_event_is_refused_before_anything_changes(
    store: ReviewStore, tmp_path: Path
) -> None:
    review_id = _ready_review(store=store, tmp_path=tmp_path)
    with pytest.raises(PostRefused):
        post(
            review_id=review_id,
            event="MERGE",
            store=store,
            config=_config(tmp_path=tmp_path),
            run=FakeGitHub(pulls=[_pull()]),
        )
    assert store.get(review_id=review_id).state == STATE_READY


def test_the_agent_runs_restricted_with_its_definition_inline(tmp_path: Path) -> None:
    inputs = tmp_path / "inputs"
    command = agent_command(config=_config(tmp_path=tmp_path), home=tmp_path, inputs=inputs)
    assert "--restricted" in command
    assert command[command.index("--tools") + 1] == "Read,Grep,Glob"
    assert command[command.index("--permission-mode") + 1] == "dontAsk"
    assert command[command.index("--agent") + 1] == INLINE_AGENT_NAME
    assert command[command.index("--add-dir") + 1] == str(inputs)
    definition = json.loads(command[command.index("--agents") + 1])[INLINE_AGENT_NAME]
    assert definition == {"description": "attacks diffs", "prompt": AGENT_PROMPT, "model": "opus"}
    assert not any("Bash" in word or "allowedTools" in word for word in command)


def test_agent_inputs_are_written_beside_the_checkout_not_inside_it(
    store: ReviewStore, tmp_path: Path
) -> None:
    github = FakeGitHub(pulls=[_pull()])
    run_pass(config=_config(tmp_path=tmp_path), store=store, run=github, home=tmp_path)
    assert github.agent_cwd.parent == checkouts_root()
    assert not (github.agent_cwd / "pr.diff").exists()
    assert not list(checkouts_root().glob("*-inputs"))


def test_an_unexpected_failure_is_stored_with_its_real_message(
    store: ReviewStore, tmp_path: Path
) -> None:
    github = FakeGitHub(pulls=[_pull()])
    github.agent_crash = UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
    config = _config(tmp_path=tmp_path, run_budget_usd=4.0)
    run_pass(config=config, store=store, run=github, home=tmp_path)
    review = store.recent(limit=1)[0]
    assert review.state == STATE_ERROR
    assert "UnicodeDecodeError" in review.error
    assert review.cost_usd == 4.0


def test_an_abandoned_run_is_charged_the_full_budget(store: ReviewStore, tmp_path: Path) -> None:
    store.queue(pull_request=_pull())
    store.claim_next()
    config = _config(tmp_path=tmp_path, run_budget_usd=4.0)
    run_pass(config=config, store=store, run=FakeGitHub(pulls=[]), home=tmp_path)
    review = store.recent(limit=1)[0]
    assert (review.state, review.cost_usd) == (STATE_ERROR, 4.0)


def test_an_incomplete_search_is_an_error_not_cleared_requests(
    store: ReviewStore, tmp_path: Path
) -> None:
    sync_requests(store=store, pulls=[_pull()])
    github = FakeGitHub(pulls=[])
    github.search_extra = {"incomplete_results": True}
    with pytest.raises(CommandError):
        run_pass(config=_config(tmp_path=tmp_path), store=store, run=github, home=tmp_path)
    assert store.recent(limit=1)[0].outdated_reason == ""


def test_the_daily_cap_reason_reaches_the_dashboard(store: ReviewStore, tmp_path: Path) -> None:
    github = FakeGitHub(pulls=[_pull(number=1), _pull(number=2)])
    config = _config(tmp_path=tmp_path, run_budget_usd=2.0, daily_cap_usd=3.0)
    run_pass(config=config, store=store, run=github, home=tmp_path)
    assert "daily cap" in read_last_pass().message


def test_a_post_that_timed_out_after_github_took_it_is_recorded_as_posted(
    store: ReviewStore, tmp_path: Path
) -> None:
    review_id = _ready_review(store=store, tmp_path=tmp_path)
    github = FakeGitHub(pulls=[_pull()])
    github.post_failure = CommandError("`gh` ran past 60s")
    github.is_post_created_before_failure = True
    config = _config(tmp_path=tmp_path)
    with pytest.raises(CommandError):
        post(review_id=review_id, event=EVENT_COMMENT, store=store, config=config, run=github)
    review = store.get(review_id=review_id)
    assert (review.state, review.posted_url) == (STATE_POSTED, POSTED_URL)
    with pytest.raises(PostRefused):
        post(review_id=review_id, event=EVENT_COMMENT, store=store, config=config, run=github)
    assert len(github.posted) == 1


def test_a_post_that_never_reached_github_is_ready_again(
    store: ReviewStore, tmp_path: Path
) -> None:
    review_id = _ready_review(store=store, tmp_path=tmp_path)
    github = FakeGitHub(pulls=[_pull()])
    github.post_failure = CommandError("connection reset")
    with pytest.raises(CommandError):
        post(
            review_id=review_id,
            event=EVENT_COMMENT,
            store=store,
            config=_config(tmp_path=tmp_path),
            run=github,
        )
    review = store.get(review_id=review_id)
    assert (review.state, review.error) == (STATE_READY, NO_REVIEW_FOUND_MESSAGE)


def test_a_post_stays_unknown_while_github_cannot_be_asked(
    store: ReviewStore, tmp_path: Path
) -> None:
    review_id = _ready_review(store=store, tmp_path=tmp_path)

    def down(arguments: Sequence[str], **_keywords: object) -> str:
        raise CommandError("could not resolve host")

    with pytest.raises(CommandError):
        post(
            review_id=review_id,
            event=EVENT_COMMENT,
            store=store,
            config=_config(tmp_path=tmp_path),
            run=down,
        )
    assert store.get(review_id=review_id).state == STATE_POST_UNKNOWN


def test_approve_may_have_an_empty_body(store: ReviewStore, tmp_path: Path) -> None:
    review_id = _ready_review(store=store, tmp_path=tmp_path)
    store.set_summary(review_id=review_id, body="")
    payload = review_payload(review=store.get(review_id=review_id), event=EVENT_APPROVE)
    assert payload["event"] == EVENT_APPROVE


def test_comment_needs_a_body_even_with_inline_comments(store: ReviewStore, tmp_path: Path) -> None:
    review_id = _ready_review(store=store, tmp_path=tmp_path)
    store.set_summary(review_id=review_id, body="")
    comment = store.get(review_id=review_id).comments[0]
    store.set_comment(comment_id=comment.comment_id, decision=DECISION_APPROVED, body=None)
    with pytest.raises(PostRefused):
        review_payload(review=store.get(review_id=review_id), event=EVENT_COMMENT)
