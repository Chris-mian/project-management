"""Every lead plan on file, as the dashboard lists them: what waits for approval, and its size."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..constants import (
    LEAD_FIELD_HANDED_OUT,
    LEAD_HANDED_OUT_JOINER,
    LEAD_PLAN_FILE_SUFFIX,
    LEAD_PLAN_STATUS_DRAFT,
    LEAD_PLAN_STATUSES,
)
from .manifest import ManifestError, read_manifest
from .plan_file import front_matter, plans_dir

TITLE_PREFIX = "# "
DECISION_HEADING = "## Needs your decision"
SECTION_PREFIX = "## "
ENTRY_PREFIX = "- "
EMPTY_ENTRY = "- none"


@dataclass(frozen=True, slots=True)
class PlanListing:
    """One plan file: whose plan it is, where it stands, and how much it asks."""

    path: str
    project: str
    milestone: str
    status: str
    made_at: str
    title: str
    task_count: int
    decision_count: int
    problem: str = ""
    # The plan as it is approved, and the digest that approves exactly it; empty when unreadable.
    body: str = ""
    digest: str = ""
    handed_out: int = 0

    @property
    def waits_for_approval(self) -> bool:
        return self.status == LEAD_PLAN_STATUS_DRAFT and not self.problem

    def as_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "project": self.project,
            "milestone": self.milestone,
            "status": self.status,
            "made_at": self.made_at,
            "title": self.title,
            "tasks": self.task_count,
            "decisions": self.decision_count,
            "problem": self.problem,
            "waits_for_approval": self.waits_for_approval,
            "body": self.body,
            "digest": self.digest,
            "handed_out": self.handed_out,
        }


def _decision_count(*, lines: list[str]) -> int:
    """How many entries the plan lists under Needs your decision."""
    count = 0
    inside = False
    for line in lines:
        if line.startswith(SECTION_PREFIX):
            inside = line.strip() == DECISION_HEADING
        elif inside and line.startswith(ENTRY_PREFIX) and line.strip() != EMPTY_ENTRY:
            count += 1
    return count


def _approvable(*, text: str) -> tuple[str, str]:
    """The plan's body and the digest that approves it; empty when the front matter is bad."""
    from .handout import HandOutError, body_digest, split_front_matter

    try:
        return split_front_matter(text=text)[1], body_digest(text=text)
    except HandOutError:
        return "", ""


def listing_of(*, path: Path) -> PlanListing:
    """One plan file read for the list; a plan that does not read says why."""
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    fields = front_matter(text=text) or {}
    title = next((line[len(TITLE_PREFIX):] for line in lines if line.startswith(TITLE_PREFIX)), "")
    problem = "" if fields else "its front matter cannot be read"
    if fields and fields.get("status", "") not in LEAD_PLAN_STATUSES:
        problem = f"its status {fields.get('status', '')!r} is not one of {', '.join(LEAD_PLAN_STATUSES)}"
    try:
        task_count = len(read_manifest(text=text).tasks)
    except ManifestError as error:
        task_count, problem = 0, problem or str(error)
    body, digest = _approvable(text=text)
    return PlanListing(
        body=body,
        digest=digest,
        handed_out=len([pair for pair in fields.get(LEAD_FIELD_HANDED_OUT, "").split(LEAD_HANDED_OUT_JOINER) if pair]),
        path=str(path),
        project=fields.get("project", ""),
        milestone=fields.get("milestone", ""),
        status=fields.get("status", ""),
        made_at=fields.get("made_at", ""),
        title=title or path.stem,
        task_count=task_count,
        decision_count=_decision_count(lines=lines),
        problem=problem,
    )


def all_plans() -> tuple[PlanListing, ...]:
    """Every plan file, newest first; an unreadable file is listed with its problem, and a folder
    that cannot be listed raises, so the page shows the error."""
    try:
        entries = sorted(plans_dir().iterdir())
    except FileNotFoundError:
        return ()
    found: list[PlanListing] = []
    for path in entries:
        if path.name.startswith(".") or path.suffix != LEAD_PLAN_FILE_SUFFIX:
            continue
        try:
            found.append(listing_of(path=path))
        except (OSError, UnicodeDecodeError) as error:
            found.append(
                PlanListing(
                    path=str(path), project="", milestone="", status="", made_at="",
                    title=path.stem, task_count=0, decision_count=0, problem=str(error),
                )
            )
    return tuple(sorted(found, key=lambda plan: plan.made_at, reverse=True))


def plans_payload() -> dict[str, object]:
    """The plan list for the page."""
    return {"plans": [plan.as_dict() for plan in all_plans()]}
