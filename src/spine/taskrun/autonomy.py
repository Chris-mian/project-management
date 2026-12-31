"""Autonomy by rule: which work the runner may start with no go from its owner.

The rule is written by the owner in the runner settings, never by a model. Without an
`autonomy` block, or with one that cannot be read, every task waits for a go as before.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from ..constants import TASK_STEP_CARD_READY, TASK_UNSET
from ..task.decision_briefs import open_briefs
from ..task.messages import AUTHOR_YOU, add_message, unread
from ..task.model import InvalidTaskValueError, Task, now_stamp
from .api import has_new_claim, is_runner_carried
from .constants import (
    AUTONOMY_ALLOWED_KINDS,
    AUTONOMY_DEFAULT_CLOSE_DAYS,
    AUTONOMY_DEFAULT_KINDS,
    AUTONOMY_KEY,
    AUTONOMY_MAX_CLOSE_DAYS,
    FIELD_BACKLOG,
    FIELD_CLOSED_SEEN,
    FIELD_GRANTED_BY,
    FIELD_GRANTED_CARD,
    FIELD_GRANTED_SEEN,
    FIELD_INTAKE,
    INTAKE_TEMPLATE,
    REVERSAL_MESSAGE,
    REVERSIBLE_STEPS,
)


@dataclass(frozen=True, slots=True)
class AutonomyRule:
    """The projects and kinds of work that may start without a go, and until when."""

    projects: tuple[str, ...]
    kinds: tuple[str, ...] = AUTONOMY_DEFAULT_KINDS
    # Empty: no end. Otherwise an ISO stamp after which the rule is off.
    until: str = ""
    close_after_days: int = AUTONOMY_DEFAULT_CLOSE_DAYS

    def is_on(self, *, now: datetime) -> bool:
        return not self.until or now < datetime.fromisoformat(self.until)

    def covers(self, *, project: str, kind: str, now: datetime) -> str:
        """Empty when the rule lets this work start now; otherwise why it does not."""
        if not self.is_on(now=now):
            return f"the autonomy rule ended at {self.until}"
        if project not in self.projects:
            return f"autonomy is not on for project {project or '(none)'}"
        if kind not in self.kinds:
            return f"autonomy does not cover {kind or 'unset'} work"
        return ""


@dataclass(frozen=True, slots=True)
class Autonomy:
    """The rule in force, or None with why: no block, or a block that cannot be used."""

    rule: AutonomyRule | None = None
    problem: str = ""

    def status(self, *, now: datetime) -> str:
        """One line for the board."""
        if self.rule is None:
            return (
                f"Autonomy is off: {self.problem or 'the runner settings have no autonomy block'}."
            )
        if not self.rule.is_on(now=now):
            return f"Autonomy is off: the rule ended at {self.rule.until}."
        until = f" until {self.rule.until}" if self.rule.until else ""
        return (
            f"Autonomy is on for {', '.join(self.rule.projects)}{until}: "
            f"{', '.join(self.rule.kinds)} work starts without a go."
        )


def _names(*, value: object, key: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"autonomy.{key} must be a list of names")
    names = tuple(item.strip() for item in value if item.strip())
    if not names:
        raise ValueError(f"autonomy.{key} is empty")
    return names


def _kinds(*, value: object) -> tuple[str, ...]:
    if value is None:
        return AUTONOMY_DEFAULT_KINDS
    kinds = _names(value=value, key="kinds")
    refused = [kind for kind in kinds if kind not in AUTONOMY_ALLOWED_KINDS]
    if refused:
        allowed = ", ".join(AUTONOMY_ALLOWED_KINDS)
        raise ValueError(f"autonomy cannot cover {', '.join(refused)} work (only {allowed})")
    return kinds


def _until(*, value: object) -> str:
    """The end stamp. Its offset is required, so every machine reads the same moment."""
    if value is None:
        return ""
    try:
        end = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        end = None
    if end is None or end.tzinfo is None:
        raise ValueError("autonomy.until must be a date and time with its offset")
    return value


def _close_days(*, value: object) -> int:
    if value is None:
        return AUTONOMY_DEFAULT_CLOSE_DAYS
    if (
        not isinstance(value, int)
        or isinstance(value, bool)
        or not 1 <= value <= AUTONOMY_MAX_CLOSE_DAYS
    ):
        raise ValueError(
            f"autonomy.close_after_days must be a whole number of days, 1 to {AUTONOMY_MAX_CLOSE_DAYS}"
        )
    return value


def parse_autonomy(*, raw: dict[str, object]) -> Autonomy:
    """The autonomy block of the settings as this machine sees them. A problem switches
    autonomy off and says why; it never switches the runner off."""
    block = raw.get(AUTONOMY_KEY)
    if block is None:
        return Autonomy()
    if not isinstance(block, dict):
        return Autonomy(problem="the autonomy block is not an object")
    try:
        rule = AutonomyRule(
            projects=_names(value=block.get("projects"), key="projects"),
            kinds=_kinds(value=block.get("kinds")),
            until=_until(value=block.get("until")),
            close_after_days=_close_days(value=block.get("close_after_days")),
        )
    except ValueError as problem:
        return Autonomy(problem=str(problem))
    return Autonomy(rule=rule)


def intake_of(*, task: Task) -> str:
    """The intake line for the task as it stands: its kind and project before any card run."""
    kind = task.kind if task.kind and task.kind != TASK_UNSET else TASK_UNSET
    return INTAKE_TEMPLATE.format(kind=kind, goal=task.goal)


def is_owner_filed(*, task: Task) -> bool:
    """Whether the task's kind and project are the ones it was filed with, not a card run's."""
    recorded = task.field(key=FIELD_INTAKE)
    return bool(recorded) and recorded == intake_of(task=task)


def _card_asks(*, task: Task) -> bool:
    """Whether the card asks anything, read as the board reads its Open questions."""
    from ..taskboard.board import card_questions

    return bool(card_questions(card=task.card))


def _waits_on_owner(*, task: Task, has_session: bool) -> str:
    """Why the task needs its owner whatever the rule says; empty when nothing does."""
    if task.go_by or not task.has_card or task.step != TASK_STEP_CARD_READY:
        return "it is not a card waiting for a go"
    if has_session or has_new_claim(task=task) or not is_runner_carried(task=task):
        return "a session has the task"
    if task.field(key=FIELD_BACKLOG):
        return "nobody handed the task to the runner"
    if open_briefs(task=task) or _card_asks(task=task) or unread(task=task):
        return "the task has an open question or an unread message"
    if not is_owner_filed(task=task):
        return "its kind or project was chosen by a card run, not when it was filed"
    return ""


def rule_start_refusal(*, task: Task, autonomy: Autonomy, has_session: bool, now: datetime) -> str:
    """Empty when the rule starts this task now with no go; otherwise why it does not."""
    if autonomy.rule is None:
        return autonomy.problem or "autonomy is off"
    return _waits_on_owner(task=task, has_session=has_session) or autonomy.rule.covers(
        project=task.goal, kind=task.kind, now=now
    )


def is_rule_started(*, task: Task) -> bool:
    """Whether the work on the current card was started by the rule, with no go on file."""
    granted = task.field(key=FIELD_GRANTED_CARD)
    return bool(granted) and granted == task.card_mark and not task.go_by


def rule_resume_refusal(*, task: Task, autonomy: Autonomy, now: datetime) -> str:
    """Empty when the rule still covers resuming rule-started work; otherwise why not."""
    if not is_rule_started(task=task):
        return "the rule did not start this card"
    if autonomy.rule is None:
        return autonomy.problem or "autonomy is off"
    if not is_owner_filed(task=task):
        return "its kind or project changed since it was filed"
    return autonomy.rule.covers(project=task.goal, kind=task.kind, now=now)


def mark_decided(*, task: Task, reverse: bool) -> Task:
    """The owner has seen what the rule started; with `reverse`, he also asks for it undone,
    as a message the work resumes on."""
    if not task.field(key=FIELD_GRANTED_BY):
        raise InvalidTaskValueError(f"{task.task_id} was not started by the autonomy rule")
    if reverse and (not is_rule_started(task=task) or task.step not in REVERSIBLE_STEPS):
        raise InvalidTaskValueError(
            f"{task.task_id} is not work the rule has under way: reply on the task instead"
        )
    if reverse:
        task = add_message(task=task, author=AUTHOR_YOU, text=REVERSAL_MESSAGE)
    event = "reversal asked of work the rule started" if reverse else "rule start seen"
    seen = now_stamp()
    return task.with_fields(
        fields={FIELD_GRANTED_SEEN: seen, FIELD_CLOSED_SEEN: seen}
    ).with_log_entry(event=event)
