"""Reading plan state out of the documents a project already has."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from ..constants import (
    PLAN_DONE_WEIGHT,
    PLAN_KEY_SEPARATOR,
    PLAN_MAX_OPEN_QUESTIONS,
    PLAN_PLACEHOLDER_TITLES,
    PLAN_RESOLVED_QUESTION_MARK,
)
from ..model import Doc
from .dates import target_date
from .headings import (
    heading_at,
    is_milestone,
    is_open_questions,
    is_top_heading,
    milestone_key,
    milestone_title,
    target_in,
)
from .lines import plan_lines
from .model import ItemStatus, Milestone, PlanState, WorkItem
from .status import status_from
from .tables import (
    cells_in,
    evidence_column,
    is_separator_row,
    is_table_row,
    status_column,
    title_column,
)
from .tickets import tickets_in

CHECKBOX_PATTERN = re.compile(r"^\s*[-*+]\s+\[([ xX])\]\s+(.*\S)\s*$")
BULLET_PATTERN = re.compile(r"^\s*[-*+]\s+(.*\S)\s*$")
CHECKED_MARKS = frozenset({"x", "X"})
TRAILING_REFERENCE_PATTERN = re.compile(r"\s*\(\d+(?:\.\d+)?\)\s*$")
EMPHASIS_PATTERN = re.compile(r"[*_`]+")


@dataclass
class _Cursor:
    """Where the walk currently is inside one document."""

    milestone: str | None = None
    milestone_key: str = ""
    # How deep the milestone's heading is; a later heading no deeper than it ends it.
    milestone_depth: int = 0
    is_in_questions: bool = False
    headers: tuple[str, ...] | None = None
    status_at: int | None = None


def _clean_title(*, text: str) -> str:
    """The title a row or bullet states, or empty when the cell is a placeholder.

    A dash or `n/a` in a title column is a spacer in someone's table, not a piece
    of work, and counting it inflates the item total the dashboard reports.
    """
    without_reference = TRAILING_REFERENCE_PATTERN.sub("", text)
    stripped = EMPHASIS_PATTERN.sub("", without_reference).strip()
    return "" if stripped.lower() in PLAN_PLACEHOLDER_TITLES else stripped


def _checkbox_item(*, line: str, doc: Doc, number: int, cursor: _Cursor) -> WorkItem | None:
    matched = CHECKBOX_PATTERN.match(line)
    if matched is None:
        return None
    status = ItemStatus.DONE if matched.group(1) in CHECKED_MARKS else ItemStatus.NOT_STARTED
    return WorkItem(
        title=_clean_title(text=matched.group(2)),
        status=status,
        doc_id=doc.doc_id,
        line=number,
        milestone=cursor.milestone,
        tickets=tickets_in(text=line),
        milestone_key=cursor.milestone_key,
    )


def _is_struck_through(*, text: str) -> bool:
    stripped = text.strip()
    return (
        stripped.startswith(PLAN_RESOLVED_QUESTION_MARK)
        and stripped.endswith(PLAN_RESOLVED_QUESTION_MARK)
        and len(stripped) > 2 * len(PLAN_RESOLVED_QUESTION_MARK)
    )


def _table_item(*, line: str, doc: Doc, number: int, cursor: _Cursor) -> WorkItem | None:
    """One work item from a table row, or None when the row is not work.

    A struck-through title marks a row that was closed or superseded, so it is
    neither remaining work nor something that got done.
    """
    if cursor.headers is None or cursor.status_at is None:
        return None
    cells = cells_in(line=line)
    if len(cells) <= cursor.status_at:
        return None
    if any(_is_struck_through(text=cell) for cell in cells[: cursor.status_at]):
        return None
    title_at = title_column(headers=cursor.headers, status_at=cursor.status_at)
    evidence_at = evidence_column(headers=cursor.headers)
    evidence = cells[evidence_at] if evidence_at is not None and evidence_at < len(cells) else ""
    return WorkItem(
        title=_clean_title(text=cells[title_at]) if title_at < len(cells) else "",
        status=status_from(text=cells[cursor.status_at]),
        doc_id=doc.doc_id,
        line=number,
        milestone=cursor.milestone,
        evidence=evidence,
        tickets=tickets_in(text=line),
        milestone_key=cursor.milestone_key,
    )


def _heading_keys(*, lines: Sequence[tuple[int, str]]) -> frozenset[str]:
    """The key each milestone heading in the document has before any numbering."""
    headings = (heading_at(line=line) for _, line in lines)
    return frozenset(
        milestone_key(heading=found[1])
        for found in headings
        if found is not None and _names_milestone(text=found[1])
    )


def _names_milestone(*, text: str) -> bool:
    """Whether a heading emits a milestone: the one test `_apply_heading` and `_heading_keys`
    share, so a heading that emits nothing reserves no key."""
    return is_milestone(heading=text) and not is_open_questions(heading=text)


def _unique_key(*, heading: str, taken: list[Milestone], reserved: frozenset[str]) -> str:
    """The heading's key, numbered when an earlier milestone has it.

    A number never lands on a key another heading states itself, so a repeated heading added
    later cannot take the key, and the tasks, of a heading that was already there.
    """
    key = milestone_key(heading=heading)
    used = {milestone.key for milestone in taken}
    candidate, number = key, 1
    while candidate in used or (number > 1 and candidate in reserved):
        number += 1
        candidate = f"{key}{PLAN_KEY_SEPARATOR}{number}"
    return candidate


def _end_milestone(*, cursor: _Cursor) -> None:
    cursor.milestone = None
    cursor.milestone_key = ""
    cursor.milestone_depth = 0


def _apply_heading(
    *,
    heading: tuple[int, str],
    doc: Doc,
    number: int,
    cursor: _Cursor,
    taken: list[Milestone],
    reserved: frozenset[str] = frozenset(),
) -> Milestone | None:
    """Update the cursor for a heading, returning a milestone when it names one.

    A heading that is not a milestone, and is no deeper than the milestone above it, starts
    a section of its own: work under it belongs to no milestone.
    """
    depth, text = heading
    cursor.headers = None
    cursor.status_at = None
    cursor.is_in_questions = is_open_questions(heading=text)
    if not _names_milestone(text=text):
        if depth <= cursor.milestone_depth:
            _end_milestone(cursor=cursor)
        return None
    title = milestone_title(heading=text)
    cursor.milestone = title
    cursor.milestone_depth = depth
    target = target_in(heading=text)
    cursor.milestone_key = _unique_key(heading=text, taken=taken, reserved=reserved)
    return Milestone(
        title=title,
        ordinal=len(taken),
        doc_id=doc.doc_id,
        line=number,
        target=target,
        key=cursor.milestone_key,
        target_date=target_date(text=target),
    )


def plan_in(*, doc: Doc) -> PlanState:
    """Milestones, work items, and open questions stated by one document."""
    cursor = _Cursor()
    milestones: list[Milestone] = []
    items: list[WorkItem] = []
    questions: list[str] = []

    lines = tuple(plan_lines(body=doc.body))
    reserved = _heading_keys(lines=lines)
    for number, line in lines:
        if is_top_heading(line=line):
            # A new top-level section: what follows belongs to nothing above it.
            _end_milestone(cursor=cursor)
            cursor.is_in_questions = False
        found_heading = heading_at(line=line)
        if found_heading is not None:
            milestone = _apply_heading(
                heading=found_heading,
                doc=doc,
                number=number,
                cursor=cursor,
                taken=milestones,
                reserved=reserved,
            )
            if milestone is not None:
                milestones.append(milestone)
            continue

        if is_table_row(line=line):
            if is_separator_row(line=line):
                continue
            if cursor.headers is None:
                cursor.headers = cells_in(line=line)
                cursor.status_at = status_column(headers=cursor.headers)
                continue
            row_item = _table_item(line=line, doc=doc, number=number, cursor=cursor)
            if row_item is not None and row_item.title:
                items.append(row_item)
            continue
        cursor.headers = None
        cursor.status_at = None

        checkbox = _checkbox_item(line=line, doc=doc, number=number, cursor=cursor)
        if checkbox is not None:
            items.append(checkbox)
            continue

        if cursor.is_in_questions:
            bullet = BULLET_PATTERN.match(line)
            if bullet is not None:
                question = _clean_title(text=bullet.group(1))
                if question:
                    questions.append(question)

    return PlanState(
        project_slug=doc.project_slug,
        milestones=tuple(milestones),
        items=tuple(items),
        open_questions=tuple(questions),
    )


def plan_richness(*, state: PlanState) -> int:
    """How much decided plan a document carries.

    Completed work dominates: a document recording finished items is where the
    project actually is. Unticked boxes and unreadable rows count for nothing, so
    a long checklist nobody started cannot outrank a short status table.
    """
    moved = sum(
        1 for item in state.items if item.status not in (ItemStatus.UNKNOWN, ItemStatus.NOT_STARTED)
    )
    return state.done_count * PLAN_DONE_WEIGHT + moved + len(state.milestones)


def project_plans(*, docs: tuple[Doc, ...]) -> tuple[tuple[Doc, PlanState], ...]:
    """Every document that states a plan, richest first.

    Plans stay per-document rather than merged: two documents describe two
    different plans, and merging them invents milestones nobody wrote.
    """
    found = []
    for doc in docs:
        if doc.is_entry:
            continue
        state = plan_in(doc=doc)
        if state.has_plan:
            found.append((plan_richness(state=state), doc.doc_id, doc, state))
    ranked = sorted(found, key=lambda entry: (-entry[0], entry[1]))
    return tuple((doc, state) for _, _, doc, state in ranked)


def _pinned(*, docs: tuple[Doc, ...], plan_path: Path) -> Doc | None:
    """The document a project pinned as its plan: the one at exactly that path."""
    wanted = plan_path.resolve()
    for doc in docs:
        if not doc.is_entry and doc.path.resolve() == wanted:
            return doc
    return None


def primary_plan(
    *, docs: tuple[Doc, ...], project_slug: str, plan_path: Path | None = None
) -> PlanState:
    """The plan a session should be told about, or an empty state when there is none.

    With `plan_path` it is that document's plan and nothing else: a pinned document that is
    missing yields no plan, so milestone keys never move to another document unnoticed.
    """
    if plan_path is not None:
        pinned = _pinned(docs=docs, plan_path=plan_path)
        return plan_in(doc=pinned) if pinned else PlanState(project_slug=project_slug)
    plans = project_plans(docs=docs)
    if not plans:
        return PlanState(project_slug=project_slug)
    return plans[0][1]


def open_questions_across(*, docs: tuple[Doc, ...]) -> tuple[str, ...]:
    """Open questions from anywhere in the corpus, deduplicated in reading order."""
    questions: list[str] = []
    for doc in docs:
        if doc.is_entry:
            continue
        questions.extend(plan_in(doc=doc).open_questions)
    return tuple(dict.fromkeys(questions))[:PLAN_MAX_OPEN_QUESTIONS]
