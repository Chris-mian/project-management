"""The board: every task sorted into six groups, plus the card metrics.

`build_board` is pure: it takes the tasks and the current time and returns the board, so the
terminal, the JSON and the dashboard all show the same thing.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from ..constants import (
    TASK_CLOSED_STEPS,
    TASK_SECTION_CARD,
    TASK_SECTION_FEEDBACK,
    TASK_SECTION_LOG,
    TASK_SECTION_MISSING,
    TASK_SECTION_RESULT,
    TASK_SIZE_TINY,
    TASK_STALE_AFTER_HOURS,
    TASK_STALL_UNTIMED,
    TASK_STEP_CARD_READY,
    TASK_STEP_DONE,
    TASK_STEP_DROPPED,
    TASK_STEP_GO,
    TASK_STEP_IN_REVIEW,
    TASK_STEP_NEEDS_YOU,
    TASK_STEP_SAVED,
    TASK_STEP_SUGGESTED,
    TASK_STEP_WORKING,
    TASK_UNSET,
)
from ..model import Project
from ..paths import tasks_dir, visible_files
from ..task.decision_briefs import open_briefs, open_required
from ..task.messages import messages, unread
from ..task.model import Task
from ..taskrun.api import held_commit, is_backlog_card, is_runner_carried, start_receipt
from ..taskrun.autonomy import Autonomy, is_rule_started, rule_resume_refusal
from ..taskrun.config import RunnerConfig
from ..taskrun.constants import (
    CLOSED_BY_RULE,
    FIELD_CLOSED_BY,
    FIELD_CLOSED_SEEN,
    FIELD_GRANTED_BY,
    FIELD_GRANTED_SEEN,
    FIELD_RULE_WAIT,
    FIELD_STATE,
    RECEIPT_WAITING,
    RESULTS_DIR_NAME,
    STATE_PREPARING,
    STATE_QUEUED,
    STATE_WORKING,
)
from .stalled import (
    can_resume,
    ended_sessions,
    last_line,
    owner_session,
    stall_key,
    stall_reason,
)

# Board-only limits; candidates to move into constants.py.
TASKBOARD_DONE_WINDOW_DAYS = 7
TASKBOARD_CLAUSE_MAX_CHARS = 80
TASKBOARD_OWNER_SEPARATOR = ":"

STEPS_BEFORE_GO = (TASK_STEP_SAVED, TASK_STEP_CARD_READY)

GROUP_NEEDS_YOU = "needs_you"
GROUP_WORKING = "working"
GROUP_IN_REVIEW = "in_review"
GROUP_SUGGESTED = "suggested"
GROUP_NOT_STARTED = "not_started"
GROUP_DONE_THIS_WEEK = "done_this_week"
# Display order, with the heading each group is shown under.
GROUP_LABELS: tuple[tuple[str, str], ...] = (
    (GROUP_NEEDS_YOU, "Needs you"),
    (GROUP_WORKING, "Working"),
    (GROUP_IN_REVIEW, "In review"),
    (GROUP_SUGGESTED, "Did you mean these?"),
    (GROUP_NOT_STARTED, "Not started"),
    (GROUP_DONE_THIS_WEEK, "Done this week"),
)
# Groups the terminal shows row by row; the rest fold into one line of counts.
EXPANDED_GROUPS = frozenset({GROUP_NEEDS_YOU, GROUP_WORKING, GROUP_IN_REVIEW})

# Steps where a session is (or should be) moving the task; silence there is worth flagging.
ACTIVE_STEPS = frozenset(
    {
        TASK_STEP_CARD_READY,
        TASK_STEP_GO,
        TASK_STEP_WORKING,
        TASK_STEP_NEEDS_YOU,
        TASK_STEP_IN_REVIEW,
    }
)
# Steps that mean the card was taken as written and work went ahead.
ACCEPTED_STEPS = frozenset(
    {TASK_STEP_GO, TASK_STEP_WORKING, TASK_STEP_NEEDS_YOU, TASK_STEP_IN_REVIEW, TASK_STEP_DONE}
)
CHECKLIST_PATTERN = re.compile(r"^\s*- \[( |x|X)\] (.*)$")
# A card heading line: "Done means:", "**Plan**", or a `###` heading (a `##` demoted on save).
CARD_HEADING_PATTERN = re.compile(
    r"^\s*(?:#+\s*)?[*_]*\s*"
    r"(problem|goal|how|success criteria|open questions|"
    r"understood|done means|plan|won['’]t do|need from you|read / not read|read)"
    r"\s*[*_]*\s*(?::|$)",
    re.IGNORECASE,
)
MARKDOWN_HEADING_PREFIX = "#"
DONE_MEANS_HEADING = "done means"
# The checklist heading of cards written since 2026-12-15; "done means" is kept for older ones.
CHECKLIST_HEADINGS = frozenset({DONE_MEANS_HEADING, "success criteria"})
URL_PREFIXES = ("http://", "https://")
# The card line that says what a task is for, read into the panel's one-line summary.
GOAL_LINE_PATTERN = re.compile(r"^\s*[*_]*goal[*_]*\s*:\s*[*_]*\s*(.*)$", re.IGNORECASE)
NO_QUESTION_CLAUSE = "needs you, but no question asked"
# A log line that records the task being marked done: `- <stamp> done`, `... step done`.
# `- <stamp> done …`, `- <stamp> step done`, `- <stamp> pull request #3 merged; step done`.
# Only the events spine writes: `done…`, `step done`, or a sync note that ends `; step done`
# (it may be followed by another `; …` clause). Prose that mentions done does not count.
DONE_LOG_PATTERN = re.compile(r"^- (\S+) (?:(?:step )?done(?=$|[ ,;])|.*; step done(?:;|$))")
ELLIPSIS = "…"
CLAUSE_SEPARATOR = " · "


@dataclass(frozen=True, slots=True)
class BoardRow:
    """One task as the board shows it, folded row first and expanded detail after."""

    task_id: str
    title: str
    goal: str
    ticket: str
    step: str
    kind: str
    size: str
    status: str
    machine: str
    updated_at: str
    age: str
    stale: bool
    card: str
    card_mark: str
    result: str
    missing: str
    questions: tuple[str, ...]
    pr: str
    branch: str
    worktree: str
    links: tuple[tuple[str, str], ...]
    # What Chris typed, and when and where, so a row can be judged without opening its file.
    request: str = ""
    said_at: str = ""
    said_in: str = ""
    # The task's message thread as (stamp, author, text), and how many the worker has not seen.
    messages: tuple[tuple[str, str, str], ...] = ()
    unread_count: int = 0
    # Files a background run wrote for this task, as (name, path, text); text is empty for a
    # file too long or not text.
    result_files: tuple[tuple[str, str, str], ...] = ()
    # The commit a finished background run left unpushed until Chris says `push`, or empty.
    held_commit: str = ""
    priority: str = ""
    due: str = ""
    # The task's own area, else its project's; "" when neither says.
    area: str = ""
    # The next move is Chris's: see `waits_on_you`.
    waiting_on_you: bool = False
    # The background runner is writing the card right now.
    preparing: bool = False
    # One line on what the task is for: the card's Goal, else the request's first line.
    about: str = ""
    # The card's Problem, else `about`: the first thing the panel shows.
    problem: str = ""
    # The card's Open questions, which wait on Chris's answer before go.
    card_questions: tuple[str, ...] = ()
    # What the runner did with the go on file, or None when it owes no receipt.
    receipt: dict[str, str] | None = None
    # The open questions as briefs: id, revision, lines to show, and the one-click answers.
    briefs: tuple[dict[str, object], ...] = ()
    # Approved work that stopped: `stalled`, why (see `stalled.stall_reason`), and its last line.
    stalled: bool = False
    stall_reason: str = ""
    last_line: str = ""
    # What this stall is known by, so a message reports it once.
    stall_key: str = ""
    # The session that holds the task is known to have ended (its stall record is kept).
    owner_ended: bool = False
    # Home's Resume can hand this task to the runner (see `stalled.can_resume`).
    resumable: bool = False
    # When a done task was finished (its done log line, else its last change), else "".
    finished_at: str = ""
    # What the autonomy rule did with the task, or None when it did nothing: see `_decided`.
    decided: dict[str, object] | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "id": self.task_id,
            "title": self.title,
            "goal": self.goal,
            "ticket": self.ticket,
            "step": self.step,
            "kind": self.kind,
            "size": self.size,
            "status": self.status,
            "machine": self.machine,
            "updated_at": self.updated_at,
            "age": self.age,
            "stale": self.stale,
            "card": self.card,
            "card_mark": self.card_mark,
            "about": self.about,
            "result": self.result,
            "missing": self.missing,
            "questions": list(self.questions),
            "pr": self.pr,
            "branch": self.branch,
            "worktree": self.worktree,
            "links": [{"label": label, "url": url} for label, url in self.links],
            "request": self.request,
            "said_at": self.said_at,
            "said_in": self.said_in,
            "messages": [
                {"at": stamp, "by": author, "text": text} for stamp, author, text in self.messages
            ],
            "unread": self.unread_count,
            "result_files": [
                {"name": name, "path": path, "text": text} for name, path, text in self.result_files
            ],
            "held_commit": self.held_commit,
            "priority": self.priority,
            "due": self.due,
            "area": self.area,
            "waiting_on_you": self.waiting_on_you,
            "preparing": self.preparing,
            "problem": self.problem,
            "card_questions": list(self.card_questions),
            "receipt": self.receipt,
            "briefs": list(self.briefs),
            "stalled": self.stalled,
            "stall_reason": self.stall_reason,
            "last_line": self.last_line,
            "finished_at": self.finished_at,
            "stall_key": self.stall_key,
            "resumable": self.resumable,
            "decided": self.decided,
        }


@dataclass(frozen=True, slots=True)
class BoardGroup:
    key: str
    label: str
    rows: tuple[BoardRow, ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "key": self.key,
            "label": self.label,
            "count": len(self.rows),
            "expanded": self.key in EXPANDED_GROUPS,
            "tasks": [row.as_dict() for row in self.rows],
        }


@dataclass(frozen=True, slots=True)
class KindFeedback:
    """Cards of one kind that work went ahead on, and how many drew no correction."""

    kind: str
    accepted: int
    unchanged: int

    @property
    def share(self) -> float | None:
        return round(self.unchanged / self.accepted, 2) if self.accepted else None

    def as_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "accepted": self.accepted,
            "unchanged": self.unchanged,
            "share": self.share,
        }


@dataclass(frozen=True, slots=True)
class ProjectSummary:
    """A registered project as the dashboard files it, with its task counts."""

    slug: str
    name: str
    area: str
    priority: str
    target: str
    linear_project: str
    open_count: int
    done_count: int
    waiting_count: int

    def as_dict(self) -> dict[str, object]:
        return {
            "slug": self.slug,
            "name": self.name,
            "area": self.area,
            "priority": self.priority,
            "target": self.target,
            "linear_project": self.linear_project,
            "open": self.open_count,
            "done": self.done_count,
            "waiting_on_you": self.waiting_count,
        }


@dataclass(frozen=True, slots=True)
class Board:
    groups: tuple[BoardGroup, ...]
    feedback_by_kind: tuple[KindFeedback, ...]
    tiny_count: int
    waived_count: int
    total_count: int
    problems: tuple[str, ...] = field(default=())
    projects: tuple[ProjectSummary, ...] = field(default=())
    # Approved tasks whose last change has no readable time: not stalled, but counted.
    untimed_count: int = 0
    # The last message sent to Chris and the last failure, from the notify state file.
    notify: dict[str, str] = field(default_factory=dict)
    # One line on whether the autonomy rule is on, and for what.
    autonomy: str = ""

    def group(self, *, key: str) -> BoardGroup:
        for group in self.groups:
            if group.key == key:
                return group
        raise KeyError(key)

    @property
    def needs_you_count(self) -> int:
        return len(self.group(key=GROUP_NEEDS_YOU).rows)

    @property
    def waiting_on_you_count(self) -> int:
        """Rows whose next move is Chris's; the one number every badge shows."""
        return sum(1 for group in self.groups for row in group.rows if row.waiting_on_you)

    def as_dict(self) -> dict[str, object]:
        return {
            "groups": [group.as_dict() for group in self.groups],
            "needs_you_count": self.needs_you_count,
            "waiting_on_you_count": self.waiting_on_you_count,
            "projects": [project.as_dict() for project in self.projects],
            "feedback_by_kind": [entry.as_dict() for entry in self.feedback_by_kind],
            "tiny_count": self.tiny_count,
            "waived_count": self.waived_count,
            "total_count": self.total_count,
            "problems": list(self.problems),
            "stalled_count": self.stalled_count,
            "untimed_count": self.untimed_count,
            "notify": dict(self.notify),
            "autonomy": self.autonomy,
        }

    @property
    def stalled_count(self) -> int:
        return sum(1 for group in self.groups for row in group.rows if row.stalled)


