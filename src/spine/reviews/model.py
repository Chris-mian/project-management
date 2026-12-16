"""Review rows and their draft comments."""

from __future__ import annotations

from dataclasses import dataclass, field

PullRequestKey = tuple[str, int]


@dataclass(frozen=True)
class PullRequest:
    """One open pull request a review was requested on."""

    repo: str
    number: int
    head_sha: str
    title: str
    author: str
    url: str

    @property
    def key(self) -> PullRequestKey:
        return (self.repo, self.number)


@dataclass(frozen=True)
class DraftComment:
    """One line comment the agent drafted; `is_in_diff` says whether GitHub can anchor it."""

    comment_id: int
    review_id: int
    path: str
    line: int | None
    body: str
    is_in_diff: bool
    decision: str
    risk_id: str


@dataclass(frozen=True)
class Review:
    """One agent run on one commit of a pull request, and what became of it."""

    review_id: int
    repo: str
    number: int
    head_sha: str
    attempt: int
    title: str
    author: str
    url: str
    state: str
    created_at: str
    base_sha: str = ""
    outdated_reason: str = ""
    error: str = ""
    cost_usd: float = 0.0
    started_at: str = ""
    finished_at: str = ""
    description_summary: str = ""
    risks_json: str = "[]"
    summary_body: str = ""
    posted_url: str = ""
    posted_event: str = ""
    posted_at: str = ""
    comments: tuple[DraftComment, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class AgentComment:
    """A comment as the agent returned it, before it is stored."""

    path: str
    line: int | None
    body: str
    risk_id: str
    is_in_diff: bool = False


@dataclass(frozen=True)
class AgentResult:
    """What one agent run produced."""

    description_summary: str
    risks: list[dict[str, object]]
    comments: tuple[AgentComment, ...]
    summary_body: str
    cost_usd: float
