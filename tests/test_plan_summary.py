"""The plain-language project summary the dashboard card leads with."""

from __future__ import annotations

import pytest

from spine.constants import PLAN_DECISION_HEADLINE_CHARS, PLAN_MAX_OPEN_QUESTIONS
from spine.plan.model import ItemStatus, Milestone, PlanState, WorkItem
from spine.plan.summary import (
    NO_PLAN_HEADLINE,
    NO_STAGE_TEXT,
    TREND_MOVING,
    TREND_NO_CHANGE,
    TREND_SCOPE_GREW,
    TREND_SLIPPING,
    TREND_UNKNOWN,
    build_summary,
    decision_from,
    is_resolved,
    still_open,
    trend_from,
)

DOC_ID = "docs:plan"
PROJECT_SLUG = "rbac"


def _item(*, title: str, status: ItemStatus, milestone: str | None = None) -> WorkItem:
    return WorkItem(title=title, status=status, doc_id=DOC_ID, line=1, milestone=milestone)


def _state(*, items: tuple[WorkItem, ...], milestones: tuple[Milestone, ...] = ()) -> PlanState:
    return PlanState(project_slug=PROJECT_SLUG, milestones=milestones, items=items)


def _point(*, remaining: int, item_count: int) -> dict[str, object]:
    return {"remaining": remaining, "item_count": item_count}


class TestResolvedQuestions:
    @pytest.mark.parametrize(
        "question",
        [
            "~~export retention length?~~ 14 days.",
            "  ~~who owns paging?~~ platform.",
        ],
    )
    def test_strikethrough_means_answered(self, question: str) -> None:
        assert is_resolved(question=question) is True

    def test_plain_prose_is_still_open(self) -> None:
        assert is_resolved(question="org naming — placeholder") is False

    def test_answered_questions_are_dropped_from_the_open_list(self) -> None:
        """A struck-through question is a recorded decision, not an open one."""
        asked = (
            "org naming — placeholder",
            "~~export retention length?~~ 14 days.",
            "billing contract",
        )
        assert still_open(questions=asked) == ("org naming — placeholder", "billing contract")

    def test_an_all_answered_section_leaves_nothing_open(self) -> None:
        assert still_open(questions=("~~a?~~ yes", "~~b?~~ no")) == ()


class TestDecisionHeadline:
    def test_cuts_at_a_colon(self) -> None:
        found = decision_from(question="Legacy duplicate-submit race: leave it. Chris's call.")
        assert found.headline == "Legacy duplicate-submit race"

    def test_cuts_at_an_em_dash(self) -> None:
        found = decision_from(question="org naming — placeholder. Confirm before M2.")
        assert found.headline == "org naming"

    def test_cuts_at_a_sentence_end(self) -> None:
        found = decision_from(question="Keep it simple. Everything after is rationale.")
        assert found.headline == "Keep it simple"

    def test_keeps_the_full_prose_as_detail(self) -> None:
        question = "org naming — placeholder. Confirm before M2."
        assert decision_from(question=question).detail == question

    def test_collapses_whitespace_in_the_detail(self) -> None:
        assert decision_from(question="a   b\n  c").detail == "a b c"

    def test_caps_a_long_headline(self) -> None:
        found = decision_from(question="x" * 200)
        assert len(found.headline) == PLAN_DECISION_HEADLINE_CHARS + 1
        assert found.headline.endswith("…")

    def test_a_question_that_is_only_a_separator_keeps_its_text(self) -> None:
        assert decision_from(question=": nothing before it").headline == ": nothing before it"


class TestTrend:
    def test_one_reading_says_nothing(self) -> None:
        assert trend_from(history=(_point(remaining=5, item_count=6),)) == TREND_UNKNOWN

    def test_no_readings_says_nothing(self) -> None:
        assert trend_from(history=()) == TREND_UNKNOWN

    def test_fewer_remaining_is_moving(self) -> None:
        history = (_point(remaining=6, item_count=6), _point(remaining=4, item_count=6))
        assert trend_from(history=history) == TREND_MOVING

    def test_equal_remaining_is_no_change(self) -> None:
        history = (_point(remaining=4, item_count=6), _point(remaining=4, item_count=6))
        assert trend_from(history=history) == TREND_NO_CHANGE

    def test_more_remaining_with_more_items_is_scope_growth(self) -> None:
        history = (_point(remaining=4, item_count=6), _point(remaining=7, item_count=10))
        assert trend_from(history=history) == TREND_SCOPE_GREW

    def test_more_remaining_at_the_same_size_is_slipping(self) -> None:
        history = (_point(remaining=4, item_count=6), _point(remaining=6, item_count=6))
        assert trend_from(history=history) == TREND_SLIPPING