# ---- small readers ---------------------------------------------------------------------------


def parse_stamp(*, text: str) -> datetime | None:
    """An `updated_at` value as an aware datetime; None when empty or unreadable."""
    if not text.strip():
        return None
    try:
        stamp = datetime.fromisoformat(text.strip())
    except ValueError:
        return None
    return stamp if stamp.tzinfo is not None else stamp.astimezone()


def age_text(*, then: datetime | None, now: datetime) -> str:
    """`just now`, `4 min ago`, `3 h ago`, `2 d ago`; "" when the time is unknown."""
    if then is None:
        return ""
    minutes = max(0, int((now - then).total_seconds() // 60))
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{minutes} min ago"
    hours = minutes // 60
    if hours < 48:
        return f"{hours} h ago"
    return f"{hours // 24} d ago"


def _heading_name(*, line: str) -> str | None:
    """The card heading a line opens, lowercased; "" for any other markdown heading; else None."""
    match = CARD_HEADING_PATTERN.match(line)
    if match is not None:
        return match.group(1).lower()
    return "" if line.lstrip().startswith(MARKDOWN_HEADING_PREFIX) else None


def checklist(*, card: str) -> tuple[tuple[bool, str], ...]:
    """`- [ ]` / `- [x]` lines under the card's Success criteria (or older Done means)
    heading, as (ticked, text)."""
    found: list[tuple[bool, str]] = []
    in_done_means = False
    for line in card.splitlines():
        match = CHECKLIST_PATTERN.match(line)
        if match is not None:
            if in_done_means:
                found.append((match.group(1) != " ", match.group(2).strip()))
            continue
        heading = _heading_name(line=line)
        if heading is not None:
            in_done_means = heading in CHECKLIST_HEADINGS
    return tuple(found)


def card_part(*, card: str, name: str) -> str:
    """The text under one card heading, up to the next heading, with any text on the heading
    line itself after the colon."""
    found: list[str] = []
    inside = False
    for line in card.splitlines():
        heading = _heading_name(line=line)
        if heading is not None:
            if inside:
                break
            inside = heading == name
            if inside:
                _, _, rest = line.partition(":")
                found.append(rest.strip(" *_"))
            continue
        if inside:
            found.append(line)
    return "\n".join(found).strip()


def problem_text(*, task: Task) -> str:
    """What problem the task solves: the card's Problem, else its one-line summary."""
    return card_part(card=task.section(name=TASK_SECTION_CARD), name="problem") or about_line(
        task=task
    )


def card_questions(*, card: str) -> tuple[str, ...]:
    """The card's Open questions, one per bullet, or one per line when not bulleted."""
    text = card_part(card=card, name="open questions")
    return tuple(
        line.strip().removeprefix("- ").strip() for line in text.splitlines() if line.strip()
    )


def _shorten(*, text: str, limit: int = TASKBOARD_CLAUSE_MAX_CHARS) -> str:
    single = " ".join(text.split())
    return single if len(single) <= limit else single[: limit - 1].rstrip() + ELLIPSIS


def _first_line(*, text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.strip().removeprefix("- ").strip()
    return ""


def _machine(*, owner: str) -> str:
    return owner.split(TASKBOARD_OWNER_SEPARATOR, 1)[0] if owner else ""


def _open_questions(*, task: Task) -> tuple[str, ...]:
    return tuple(brief.question for brief in open_briefs(task=task))


def _missing(*, task: Task) -> str:
    """The Missing section when written; otherwise the Done means lines not ticked yet."""
    written = task.section(name=TASK_SECTION_MISSING)
    if written:
        return written
    return "\n".join(f"- {text}" for ticked, text in checklist(card=task.card) if not ticked)


def _has_feedback(*, task: Task) -> bool:
    return bool(task.section(name=TASK_SECTION_FEEDBACK).strip())


def card_was_accepted(*, task: Task) -> bool:
    """A card is accepted when work went ahead on it: a go on record, or a step past go."""
    return task.has_card and (bool(task.go_by) or task.step in ACCEPTED_STEPS)


# ---- grouping --------------------------------------------------------------------------------


def logged_done_at(*, task: Task) -> datetime | None:
    """When the task's log last says it was done; None when the log does not say."""
    for line in reversed(task.section(name=TASK_SECTION_LOG).splitlines()):
        match = DONE_LOG_PATTERN.match(line.strip())
        if match is not None:
            return parse_stamp(text=match.group(1))
    return None


def finished_at(*, task: Task) -> datetime | None:
    """When the task was last marked done, from its log; its last change when the log does not
    say. A later edit, such as filing it under a milestone, does not finish it again."""
    return logged_done_at(task=task) or parse_stamp(text=task.updated_at)


def _is_unseen_rule_close(*, task: Task) -> bool:
    return task.field(key=FIELD_CLOSED_BY) == CLOSED_BY_RULE and not task.field(
        key=FIELD_CLOSED_SEEN
    )


def group_key(*, task: Task, now: datetime) -> str | None:
    """Which group a task sits in; None for dropped tasks and work done before this week."""
    step = task.step
    if step == TASK_STEP_DROPPED:
        return None
    if step == TASK_STEP_DONE:
        if _is_unseen_rule_close(task=task):
            # Kept in view until Chris has seen it, however long ago the rule closed it.
            return GROUP_DONE_THIS_WEEK
        finished = finished_at(task=task)
        if finished is None or now - finished > timedelta(days=TASKBOARD_DONE_WINDOW_DAYS):
            return None
        return GROUP_DONE_THIS_WEEK
    if step in STEPS_BEFORE_GO and is_backlog_card(task=task):
        # Its card was written ahead of time. Go is there when he wants it; nothing waits.
        return GROUP_NOT_STARTED
    if step in (TASK_STEP_NEEDS_YOU, TASK_STEP_CARD_READY):
        return GROUP_NEEDS_YOU
    if step in ACTIVE_STEPS and task.open_question_count:
        return GROUP_NEEDS_YOU
    if step == TASK_STEP_SAVED and task.has_card and not task.go_by:
        # Its status line says "say go", so it waits on Chris, not in a folded group.
        return GROUP_NEEDS_YOU
    if step in (TASK_STEP_GO, TASK_STEP_WORKING):
        return GROUP_WORKING
    if step == TASK_STEP_IN_REVIEW:
        return GROUP_IN_REVIEW
    if step == TASK_STEP_SUGGESTED:
        return GROUP_SUGGESTED
    # saved, and any step this version does not know, so no task is ever hidden.
    return GROUP_NOT_STARTED


RUNNER_STATE_CLAUSES = {
    STATE_QUEUED: "waiting for a free background slot",
    STATE_PREPARING: "card being prepared in the background",
    STATE_WORKING: "working in the background",
}
BACKGROUND_GO_CLAUSE = "go given, waiting for the runner to pick it up"
GO_SEEN_CLAUSE = "go seen by the runner, waiting"
MESSAGE_RECEIVED_CLAUSE = "message received, starting in the background"
SESSION_GO_CLAUSE = "go given, waiting for a session to pick it up"
RULE_RESUME_CLAUSE = "your reply waits: the autonomy rule no longer covers this work, Go resumes it"
RULE_HELD_CLAUSE = "your reply waits, not resumed by rule"
RESULT_READY_CLAUSE = "result ready: Done to accept, or reply to send it back"
HELD_CLAUSE = "finished, waiting for Push"


def _runner_clause(*, task: Task) -> str:
    """What the background runner is doing with the task right now, or empty."""
    clause = RUNNER_STATE_CLAUSES.get(task.field(key=FIELD_STATE), "")
    if not clause:
        # Between a message and the run it starts, say so, so a reply never looks ignored.
        if is_runner_carried(task=task) and unread(task=task):
            return MESSAGE_RECEIVED_CLAUSE
        return ""
    result = _first_line(text=task.section(name=TASK_SECTION_RESULT))
    if task.field(key=FIELD_STATE) == STATE_WORKING and result:
        return _shorten(text=CLAUSE_SEPARATOR.join((clause, result)))
    return clause


def _go_clause(*, task: Task) -> str:
    """Where a go stands: with a session, seen by the runner and waiting, or not seen yet."""
    if not is_runner_carried(task=task):
        return SESSION_GO_CLAUSE
    receipt = start_receipt(task=task)
    if receipt is not None and receipt.state == RECEIPT_WAITING:
        return _shorten(text=f"{GO_SEEN_CLAUSE}: {receipt.wait}")
    return BACKGROUND_GO_CLAUSE


def _decided(
    *, task: Task, autonomy: Autonomy | None, now: datetime
) -> dict[str, object] | None:
    """What the rule did: started the work (and whether Chris has seen that), or why it did
    not start work it otherwise covers. None when the rule never touched the task."""
    granted_by = task.field(key=FIELD_GRANTED_BY)
    waited = task.field(key=FIELD_RULE_WAIT)
    if not granted_by and not waited:
        return None
    is_current = is_rule_started(task=task)
    needs_go = (
        autonomy is not None
        and is_current
        and task.is_open
        and bool(unread(task=task))
        and bool(rule_resume_refusal(task=task, autonomy=autonomy, now=now))
    )
    is_pending = is_current and task.is_open and bool(unread(task=task))
    return {
        "by": granted_by,
        "seen": bool(task.field(key=FIELD_GRANTED_SEEN)),
        "current": is_current,
        "go_to_resume": needs_go,
        "wait": waited,
        # A reply the rule's work has not taken yet, and something says why: show it.
        "held": needs_go or (is_pending and bool(waited)),
        "closed": task.step == TASK_STEP_DONE and task.field(key=FIELD_CLOSED_BY) == CLOSED_BY_RULE,
        "closed_seen": bool(task.field(key=FIELD_CLOSED_SEEN)),
    }


def _rule_status(*, decided: dict[str, object] | None) -> str:
    """What the row says when the rule holds its reply back, or empty."""
    if not decided or not decided["held"]:
        return ""
    if decided["go_to_resume"]:
        return RULE_RESUME_CLAUSE
    return _shorten(text=f"{RULE_HELD_CLAUSE}: {decided['wait']}")


def _receipt(*, task: Task) -> dict[str, str] | None:
    receipt = start_receipt(task=task)
    return receipt.as_dict() if receipt is not None else None


def _held_clause(*, task: Task, held_commit: str) -> str:
    """Where a finished run with an unpushed commit stands, or empty."""
    if not held_commit or task.step not in (TASK_STEP_NEEDS_YOU, TASK_STEP_IN_REVIEW):
        return ""
    count = len(_open_questions(task=task))
    asked = f", {count} question{'' if count == 1 else 's'} inside" if count else ""
    return HELD_CLAUSE + asked


def about_line(*, task: Task) -> str:
    """What the task is for in one line: the card's Goal, else the request's first line."""
    for line in task.section(name=TASK_SECTION_CARD).splitlines():
        match = GOAL_LINE_PATTERN.match(line)
        if match is not None and match.group(1).strip(" *_"):
            return match.group(1).strip(" *_")
    return _first_line(text=task.request)


def status_clause(*, task: Task, held_commit: str = "") -> str:
    """One short clause saying where the task stands."""
    step = task.step
    runner = _runner_clause(task=task)
    if runner and step not in (TASK_STEP_DONE, TASK_STEP_DROPPED):
        return runner
    held = _held_clause(task=task, held_commit=held_commit)
    if held:
        return held
    questions = _open_questions(task=task)
    if questions and step not in (TASK_STEP_DONE, TASK_STEP_SUGGESTED, TASK_STEP_SAVED):
        noun = "question" if len(questions) == 1 else "questions"
        return _shorten(text=f"{len(questions)} open {noun}: {questions[0]}")
    if step == TASK_STEP_CARD_READY:
        return "card ready, say go"
    if step == TASK_STEP_NEEDS_YOU:
        missing = _first_line(text=task.section(name=TASK_SECTION_MISSING))
        return _shorten(text=CLAUSE_SEPARATOR.join(filter(None, (NO_QUESTION_CLAUSE, missing))))
    if step == TASK_STEP_GO:
        return _go_clause(task=task)
    if step == TASK_STEP_WORKING:
        parts = []
        items = checklist(card=task.card)
        if items:
            parts.append(f"{sum(1 for ticked, _ in items if ticked)} of {len(items)} done")
        result = _first_line(text=task.section(name=TASK_SECTION_RESULT))
        if result:
            parts.append(result)
        return _shorten(text=CLAUSE_SEPARATOR.join(parts) or "working")
    if step == TASK_STEP_IN_REVIEW:
        return "pull request open, waiting on your review" if task.pr else RESULT_READY_CLAUSE
    if step == TASK_STEP_SUGGESTED:
        return f"suggested from {task.source or 'unknown'}, keep or discard"
    if step == TASK_STEP_SAVED:
        return "card on file, say go" if task.has_card else "saved, card not written yet"
    if step == TASK_STEP_DONE:
        return "done"
    return f"unknown step {step!r}"


RESULT_FILES_SHOWN = 5
RESULT_FILE_MAX_CHARS = 20_000


def _result_files(*, task_id: str) -> tuple[tuple[str, str, str], ...]:
    """The files a background run left for the task, with their text when short enough."""
    folder = tasks_dir() / RESULTS_DIR_NAME / task_id
    found = []
    for path in visible_files(folder=folder)[:RESULT_FILES_SHOWN]:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            text = ""
        if len(text) > RESULT_FILE_MAX_CHARS:
            text = ""
        found.append((str(path.relative_to(folder)), str(path), text))
    return tuple(found)


def waits_on_you(*, task: Task, now: datetime) -> bool:
    """True when the next move is Chris's: the task is in Needs you or has a result ready to
    accept, and Chris has not replied since. A reply he sent puts the ball back with the agent;
    an unanswered required question keeps it with him."""
    if task.is_open and open_required(task=task):
        return True
    if unread(task=task):
        return False
    return group_key(task=task, now=now) == GROUP_NEEDS_YOU or task.step == TASK_STEP_IN_REVIEW


def build_row(
    *,
    task: Task,
    now: datetime,
    project_area: str = "",
    autonomy: Autonomy | None = None,
    ended: frozenset[str] = frozenset(),
) -> BoardRow:
    """The board's view of one task; `ended` holds the session ids known to have ended."""
    # Without the rule in force at hand, the row never claims the rule stopped covering it.
    decided = _decided(task=task, autonomy=autonomy, now=now)
    updated = parse_stamp(text=task.updated_at)
    waiting = waits_on_you(task=task, now=now)
    reason = stall_reason(
        task=task, updated=updated, now=now, waits_on_chris=waiting, ended_sessions=ended
    )
    stale = (
        task.step in ACTIVE_STEPS
        and updated is not None
        and now - updated >= timedelta(hours=TASK_STALE_AFTER_HOURS)
    )
    links = (("pull request", task.pr),) if task.pr.startswith(URL_PREFIXES) else ()
    held = "" if task.step in TASK_CLOSED_STEPS else held_commit(task_id=task.task_id)
    return BoardRow(
        task_id=task.task_id,
        title=task.title,
        goal=task.goal,
        ticket=task.ticket,
        step=task.step,
        kind=task.kind,
        size=task.size,
        status=_rule_status(decided=decided) or status_clause(task=task, held_commit=held),
        machine=_machine(owner=task.owner),
        updated_at=task.updated_at,
        age=age_text(then=updated, now=now),
        stale=stale,
        card=task.section(name=TASK_SECTION_CARD),
        card_mark=task.card_mark,
        result=task.section(name=TASK_SECTION_RESULT),
        missing=_missing(task=task),
        questions=_open_questions(task=task),
        pr=task.pr,
        branch=task.branch,
        worktree=task.worktree,
        links=links,
        request=task.request,
        said_at=task.field(key="said_at"),
        said_in=task.field(key="said_in"),
        messages=tuple(
            (message.stamp, message.author, message.text) for message in messages(task=task)
        ),
        unread_count=len(unread(task=task)),
        result_files=_result_files(task_id=task.task_id),
        held_commit=held,
        priority=task.priority,
        due=task.due,
        area=task.area or project_area,
        waiting_on_you=waiting,
        preparing=task.field(key=FIELD_STATE) == STATE_PREPARING,
        about=about_line(task=task),
        problem=problem_text(task=task),
        card_questions=card_questions(card=task.section(name=TASK_SECTION_CARD)),
        receipt=_receipt(task=task),
        briefs=tuple(brief.as_dict() for brief in open_briefs(task=task)),
        stalled=bool(reason) and reason != TASK_STALL_UNTIMED,
        stall_reason=reason,
        last_line=last_line(task=task) if reason else "",
        finished_at=_finished_text(task=task),
        stall_key=stall_key(task=task, reason=reason),
        owner_ended=task.is_open and owner_session(task=task) in ended,
        resumable=bool(reason) and can_resume(task=task),
        decided=decided,
    )


def _finished_text(*, task: Task) -> str:
    finished = finished_at(task=task) if task.step == TASK_STEP_DONE else None
    return finished.isoformat() if finished is not None else ""


def feedback_by_kind(*, tasks: Sequence[Task]) -> tuple[KindFeedback, ...]:
    """Per kind, accepted cards and how many of them have no line under Feedback."""
    accepted: dict[str, int] = {}
    unchanged: dict[str, int] = {}
    for task in tasks:
        if not card_was_accepted(task=task):
            continue
        kind = task.kind or TASK_UNSET
        accepted[kind] = accepted.get(kind, 0) + 1
        if not _has_feedback(task=task):
            unchanged[kind] = unchanged.get(kind, 0) + 1
    return tuple(
        KindFeedback(kind=kind, accepted=count, unchanged=unchanged.get(kind, 0))
        for kind, count in sorted(accepted.items())
    )


def _done_sort_key(row: BoardRow) -> str:
    return row.updated_at


def summarize_project(*, project: Project, tasks: Sequence[Task], now: datetime) -> ProjectSummary:
    """One project's dashboard line: its own fields, then counts over the tasks filed under it."""
    own = [task for task in tasks if task.goal == project.slug and task.step != TASK_STEP_DROPPED]
    done = [task for task in own if task.step == TASK_STEP_DONE]
    return ProjectSummary(
        slug=project.slug,
        name=project.name,
        area=project.area or "",
        priority=project.priority or "",
        target=project.target or "",
        linear_project=project.linear_project or "",
        open_count=len(own) - len(done),
        done_count=len(done),
        waiting_count=sum(1 for task in own if waits_on_you(task=task, now=now)),
    )


def _filed_under_registered_slug(*, task: Task, projects: Sequence[Project]) -> Task:
    """The task, with a goal that names a registered project by its name swapped for its slug."""
    if not task.goal or any(project.slug == task.goal for project in projects):
        return task
    wanted = task.goal.casefold()
    for project in projects:
        if project.name.casefold() == wanted:
            return task.with_fields(fields={"goal": project.slug})
    return task


def build_board(
    *,
    tasks: Sequence[Task],
    now: datetime,
    problems: Sequence[str] = (),
    projects: Sequence[Project] = (),
    ended: frozenset[str] = frozenset(),
    notify: dict[str, str] | None = None,
    autonomy: Autonomy | None = None,
) -> Board:
    """Sort tasks into the six groups and count the card metrics. Pure."""
    tasks = [_filed_under_registered_slug(task=task, projects=projects) for task in tasks]
    areas = {project.slug: project.area or "" for project in projects}
    rows: dict[str, list[BoardRow]] = {key: [] for key, _ in GROUP_LABELS}
    for task in tasks:
        key = group_key(task=task, now=now)
        if key is not None:
            rows[key].append(
                build_row(
                    task=task,
                    now=now,
                    project_area=areas.get(task.goal, ""),
                    autonomy=autonomy,
                    ended=ended,
                )
            )
    rows[GROUP_DONE_THIS_WEEK].sort(key=_done_sort_key, reverse=True)
    return Board(
        groups=tuple(
            BoardGroup(key=key, label=label, rows=tuple(rows[key])) for key, label in GROUP_LABELS
        ),
        feedback_by_kind=feedback_by_kind(tasks=tasks),
        tiny_count=sum(1 for task in tasks if task.size == TASK_SIZE_TINY),
        waived_count=sum(1 for task in tasks if task.is_waived),
        total_count=len(tasks),
        problems=tuple(problems),
        projects=tuple(
            summarize_project(project=project, tasks=tasks, now=now) for project in projects
        ),
        untimed_count=sum(
            1 for group in rows.values() for row in group if row.stall_reason == TASK_STALL_UNTIMED
        ),
        notify=dict(notify or {}),
        autonomy=(autonomy or Autonomy()).status(now=now),
    )


def _registered_projects() -> tuple[tuple[Project, ...], tuple[str, ...]]:
    """The registry's projects, or none plus the reason when it cannot be read."""
    from ..registry.store import RegistryError, TomlProjectRegistry

    try:
        return TomlProjectRegistry().all_projects(), ()
    except (RegistryError, OSError) as error:
        return (), (str(error),)


def _named_machines(*, text: str) -> tuple[str, ...]:
    """Every machine the settings name: the shared `enabled_on`, then each machine entry and
    the machines it enables, before any one machine's override is applied."""
    from ..taskrun.config import _strings

    raw = json.loads(text)
    if not isinstance(raw, dict):
        return ()
    named = list(_strings(value=raw.get("enabled_on")))
    entries = raw.get("machines")
    for machine, entry in (entries if isinstance(entries, dict) else {}).items():
        # Kept exact: it is the key the machine's own entry is looked up by.
        named.append(machine)
        if isinstance(entry, dict):
            named.extend(_strings(value=entry.get("enabled_on")))
    return tuple(dict.fromkeys(named))


def _runner_view(*, text: str) -> RunnerConfig | None:
    """The settings as the first named machine sees them whose own entry enables it. A
    machine whose settings cannot be read here (its paths, say) is passed over."""
    from ..taskrun.config import parse_config

    for machine in _named_machines(text=text):
        try:
            seen = parse_config(text=text, machine=machine)
        except Exception:  # noqa: BLE001, S112
            continue
        if machine in seen.enabled_on:
            return seen
    return None


def local_autonomy() -> Autonomy:
    """The autonomy rule as the runner sees it, not as this machine does, whose own entry may
    differ. Or why there is none."""
    from ..taskrun.config import config_path, load_config

    try:
        config = load_config()
        if config is not None and not config.is_enabled_here:
            text = config_path().read_text(encoding="utf-8")
            config = _runner_view(text=text)
            if config is None:
                return Autonomy(problem="no machine in the runner settings runs the runner")
    except Exception as problem:  # noqa: BLE001
        # The board shows without the rule rather than not at all.
        return Autonomy(problem=f"the runner settings cannot be read: {problem}")
    if config is None:
        return Autonomy(problem="this machine has no runner settings")
    return config.autonomy


def load_board(*, now: datetime | None = None) -> Board:
    """The board over the tasks dir, with unreadable task files listed as problems."""
    from ..task.store import TaskStore

    store = TaskStore()
    projects, registry_problems = _registered_projects()
    return build_board(
        tasks=store.all(),
        now=now or datetime.now().astimezone(),
        problems=(*(str(problem) for problem in store.problems()), *registry_problems),
        projects=projects,
        ended=ended_sessions(now=now or datetime.now().astimezone()),
        notify=_notify_status(),
        autonomy=local_autonomy(),
    )


def _notify_status() -> dict[str, str]:
    """When the last message went out and the last failure, for the board to show."""
    from ..notify.state import load_state, notify_state_path

    return load_state(path=notify_state_path()).status()


__all__ = [
    "GROUP_LABELS",
    "Board",
    "BoardGroup",
    "BoardRow",
    "KindFeedback",
    "ProjectSummary",
    "age_text",
    "build_board",
    "build_row",
    "card_was_accepted",
    "checklist",
    "feedback_by_kind",
    "group_key",
    "load_board",
    "parse_stamp",
    "status_clause",
    "summarize_project",
    "waits_on_you",
]
