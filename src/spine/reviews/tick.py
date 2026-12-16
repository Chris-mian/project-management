"""One pass: find direct review requests, queue new commits, run what is queued."""

from __future__ import annotations

import fcntl
import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from ..paths import spine_home
from ..todo.dates import now_iso
from .agent import AgentError, anchor_comments, build_prompt, run_agent
from .checkout import commentable_lines, diff_text, review_checkout, write_agent_inputs
from .config import ReviewConfig
from .constants import (
    LOCK_FILE_NAME,
    NOTIFY_TIMEOUT_SECONDS,
    OUTDATED_NEW_COMMIT,
    OUTDATED_REQUEST_CLEARED,
    SHORT_SHA_CHARS,
    STATE_DIR_NAME,
)
from .github import pull_details, requested_pull_requests
from .model import AgentResult, PullRequest, Review
from .post import reconcile_unknown_posts
from .shell import CommandError, CommandRunner
from .store import ReviewStore

LAST_PASS_FILE_NAME = "last-pass.json"


@dataclass(frozen=True)
class LastPass:
    """When the last pass ran and whether it could reach GitHub."""

    finished_at: str
    is_ok: bool
    message: str


def state_dir() -> Path:
    return spine_home() / STATE_DIR_NAME


def _write_last_pass(*, is_ok: bool, message: str) -> None:
    state_dir().mkdir(parents=True, exist_ok=True)
    (state_dir() / LAST_PASS_FILE_NAME).write_text(
        json.dumps({"finished_at": now_iso(), "is_ok": is_ok, "message": message}),
        encoding="utf-8",
    )


def read_last_pass() -> LastPass | None:
    source = state_dir() / LAST_PASS_FILE_NAME
    try:
        raw = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return LastPass(
        finished_at=str(raw.get("finished_at", "")),
        is_ok=raw.get("is_ok") is True,
        message=str(raw.get("message", "")),
    )


