"""Dashboard payloads for the pull request review queue."""

from __future__ import annotations

import json
from dataclasses import asdict

from ..reviews import is_paused_here, set_paused
from ..reviews.config import ReviewConfigError, load_config
from ..reviews.constants import DECISIONS, STATE_READY
from ..reviews.model import Review
from ..reviews.post import PostRefused, post, reconcile_unknown_posts
from ..reviews.shell import CommandError, run_command
from ..reviews.store import ReviewStore
from ..reviews.tick import pass_lock, read_last_pass, start_of_today

ERROR_FIELD = "error"
OK_FIELD = "ok"
REVIEWS_FIELD = "reviews"
RECENT_REVIEW_LIMIT = 40
NOT_A_NUMBER_MESSAGE = "that is not a review or comment id"
NOT_WAITING_MESSAGE = "that review is not waiting on you any more"


def _review_entry(*, review: Review) -> dict[str, object]:
    entry = asdict(review)
    entry["risks"] = json.loads(review.risks_json or "[]")
    del entry["risks_json"]
    return entry


def _number(*, text: str) -> int | None:
    return int(text) if text.isdigit() else None


def reviews_payload() -> dict[str, object]:
    """Recent review rows, the last pass, and today's spend against the cap."""
    try:
        config = load_config()
    except ReviewConfigError as problem:
        return {REVIEWS_FIELD: [], ERROR_FIELD: str(problem)}
    store = ReviewStore()
    if config is not None:
        with pass_lock() as is_held:
            if is_held:
                store.fail_abandoned_runs(cost_usd=config.run_budget_usd)
    reviews = store.recent(limit=RECENT_REVIEW_LIMIT)
    last_pass = read_last_pass()
    return {
        REVIEWS_FIELD: [_review_entry(review=review) for review in reviews],
        "ready_count": sum(1 for review in reviews if review.state == STATE_READY),
        "last_pass": asdict(last_pass) if last_pass else None,
        "is_configured": config is not None,
        "is_paused": is_paused_here() or bool(config and config.is_paused),
        "spent_today_usd": store.spent_since(since_iso=start_of_today()),
        "daily_cap_usd": config.daily_cap_usd if config else 0,
    }


def _changed(*, is_changed: bool) -> dict[str, object]:
    return {OK_FIELD: True} if is_changed else {ERROR_FIELD: NOT_WAITING_MESSAGE}


def review_decision_payload(*, comment_id: str, decision: str) -> dict[str, object]:
    number = _number(text=comment_id)
    if number is None or decision not in DECISIONS:
        return {ERROR_FIELD: f"cannot set {decision!r} on comment {comment_id!r}"}
    return _changed(
        is_changed=ReviewStore().set_comment(comment_id=number, decision=decision, body=None)
    )


def review_comment_body_payload(*, comment_id: str, body: str) -> dict[str, object]:
    number = _number(text=comment_id)
    if number is None:
        return {ERROR_FIELD: NOT_A_NUMBER_MESSAGE}
    return _changed(
        is_changed=ReviewStore().set_comment(comment_id=number, decision=None, body=body)
    )


def review_summary_payload(*, review_id: str, body: str) -> dict[str, object]:
    number = _number(text=review_id)
    if number is None:
        return {ERROR_FIELD: NOT_A_NUMBER_MESSAGE}
    return _changed(is_changed=ReviewStore().set_summary(review_id=number, body=body))


def review_dismiss_payload(*, review_id: str) -> dict[str, object]:
    number = _number(text=review_id)
    if number is None:
        return {ERROR_FIELD: NOT_A_NUMBER_MESSAGE}
    return _changed(is_changed=ReviewStore().dismiss(review_id=number))


def review_retry_payload(*, review_id: str) -> dict[str, object]:
    number = _number(text=review_id)
    if number is None:
        return {ERROR_FIELD: NOT_A_NUMBER_MESSAGE}
    queued = ReviewStore().retry(review_id=number)
    return {OK_FIELD: True, "review_id": queued} if queued else {ERROR_FIELD: NOT_WAITING_MESSAGE}


def review_post_payload(*, review_id: str, event: str) -> dict[str, object]:
    """Post one review as the `gh` login on this machine; the reply carries its URL or the error."""
    number = _number(text=review_id)
    if number is None:
        return {ERROR_FIELD: NOT_A_NUMBER_MESSAGE}
    try:
        config = load_config()
    except ReviewConfigError as problem:
        return {ERROR_FIELD: str(problem)}
    if config is None:
        return {ERROR_FIELD: "the review queue has no settings on this machine"}
    try:
        posted = post(
            review_id=number, event=event, store=ReviewStore(), config=config, run=run_command
        )
    except PostRefused as refusal:
        return {ERROR_FIELD: f"not posted: {refusal}"}
    except CommandError as failure:
        return {ERROR_FIELD: f"outcome unknown, checked GitHub; see the review row: {failure}"}
    return {OK_FIELD: True, "url": posted.url, "event": posted.event}


def review_pause_payload(*, is_paused: bool) -> dict[str, object]:
    set_paused(is_paused=is_paused)
    return {OK_FIELD: True, "is_paused": is_paused_here()}


def review_check_payload() -> dict[str, object]:
    """Ask GitHub about every post whose outcome is unknown."""
    try:
        config = load_config()
    except ReviewConfigError as problem:
        return {ERROR_FIELD: str(problem)}
    if config is None:
        return {ERROR_FIELD: "the review queue has no settings on this machine"}
    lines = reconcile_unknown_posts(store=ReviewStore(), config=config, run=run_command)
    return {OK_FIELD: True, "checked": lines}
