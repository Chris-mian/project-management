"""Turning a reviewed row into one GitHub review and sending it."""

from __future__ import annotations

from dataclasses import dataclass

from .config import ReviewConfig
from .constants import (
    DECISION_APPROVED,
    EVENT_COMMENT,
    OUT_OF_DIFF_HEADING,
    REVIEW_EVENTS,
    REVIEW_SIDE,
)
from .github import post_review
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
    if not body and (event != EVENT_COMMENT or not inline):
        raise PostRefused("nothing to post: write a summary or approve a comment")
    payload: dict[str, object] = {"commit_id": review.head_sha, "event": event, "body": body}
    if inline:
        payload["comments"] = inline
    return payload


def post(
    *, review_id: int, event: str, store: ReviewStore, config: ReviewConfig, run: CommandRunner
) -> Posted:
    """Send the review through `gh` once. Raises PostRefused or CommandError; nothing is sent then."""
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
    except (PostRefused, CommandError) as failure:
        store.fail_post(review_id=review_id, error=str(failure))
        raise
    store.finish_post(review_id=review_id, url=url, event=event)
    return Posted(url=url, event=event)
