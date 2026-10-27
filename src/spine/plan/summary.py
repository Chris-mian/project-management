"""The plain-language read on a project, for someone who is not in the code."""

from __future__ import annotations

from dataclasses import dataclass

from ..constants import (
    PERCENT_MULTIPLIER,
    PLAN_DECISION_HEADLINE_CHARS,
    PLAN_DECISION_SEPARATORS,
    PLAN_MAX_DECISIONS_SHOWN,
    PLAN_MAX_OPEN_QUESTIONS,
    PLAN_RESOLVED_QUESTION_MARK,
)
from .model import PlanState

NO_PLAN_HEADLINE = "No plan documents yet"
NO_STAGE_TEXT = "No milestone named yet"
ALL_STAGES_DONE_TEXT = "All milestones complete"
ELLIPSIS = "…"

TREND_MOVING = "moving"
TREND_SLIPPING = "slipping"
TREND_SCOPE_GREW = "scope grew"
TREND_NO_CHANGE = "no change"
TREND_UNKNOWN = ""


def is_resolved(*, question: str) -> bool:
    """Whether a question has been struck through, which marks it answered."""
    return question.lstrip().startswith(PLAN_RESOLVED_QUESTION_MARK)


def still_open(*, questions: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(question for question in questions if not is_resolved(question=question))


@dataclass(frozen=True, slots=True)
class Decision:
    """One open question as a short headline, with its full prose kept alongside."""

    headline: str
    detail: str

    def as_dict(self) -> dict[str, object]:
        return {"headline": self.headline, "detail": self.detail}


def _cut_at_first_separator(*, text: str) -> str:
    positions = [text.find(mark) for mark in PLAN_DECISION_SEPARATORS]
    found = [at for at in positions if at > 0]
    return text[: min(found)] if found else text


def decision_from(*, question: str) -> Decision:
    """A question shortened to the thing being decided, not the argument for it."""
    cleaned = " ".join(question.split())
    headline = _cut_at_first_separator(text=cleaned).strip()
    if len(headline) > PLAN_DECISION_HEADLINE_CHARS:
        headline = headline[:PLAN_DECISION_HEADLINE_CHARS].rstrip() + ELLIPSIS
    return Decision(headline=headline or cleaned, detail=cleaned)


def trend_from(*, history: tuple[dict[str, object], ...]) -> str:
    """Which way the remaining work moved between the last two readings."""
    if len(history) < 2:
        return TREND_UNKNOWN
    previous, latest = history[-2], history[-1]
    remaining_before = int(previous.get("remaining", 0))
    remaining_now = int(latest.get("remaining", 0))
    if remaining_now < remaining_before:
        return TREND_MOVING
    if remaining_now == remaining_before:
        return TREND_NO_CHANGE
    if int(latest.get("item_count", 0)) > int(previous.get("item_count", 0)):
        return TREND_SCOPE_GREW
    return TREND_SLIPPING


def _stage_text(*, state: PlanState) -> str:
    """The stage line, distinguishing "no milestones" from "all of them done"."""
    current = state.current_milestone
    if current is None:
        return ALL_STAGES_DONE_TEXT if state.milestones else NO_STAGE_TEXT
    position = f"{current.ordinal + 1} of {len(state.milestones)}"
    target = f", target {current.target}" if current.target else ""
    return f"{current.title} ({position}{target})"


def percent_done(*, state: PlanState) -> int:
    if not state.items:
        return 0
    return round(state.done_count / len(state.items) * PERCENT_MULTIPLIER)


@dataclass(frozen=True, slots=True)
class PlanSummary:
    """What a project lead needs before deciding whether to look closer."""

    headline: str
    percent: int
    progress_text: str
    stage: str
    trend: str
    needs_you: int
    decisions: tuple[Decision, ...]
    blocked_titles: tuple[str, ...]
    at_question_cap: bool = False

    def as_dict(self) -> dict[str, object]:
        return {
            "headline": self.headline,
            "percent": self.percent,
            "progress_text": self.progress_text,
            "stage": self.stage,
            "trend": self.trend,
            "needs_you": self.needs_you,
            "at_question_cap": self.at_question_cap,
            "decisions": [decision.as_dict() for decision in self.decisions],
            "blocked_titles": list(self.blocked_titles),
        }


def _headline(*, state: PlanState, percent: int) -> str:
    if not state.has_plan:
        return NO_PLAN_HEADLINE
    current = state.current_milestone
    if current is None:
        return f"{percent}% done"
    return f"{percent}% done, on {current.title}"


def build_summary(
    *,
    state: PlanState,
    open_questions: tuple[str, ...] = (),
    history: tuple[dict[str, object], ...] = (),
) -> PlanSummary:
    """One glance at a project: how far along, what stage, what needs a person.

    `at_question_cap` says the question list was truncated upstream, so `needs_you`
    is a floor rather than an exact count and should read as "20+".
    """
    unanswered = still_open(questions=open_questions)
    decisions = tuple(decision_from(question=question) for question in unanswered)
    blocked = tuple(item.title for item in state.blocked)
    percent = percent_done(state=state)
    return PlanSummary(
        headline=_headline(state=state, percent=percent),
        percent=percent,
        progress_text=f"{state.done_count} of {len(state.items)} items done",
        stage=_stage_text(state=state),
        trend=trend_from(history=history),
        needs_you=len(decisions) + len(blocked),
        decisions=decisions[:PLAN_MAX_DECISIONS_SHOWN],
        blocked_titles=blocked,
        at_question_cap=len(open_questions) >= PLAN_MAX_OPEN_QUESTIONS,
    )