@contextmanager
def pass_lock() -> Iterator[bool]:
    """Yields True while this process holds the pass lock, False when another pass has it."""
    state_dir().mkdir(parents=True, exist_ok=True)
    with open(state_dir() / LOCK_FILE_NAME, "w", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def sync_requests(*, store: ReviewStore, pulls: list[PullRequest]) -> list[str]:
    """Queue a run for each new commit or re-request; label rows the requests left behind."""
    lines = []
    live = {pull.key for pull in pulls}
    for pull in pulls:
        store.outdate_other_commits(pull_request=pull, reason=OUTDATED_NEW_COMMIT)
        is_rerequest = store.was_requested(key=pull.key) is False
        if is_rerequest or not store.has_run_on(pull_request=pull):
            store.queue(pull_request=pull)
            lines.append(f"queued {pull.repo}#{pull.number} at {pull.head_sha[:8]}")
    for key in store.requested_keys() - live:
        store.outdate_pull_request(key=key, reason=OUTDATED_REQUEST_CLEARED)
        lines.append(f"request cleared on {key[0]}#{key[1]}")
    store.record_requests(live=live)
    return lines


def start_of_today() -> str:
    return datetime.now(tz=UTC).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()


def _draft(
    *, review: Review, config: ReviewConfig, run: CommandRunner, home: Path, repo_path: Path
) -> tuple[str, AgentResult]:
    """Check out the head commit, run the agent there, and anchor its comments to the diff."""
    details = pull_details(
        run=run, gh_binary=config.gh_binary, repo=review.repo, number=review.number
    )
    with review_checkout(
        run=run,
        repo_path=repo_path,
        number=review.number,
        head_sha=review.head_sha,
        base_sha=details.base_sha,
        name=f"review-{review.review_id}",
    ) as checkout:
        diff = diff_text(run=run, checkout=checkout)
        write_agent_inputs(run=run, checkout=checkout, diff=diff)
        prompt = build_prompt(
            pull_request=_pull_of(review=review),
            merge_base=checkout.merge_base,
            description=details.body,
            inputs=checkout.inputs_path,
        )
        result = run_agent(
            run=run,
            config=config,
            prompt=prompt,
            cwd=checkout.path,
            home=home,
            inputs=checkout.inputs_path,
        )
    commentable = commentable_lines(diff=diff)
    return checkout.merge_base, anchor_comments(result=result, commentable=commentable)


def _review_one(
    *, review: Review, config: ReviewConfig, store: ReviewStore, run: CommandRunner, home: Path
) -> str:
    """Run the agent on one claimed row and store its drafts or its error."""
    label = f"{review.repo}#{review.number} at {review.head_sha[:SHORT_SHA_CHARS]}"
    repo_path = config.checkout_for(repo=review.repo)
    if repo_path is None:
        store.finish_error(review_id=review.review_id, error=f"no checkout set for {review.repo}")
        return f"error on {label}: no checkout set"
    try:
        merge_base, result = _draft(
            review=review, config=config, run=run, home=home, repo_path=repo_path
        )
    except AgentError as failure:
        cost = config.run_budget_usd if failure.cost_usd is None else failure.cost_usd
        store.finish_error(review_id=review.review_id, error=str(failure), cost_usd=cost)
        return f"error on {label}: {failure}"
    except Exception as failure:  # noqa: BLE001
        store.finish_error(
            review_id=review.review_id,
            error=f"{type(failure).__name__}: {failure}",
            cost_usd=config.run_budget_usd,
        )
        return f"error on {label}: {failure}"
    store.finish_ready(review_id=review.review_id, base_sha=merge_base, result=result)
    return f"ready {label}: {len(result.comments)} draft comments, ${result.cost_usd:.2f}"


def _pull_of(*, review: Review) -> PullRequest:
    return PullRequest(
        repo=review.repo,
        number=review.number,
        head_sha=review.head_sha,
        title=review.title,
        author=review.author,
        url=review.url,
    )


def run_queued(
    *, config: ReviewConfig, store: ReviewStore, run: CommandRunner, home: Path
) -> list[str]:
    """Run queued rows oldest first, stopping at the per-pass count or the daily spend cap."""
    lines = []
    for _ in range(config.max_runs_per_tick):
        spent = store.spent_since(since_iso=start_of_today())
        if spent + config.run_budget_usd > config.daily_cap_usd:
            if store.has_queued():
                lines.append(
                    f"daily cap reached: ${spent:.2f} of ${config.daily_cap_usd:.2f} spent today"
                    + "; queued reviews wait for tomorrow (UTC)"
                )
            break
        review = store.claim_next()
        if review is None:
            break
        lines.append(_review_one(review=review, config=config, store=store, run=run, home=home))
    return lines


def notify_lines(*, ran: list[str]) -> list[str]:
    """What the notify command is told: drafts ready, runs failed, cap reached.

    An error line is cut to its label, because the error text can carry what the agent or the
    pull request wrote.
    """
    lines = []
    for line in ran:
        if line.startswith(("ready ", "daily cap")):
            lines.append(line)
        elif line.startswith("error on "):
            lines.append(line.split(":", 1)[0])
    return lines


def _notify(*, config: ReviewConfig, run: CommandRunner, ran: list[str]) -> list[str]:
    """Run the configured notify command once, with this pass's news on standard input."""
    lines = notify_lines(ran=ran)
    if not config.notify_command or not any(not line.startswith("daily cap") for line in lines):
        return []
    try:
        run(
            list(config.notify_command),
            timeout_seconds=NOTIFY_TIMEOUT_SECONDS,
            stdin_text="\n".join(lines) + "\n",
        )
    except CommandError as failure:
        return [f"notify failed: {failure}"]
    return ["notified"]


def _list_requests(*, config: ReviewConfig, run: CommandRunner) -> list[PullRequest]:
    try:
        return requested_pull_requests(run=run, gh_binary=config.gh_binary, login=config.login)
    except (CommandError, KeyError, TypeError, ValueError) as failure:
        _write_last_pass(is_ok=False, message=f"could not list review requests: {failure}")
        raise CommandError(f"could not list review requests: {failure}") from failure


def run_pass(
    *, config: ReviewConfig, store: ReviewStore, run: CommandRunner, home: Path
) -> list[str]:
    """One whole pass under the lock. Records the outcome for the dashboard."""
    with pass_lock() as is_held:
        if not is_held:
            return ["another pass is running"]
        abandoned = store.fail_abandoned_runs(cost_usd=config.run_budget_usd)
        lines = [f"{abandoned} abandoned run(s) marked as errors"] if abandoned else []
        lines += reconcile_unknown_posts(store=store, config=config, run=run)
        pulls = _list_requests(config=config, run=run)
        lines += sync_requests(store=store, pulls=pulls)
        ran = run_queued(config=config, store=store, run=run, home=home)
        lines += ran + _notify(config=config, run=run, ran=ran)
        capped = [line for line in ran if line.startswith("daily cap")]
        _write_last_pass(
            is_ok=True, message="; ".join([f"{len(pulls)} direct review request(s)", *capped])
        )
        return lines
