"""The GitHub calls the queue makes, all through the `gh` command's own login."""

from __future__ import annotations

import json
from dataclasses import dataclass

from .constants import GH_TIMEOUT_SECONDS
from .model import PullRequest
from .shell import CommandError, CommandRunner

SEARCH_QUERY_TEMPLATE = "is:open is:pr archived:false user-review-requested:{login}"
SEARCH_PAGE_SIZE = "100"
REPOSITORY_URL_MARKER = "/repos/"


@dataclass(frozen=True)
class PullRequestDetails:
    """What a review needs beyond the search hit: the base commit and the description."""

    head_sha: str
    base_sha: str
    body: str
    title: str
    author: str
    url: str


def _gh_json(*, run: CommandRunner, gh_binary: str, arguments: list[str]) -> object:
    output = run([gh_binary, "api", *arguments], timeout_seconds=GH_TIMEOUT_SECONDS)
    try:
        return json.loads(output)
    except json.JSONDecodeError as cause:
        raise CommandError(f"gh api {arguments[0]} did not return JSON") from cause


def _repo_of(*, repository_url: str) -> str:
    return repository_url.split(REPOSITORY_URL_MARKER, 1)[-1]


def pull_details(
    *, run: CommandRunner, gh_binary: str, repo: str, number: int
) -> PullRequestDetails:
    found = _gh_json(run=run, gh_binary=gh_binary, arguments=[f"repos/{repo}/pulls/{number}"])
    if not isinstance(found, dict):
        raise CommandError(f"no pull request {repo}#{number}")
    return PullRequestDetails(
        head_sha=str(found["head"]["sha"]),
        base_sha=str(found["base"]["sha"]),
        body=str(found.get("body") or ""),
        title=str(found.get("title") or ""),
        author=str((found.get("user") or {}).get("login") or ""),
        url=str(found.get("html_url") or ""),
    )


def requested_pull_requests(*, run: CommandRunner, gh_binary: str, login: str) -> list[PullRequest]:
    """Open pull requests that ask `login` by name for a review (team requests excluded)."""
    found = _gh_json(
        run=run,
        gh_binary=gh_binary,
        arguments=[
            "-X",
            "GET",
            "search/issues",
            "-f",
            "q=" + SEARCH_QUERY_TEMPLATE.format(login=login),
            "-f",
            "per_page=" + SEARCH_PAGE_SIZE,
        ],
    )
    if not isinstance(found, dict) or found.get("incomplete_results"):
        raise CommandError("GitHub returned an incomplete list of review requests")
    items = found.get("items", [])
    pulls = []
    for item in items:
        repo = _repo_of(repository_url=str(item["repository_url"]))
        details = pull_details(run=run, gh_binary=gh_binary, repo=repo, number=int(item["number"]))
        pulls.append(
            PullRequest(
                repo=repo,
                number=int(item["number"]),
                head_sha=details.head_sha,
                title=str(item.get("title") or ""),
                author=str((item.get("user") or {}).get("login") or ""),
                url=str(item.get("html_url") or ""),
            )
        )
    return pulls


def post_review(
    *, run: CommandRunner, gh_binary: str, repo: str, number: int, payload: dict[str, object]
) -> str:
    """Submit one review and return its URL."""
    output = run(
        [gh_binary, "api", "-X", "POST", f"repos/{repo}/pulls/{number}/reviews", "--input", "-"],
        timeout_seconds=GH_TIMEOUT_SECONDS,
        stdin_text=json.dumps(payload),
    )
    try:
        return str(json.loads(output).get("html_url") or "")
    except (json.JSONDecodeError, AttributeError):
        return ""


def find_review_url(
    *,
    run: CommandRunner,
    gh_binary: str,
    repo: str,
    number: int,
    login: str,
    commit_id: str,
    body: str,
) -> str | None:
    """The URL of a review by `login` on `commit_id` with this body, or None when GitHub has
    none. Raises CommandError when GitHub cannot be asked."""
    found = _gh_json(
        run=run,
        gh_binary=gh_binary,
        arguments=[f"repos/{repo}/pulls/{number}/reviews?per_page={SEARCH_PAGE_SIZE}"],
    )
    for review in found if isinstance(found, list) else []:
        is_match = (
            (review.get("user") or {}).get("login") == login
            and review.get("commit_id") == commit_id
            and (review.get("body") or "").strip() == body.strip()
        )
        if is_match:
            return str(review.get("html_url") or "")
    return None
