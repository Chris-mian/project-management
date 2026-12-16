"""The pull request review queue: draft reviews in the background, post them on a click."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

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


def _usable_config():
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
    from .store import ReviewStore

    for review in ReviewStore().recent(limit=args.limit):
        outdated = f" ({review.outdated_reason})" if review.outdated_reason else ""
        print(
            f"{review.review_id}\t{review.state}{outdated}\t{review.repo}#{review.number}"
            + f"\t{review.head_sha[:8]}\t${review.cost_usd:.2f}\t{review.title}"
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


def _handle_pause(args: argparse.Namespace) -> int:
    set_paused(is_paused=args.reviews_verb == "pause")
    print("review queue paused" if is_paused_here() else "review queue resumed")
    return EXIT_OK


def register_subcommand(subparsers: argparse._SubParsersAction) -> None:
    """Attach `spine reviews` to the CLI."""
    from .constants import EVENT_COMMENT, REVIEW_EVENTS

    parser = subparsers.add_parser("reviews", help="Draft pull request reviews; post on approval.")
    verbs = parser.add_subparsers(dest="reviews_verb", required=True)
    verbs.add_parser("tick", help="Find review requests and run queued reviews.").set_defaults(
        handler=_handle_tick
    )
    listing = verbs.add_parser("list", help="Show recent review rows.")
    listing.add_argument("--limit", type=int, default=20)
    listing.set_defaults(handler=_handle_list)
    queue = verbs.add_parser("queue", help="Queue a review of one pull request now.")
    queue.add_argument("--repo", required=True, help="owner/name")
    queue.add_argument("--number", type=int, required=True)
    queue.set_defaults(handler=_handle_queue)
    posting = verbs.add_parser("post", help="Post one reviewed row to GitHub.")
    posting.add_argument("--id", type=int, required=True)
    posting.add_argument("--event", choices=sorted(REVIEW_EVENTS), default=EVENT_COMMENT)
    posting.set_defaults(handler=_handle_post)
    for verb in ("pause", "resume"):
        verbs.add_parser(verb, help=f"{verb.capitalize()} the background passes.").set_defaults(
            handler=_handle_pause
        )