class TestSummary:
    def test_reports_percent_and_progress(self) -> None:
        state = _state(
            items=(
                _item(title="a", status=ItemStatus.DONE),
                _item(title="b", status=ItemStatus.NOT_STARTED),
                _item(title="c", status=ItemStatus.NOT_STARTED),
                _item(title="d", status=ItemStatus.NOT_STARTED),
            )
        )
        summary = build_summary(state=state)
        assert summary.percent == 25
        assert summary.progress_text == "1 of 4 items done"
        assert summary.headline == "25% done"

    def test_names_the_current_stage_in_the_headline(self) -> None:
        milestone = Milestone(title="Phase 1", ordinal=0, doc_id=DOC_ID, line=1, target="Oct 3")
        state = _state(
            items=(_item(title="a", status=ItemStatus.NOT_STARTED, milestone="Phase 1"),),
            milestones=(milestone,),
        )
        summary = build_summary(state=state)
        assert summary.headline == "0% done, on Phase 1"
        assert summary.stage == "Phase 1 (1 of 1, target Oct 3)"

    def test_says_so_when_no_milestone_is_named(self) -> None:
        state = _state(items=(_item(title="a", status=ItemStatus.NOT_STARTED),))
        assert build_summary(state=state).stage == NO_STAGE_TEXT

    def test_an_empty_plan_says_so_rather_than_claiming_zero_percent(self) -> None:
        assert build_summary(state=_state(items=())).headline == NO_PLAN_HEADLINE

    def test_needs_you_counts_open_questions_and_blocked_work(self) -> None:
        state = _state(
            items=(
                _item(title="stuck", status=ItemStatus.BLOCKED),
                _item(title="fine", status=ItemStatus.DONE),
            )
        )
        summary = build_summary(state=state, open_questions=("a: x", "b: y"))
        assert summary.needs_you == 3
        assert summary.blocked_titles == ("stuck",)

    def test_needs_you_ignores_answered_questions(self) -> None:
        state = _state(items=(_item(title="a", status=ItemStatus.DONE),))
        summary = build_summary(state=state, open_questions=("~~done?~~ yes", "real: thing"))
        assert summary.needs_you == 1

    def test_only_a_few_decisions_are_shown_but_all_are_counted(self) -> None:
        questions = tuple(f"q{index}: detail" for index in range(6))
        summary = build_summary(
            state=_state(items=(_item(title="a", status=ItemStatus.DONE),)),
            open_questions=questions,
        )
        assert len(summary.decisions) == 3
        assert summary.needs_you == 6

    def test_a_truncated_question_list_is_flagged_not_reported_as_exact(self) -> None:
        """At the upstream cap the count is a floor, so the card must show it as 20+."""
        questions = tuple(f"q{index}: detail" for index in range(PLAN_MAX_OPEN_QUESTIONS))
        summary = build_summary(state=_state(items=()), open_questions=questions)
        assert summary.at_question_cap is True

    def test_a_short_question_list_is_not_flagged(self) -> None:
        summary = build_summary(state=_state(items=()), open_questions=("only: one",))
        assert summary.at_question_cap is False

    def test_the_payload_carries_every_field_the_card_reads(self) -> None:
        summary = build_summary(state=_state(items=()))
        for field in (
            "headline",
            "percent",
            "progress_text",
            "stage",
            "trend",
            "needs_you",
            "at_question_cap",
            "decisions",
            "blocked_titles",
        ):
            assert field in summary.as_dict()


class TestStageWhenFinished:
    def test_all_milestones_settled_reads_as_complete_not_unnamed(self) -> None:
        """Both cases give current_milestone None; they must not read the same."""
        from spine.plan.summary import ALL_STAGES_DONE_TEXT

        milestone = Milestone(title="Phase 1", ordinal=0, doc_id=DOC_ID, line=1)
        state = _state(
            items=(_item(title="a", status=ItemStatus.DONE, milestone="Phase 1"),),
            milestones=(milestone,),
        )
        assert build_summary(state=state).stage == ALL_STAGES_DONE_TEXT

    def test_no_milestones_at_all_still_says_none_named(self) -> None:
        state = _state(items=(_item(title="a", status=ItemStatus.DONE),))
        assert build_summary(state=state).stage == NO_STAGE_TEXT
