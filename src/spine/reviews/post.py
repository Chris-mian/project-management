"""Turning a reviewed row into one GitHub review and sending it."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .config import ReviewConfig
from .constants import (
    DECISION_APPROVED,
    EVENTS_NEEDING_BODY,
    GH_CLIENT_ERROR_PATTERN,
    OUT_OF_DIFF_HEADING,
    REVIEW_EVENTS,
    REVIEW_SIDE,
)
from .github import find_review_url, post_review
from .model import DraftComment, Review
from .shell import CommandError, CommandRunner
from .store import ReviewStore


class PostRefused(ValueError):
    """The review cannot be posted as asked; nothing was sent."""


@dataclass(frozen=True)
class Posted:
    url: str
    event: str


def _is_anchored(*, comment: DraftComment) -> bool:
    return comment.is_in_diff and comment.line is not None


def _folded_line(*, comment: DraftComment) -> str:
    where = f"{comment.path}:{comment.line}" if comment.line else comment.path
    return f"- `{where}`: {comment.body.strip()}"


def review_body(*, review: Review, approved: list[DraftComment]) -> str:
    """The summary, then any approved comment GitHub cannot anchor, as a list under it."""
    folded = [
        _folded_line(comment=comment) for comment in approved if not _is_anchored(comment=comment)
    ]
    parts = [review.summary_body.strip()]
    if folded:
        parts.append("\n".join([OUT_OF_DIFF_HEADING, *folded]))
    return "\n\n".join(part for part in parts if part)


def review_payload(*, review: Review, event: str) -> dict[str, object]:
    """The request body for one review on the commit the agent read, with approved comments."""
    if event not in REVIEW_EVENTS:
        raise PostRefused(f"unknown review event {event!r}")
    approved = [comment for comment in review.comments if comment.decision == DECISION_APPROVED]
    body = review_body(review=review, approved=approved)
    inline = [
        {"path": comment.path, "line": comment.line, "side": REVIEW_SIDE, "body": comment.body}
        for comment in approved
        if _is_anchored(comment=comment)
    ]
    if not body and event in EVENTS_NEEDING_BODY:
        raise PostRefused("GitHub needs a summary for this review: write one first")
    payload: dict[str, object] = {"commit_id": review.head_sha, "event": event, "body": body}
    if inline:
        payload["comments"] = inline
    return payload


def _is_refused_by_github(*, failure: CommandError) -> bool:
    return re.search(GH_CLIENT_ERROR_PATTERN, str(failure)) is not None


def post(
    *, review_id: int, event: str, store: ReviewStore, config: ReviewConfig, run: CommandRunner
) -> Posted:
    """Send the review through `gh` once. Raises PostRefused when nothing was sent, or
    CommandError when the outcome is unknown and has been checked on GitHub."""
    if event not in REVIEW_EVENTS:
        raise PostRefused(f"unknown review event {event!r}")
    if not store.begin_post(review_id=review_id):
        raise PostRefused("this review is not waiting to be posted")
    review = store.get(review_id=review_id)
    try:
        if review is None:
            raise PostRefused(f"no review {review_id}")
        url = post_review(
            run=run,
            gh_binary=config.gh_binary,
            repo=review.repo,
            number=review.number,
            payload=review_payload(review=review, event=event),
        )
    except PostRefused as refusal:
        store.fail_post(review_id=review_id, error=str(refusal))
        raise
    except CommandError as failure:
        if _is_refused_by_github(failure=failure):
            store.fail_post(review_id=review_id, error=str(failure))
            raise PostRefused(str(failure)) from failure
        store.mark_post_unknown(review_id=review_id, error=str(failure))
        reconcile_unknown_posts(store=store, config=config, run=run)
        raise
    store.finish_post(review_id=review_id, url=url, event=event)
    return Posted(url=url, event=event)


def _settle(*, review: Review, store: ReviewStore, config: ReviewConfig, run: CommandRunner) -> str:
    approved = [comment for comment in review.comments if comment.decision == DECISION_APPROVED]
    url = find_review_url(
        run=run,
        gh_binary=config.gh_binary,
        repo=review.repo,
        number=review.number,
        login=config.login,
        commit_id=review.head_sha,
        body=review_body(review=review, approved=approved),
    )
    store.settle_unknown_post(review_id=review.review_id, url=url)
    outcome = f"posted at {url}" if url is not None else "not posted; ready again"
    return f"checked post of {review.repo}#{review.number}: {outcome}"


def reconcile_unknown_posts(
    *, store: ReviewStore, config: ReviewConfig, run: CommandRunner
) -> list[str]:
    """Ask GitHub whether each post with an unknown outcome went through, and record it."""
    lines = []
    for review in store.unknown_posts():
        try:
            lines.append(_settle(review=review, store=store, config=config, run=run))
        except CommandError as failure:
            lines.append(f"could not check post of {review.repo}#{review.number}: {failure}")
    return lines
