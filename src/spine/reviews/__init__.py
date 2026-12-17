"""The pull request review queue: draft reviews in the background, post them on a click."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .config import ReviewConfig
    from .model import Review

EXIT_OK = 0
EXIT_PROBLEM = 1
PAUSED_FILE_NAME = "paused"


def paused_marker() -> Path:
    from .tick import state_dir

    return state_dir() / PAUSED_FILE_NAME


def is_paused_here() -> bool:
    return paused_marker().exists()


def set_paused(*, is_paused: bool) -> None:
    marker = paused_marker()
    if is_paused:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()
    else:
        marker.unlink(missing_ok=True)


def _usable_config() -> ReviewConfig | None:
    """The settings when the queue should run on this machine, else None after saying why."""
    from .config import ReviewConfigError, config_path, load_config

    try:
        config = load_config()
    except ReviewConfigError as problem:
        print(f"review queue off: {problem}", file=sys.stderr)
        return None
    if config is None:
        print(f"review queue off: no settings at {config_path()}")
    elif not config.is_enabled_here:
        print("review queue off on this machine (not listed in enabled_on)")
    elif config.is_paused or is_paused_here():
        print("review queue paused")
    else:
        return config
    return None


def _handle_tick(args: argparse.Namespace) -> int:
    from .shell import CommandError, run_command
    from .store import ReviewStore
    from .tick import run_pass

    config = _usable_config()
    if config is None:
        return EXIT_OK
    try:
        lines = run_pass(config=config, store=ReviewStore(), run=run_command, home=Path.home())
    except CommandError as failure:
        print(str(failure), file=sys.stderr)
        return EXIT_PROBLEM
    for line in lines:
        print(line)
    return EXIT_OK


def _handle_list(args: argparse.Namespace) -> int:
    from .constants import SHORT_SHA_CHARS
    from .store import ReviewStore

    for review in ReviewStore().recent(limit=args.limit):
        outdated = f" ({review.outdated_reason})" if review.outdated_reason else ""
        print(
            f"{review.review_id}\t{review.state}{outdated}\t{review.repo}#{review.number}"
            + f"\t{review.head_sha[:SHORT_SHA_CHARS]}\t${review.cost_usd:.2f}\t{review.title}"
        )
    return EXIT_OK


def _handle_queue(args: argparse.Namespace) -> int:
    from .github import pull_details
    from .model import PullRequest
    from .shell import CommandError, run_command
    from .store import ReviewStore

    config = _usable_config()
    if config is None:
        return EXIT_PROBLEM
    try:
        details = pull_details(
            run=run_command, gh_binary=config.gh_binary, repo=args.repo, number=args.number
        )
    except CommandError as failure:
        print(str(failure), file=sys.stderr)
        return EXIT_PROBLEM
    review_id = ReviewStore().queue(
        pull_request=PullRequest(
            repo=args.repo,
            number=args.number,
            head_sha=details.head_sha,
            title=details.title,
            author=details.author,
            url=details.url,
        )
    )
    print(f"queued review {review_id}; the next pass runs it (or run `spine reviews tick`)")
    return EXIT_OK


def _handle_post(args: argparse.Namespace) -> int:
    from .config import load_config
    from .post import PostRefused, post
    from .shell import CommandError, run_command
    from .store import ReviewStore

    config = load_config()
    if config is None:
        print("review queue off: no settings", file=sys.stderr)
        return EXIT_PROBLEM
    try:
        posted = post(
            review_id=args.id, event=args.event, store=ReviewStore(), config=config, run=run_command
        )
    except (PostRefused, CommandError) as failure:
        print(f"not posted: {failure}", file=sys.stderr)
        return EXIT_PROBLEM
    print(f"posted {posted.event}: {posted.url}")
    return EXIT_OK


def _print_review(*, review: Review) -> None:
    outdated = f" (outdated: {review.outdated_reason})" if review.outdated_reason else ""
    print(f"review {review.review_id} · {review.state}{outdated} · {review.url}")
    print(f"{review.repo}#{review.number} by {review.author}: {review.title}")
    if review.error:
        print(f"error: {review.error}")
    print(f"\nsummary:\n{review.summary_body or '(empty)'}\n\nrisks:")
    for risk in json.loads(review.risks_json or "[]"):
        where = f"{risk.get('path', '')}:{risk.get('line', '')}"
        print(
            f"- {risk.get('id')} {risk.get('severity')} {risk.get('intent_label')} "
            + f"{where}: {risk.get('title')}"
        )
    print("\ncomments:")
    for comment in review.comments:
        anchor = "" if comment.is_in_diff else " (outside the diff: goes in the summary)"
        print(
            f"- comment {comment.comment_id} [{comment.decision}] {comment.path}:{comment.line}{anchor}"
        )
        print(f"  {comment.body}")


def _handle_show(args: argparse.Namespace) -> int:
    from .store import ReviewStore

    review = ReviewStore().get(review_id=args.id)
    if review is None:
        print(f"no review {args.id}", file=sys.stderr)
        return EXIT_PROBLEM
    _print_review(review=review)
    return EXIT_OK


def _report(*, is_changed: bool, what: str) -> int:
    if is_changed:
        print(f"{what}: done")
        return EXIT_OK
    print(f"{what}: refused (not waiting on you, or no such id)", file=sys.stderr)
    return EXIT_PROBLEM


def _handle_comment(args: argparse.Namespace) -> int:
    from .store import ReviewStore

    is_changed = ReviewStore().set_comment(
        comment_id=args.id, decision=args.decision, body=args.body
    )
    return _report(is_changed=is_changed, what=f"comment {args.id}")


def _handle_summary(args: argparse.Namespace) -> int:
    from .store import ReviewStore

    is_changed = ReviewStore().set_summary(review_id=args.id, body=args.body)
    return _report(is_changed=is_changed, what=f"summary of review {args.id}")


def _handle_dismiss(args: argparse.Namespace) -> int:
    from .store import ReviewStore

    return _report(is_changed=ReviewStore().dismiss(review_id=args.id), what=f"review {args.id}")


def _handle_retry(args: argparse.Namespace) -> int:
    from .store import ReviewStore

    queued = ReviewStore().retry(review_id=args.id)
    return _report(is_changed=queued is not None, what=f"run again as review {queued}")


def _handle_check(args: argparse.Namespace) -> int:
    from .config import load_config
    from .post import reconcile_unknown_posts
    from .shell import run_command
    from .store import ReviewStore

    config = load_config()
    if config is None:
        print("review queue off: no settings", file=sys.stderr)
        return EXIT_PROBLEM
    for line in reconcile_unknown_posts(store=ReviewStore(), config=config, run=run_command) or [
        "no posts with an unknown outcome"
    ]:
        print(line)
    return EXIT_OK


def _register_editing(verbs: argparse._SubParsersAction) -> None:
    from .constants import DECISIONS

    show = verbs.add_parser("show", help="Print one review: summary, risks and draft comments.")
    show.add_argument("--id", type=int, required=True)
    show.set_defaults(handler=_handle_show)
    comment = verbs.add_parser("comment", help="Approve, dismiss or rewrite one draft comment.")
    comment.add_argument("--id", type=int, required=True, help="comment id")
    comment.add_argument("--decision", choices=sorted(DECISIONS))
    comment.add_argument("--body")
    comment.set_defaults(handler=_handle_comment)
    summary = verbs.add_parser("summary", help="Replace a review's summary.")
    summary.add_argument("--id", type=int, required=True)
    summary.add_argument("--body", required=True)
    summary.set_defaults(handler=_handle_summary)
    for verb, handler, text in (
        ("dismiss", _handle_dismiss, "Dismiss a whole review."),
        ("retry", _handle_retry, "Run an errored or dismissed review again."),
    ):
        parser = verbs.add_parser(verb, help=text)
        parser.add_argument("--id", type=int, required=True)
        parser.set_defaults(handler=handler)
    verbs.add_parser("check", help="Ask GitHub about posts with an unknown outcome.").set_defaults(
        handler=_handle_check
    )


def _handle_pause(args: argparse.Namespace) -> int:
    set_paused(is_paused=args.reviews_verb == "pause")
    print("review queue paused" if is_paused_here() else "review queue resumed")
    return EXIT_OK


def register_subcommand(subparsers: argparse._SubParsersAction) -> None:
    """Attach `spine reviews` to the CLI."""
    from .constants import DEFAULT_LIST_LIMIT, EVENT_COMMENT, REVIEW_EVENTS

    parser = subparsers.add_parser("reviews", help="Draft pull request reviews; post on approval.")
    verbs = parser.add_subparsers(dest="reviews_verb", required=True)
    verbs.add_parser("tick", help="Find review requests and run queued reviews.").set_defaults(
        handler=_handle_tick
    )
    listing = verbs.add_parser("list", help="Show recent review rows.")
    listing.add_argument("--limit", type=int, default=DEFAULT_LIST_LIMIT)
    listing.set_defaults(handler=_handle_list)
    queue = verbs.add_parser("queue", help="Queue a review of one pull request now.")
    queue.add_argument("--repo", required=True, help="owner/name")
    queue.add_argument("--number", type=int, required=True)
    queue.set_defaults(handler=_handle_queue)
    posting = verbs.add_parser("post", help="Post one reviewed row to GitHub.")
    posting.add_argument("--id", type=int, required=True)
    posting.add_argument("--event", choices=sorted(REVIEW_EVENTS), default=EVENT_COMMENT)
    posting.set_defaults(handler=_handle_post)
    _register_editing(verbs)
    for verb in ("pause", "resume"):
        verbs.add_parser(verb, help=f"{verb.capitalize()} the background passes.").set_defaults(
            handler=_handle_pause
        )
