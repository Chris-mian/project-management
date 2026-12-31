"""Read what a finished run printed and write it onto the task."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from ..constants import (
    TASK_CLOSED_STEPS,
    TASK_KINDS,
    TASK_MAX_TITLE_CHARS,
    TASK_PRE_GO_STEPS,
    TASK_SECTION_CARD,
    TASK_SECTION_RESULT,
    TASK_SIZE_BIG,
    TASK_STEP_CARD_READY,
    TASK_STEP_GO,
    TASK_STEP_IN_REVIEW,
    TASK_STEP_NEEDS_YOU,
    TASK_STEP_SAVED,
    TASK_STEP_WORKING,
    TASK_UNSET,
)
from ..task import _apply_answer, _apply_ask
from ..task.decision_briefs import BriefParts
from ..task.messages import MESSAGES_READ_FIELD
from ..task.model import Task
from ..task.store import TaskStore
from .api import has_new_claim, is_card_run_unwanted
from .autonomy import intake_of
from .closing import with_rule_result
from .constants import (
    CARD_SIZES,
    FAILURE_DETAIL_MAX_CHARS,
    FIELD_BACKLOG,
    FIELD_INTAKE,
    FIELD_PREPARED_BY,
    FIELD_READ_BEFORE,
    FIELD_REPO,
    FIELD_RUN,
    FIELD_SESSION,
    FIELD_STATE,
    GO_BY_SESSION,
    OUTCOME_DONE,
    OUTCOMES,
    PREPARED_BY_RUNNER,
    RUN_BACKGROUND,
)
from .state import Run

CARD_FAILED_OPENING = "The card could not be prepared in the background:"
CARD_FAILED_ANSWER = "a later try wrote the card"
CARD_CLAIMED_ANSWER = "a session has the card"
CARD_FAILED_QUESTION = CARD_FAILED_OPENING + " {detail} Reply on this task to have it tried again."
HARD_STOP_OPENING = "A hard stop kept the background run from doing this:"
HARD_STOP_QUESTION = (
    HARD_STOP_OPENING + " {what}. If it should happen, do it yourself, then reply on this task."
)
# What a card run may ask before go.
CARD_QUESTION_OPENINGS = (CARD_FAILED_OPENING, HARD_STOP_OPENING)
WORK_FAILED_QUESTION = (
    "The background run stopped before it finished: {detail} "
    "Reply on this task to have it continue."
)
WORK_BLOCKED_QUESTION = "The background run stopped and needs you; see the result so far."
NO_OUTPUT_DETAIL = "the run ended without printing a result."
URL_PREFIXES = ("https://", "http://")


@dataclass(frozen=True, slots=True)
class RunOutput:
    """What one run printed, parsed. `detail` says what went wrong when `is_ok` is false."""

    is_ok: bool
    structured: dict[str, object] = field(default_factory=dict)
    detail: str = ""
    cost_usd: float | None = None


def _short(*, text: str) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= FAILURE_DETAIL_MAX_CHARS else flat[:FAILURE_DETAIL_MAX_CHARS] + "…"


def _last_error_line(*, run: Run) -> str:
    try:
        lines = Path(run.error_path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return next((line.strip() for line in reversed(lines) if line.strip()), "")


def read_output(*, run: Run) -> RunOutput:
    """Parse the run's JSON result. Anything unexpected is a failure with a reason."""
    try:
        raw = json.loads(Path(run.output_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return RunOutput(
            is_ok=False, detail=_short(text=_last_error_line(run=run) or NO_OUTPUT_DETAIL)
        )
    if not isinstance(raw, dict):
        return RunOutput(is_ok=False, detail=NO_OUTPUT_DETAIL)
    cost = raw.get("total_cost_usd")
    cost_usd = float(cost) if isinstance(cost, (int, float)) else None
    structured = raw.get("structured_output")
    if raw.get("is_error") or not isinstance(structured, dict):
        said = raw.get("result") if isinstance(raw.get("result"), str) else ""
        return RunOutput(
            is_ok=False, detail=_short(text=said or NO_OUTPUT_DETAIL), cost_usd=cost_usd
        )
    return RunOutput(is_ok=True, structured=structured, cost_usd=cost_usd)


def _cost_note(*, output: RunOutput) -> str:
    return f" (${output.cost_usd:.2f})" if output.cost_usd is not None else ""


def _text(*, structured: dict[str, object], key: str) -> str:
    value = structured.get(key)
    return value.strip() if isinstance(value, str) else ""


def _cleared(*, task: Task) -> Task:
    return task.with_fields(fields={FIELD_STATE: ""})


def card_problem(*, structured: dict[str, object]) -> str | None:
    """Why this is not a usable card, or None."""
    if not _text(structured=structured, key="card"):
        return "the run returned no card text."
    if (
        _text(structured=structured, key="kind") not in TASK_KINDS
        or _text(structured=structured, key="kind") == TASK_UNSET
    ):
        return "the run named no known kind of task."
    if _text(structured=structured, key="size") not in CARD_SIZES:
        return "the run did not say whether the task is small or big."
    return None


def _closable_openings(*, task: Task) -> tuple[str, ...]:
    """How the questions start that go once a session has the task. After go a hard stop is
    about the work."""
    return (CARD_FAILED_OPENING,) if task.go_by else CARD_QUESTION_OPENINGS


def has_failed_card(*, task: Task) -> bool:
    """Whether the task still asks about a card that could not be written."""
    return any(
        not is_answered and question.startswith(CARD_FAILED_OPENING)
        for is_answered, question in task.questions()
    )


def _with_answered(*, task: Task, openings: tuple[str, ...], answer: str) -> Task:
    """Every open question that starts with one of `openings`, answered."""
    for number, (is_answered, question) in enumerate(task.questions(), start=1):
        if not is_answered and question.startswith(openings):
            task = _apply_answer(task=task, number=number, answer=answer)
    return task


def _step_without_failure(*, task: Task) -> str:
    """Where a task stands once the failed card it waited on no longer matters."""
    if task.go_by:
        # Approved on the board, and no work run has had it yet: still to be started.
        is_to_start = not task.go_by.startswith(GO_BY_SESSION) and not task.field(key=FIELD_SESSION)
        return TASK_STEP_GO if is_to_start else TASK_STEP_WORKING
    if task.owner and task.size != TASK_SIZE_BIG:
        return TASK_STEP_WORKING
    return TASK_STEP_CARD_READY if task.has_card else TASK_STEP_SAVED


def _dropped(*, task: Task, event: str) -> Task:
    """The task as the session has it: no card from the run, no question about one, and the
    messages the run was given unread again."""
    openings = _closable_openings(task=task)
    was_waiting = task.step == TASK_STEP_NEEDS_YOU
    task = _with_answered(task=task, openings=openings, answer=CARD_CLAIMED_ANSWER)
    if was_waiting and not task.open_question_count:
        task = task.with_fields(fields={"step": _step_without_failure(task=task)})
    read_before = task.field(key=FIELD_READ_BEFORE)
    fields: dict[str, object] = {FIELD_READ_BEFORE: ""}
    if read_before:
        fields[MESSAGES_READ_FIELD] = read_before
    return _cleared(task=task).with_fields(fields=fields).with_log_entry(event=event)


def has_leftovers(*, task: Task) -> bool:
    """Whether a session has claimed the task and something of the runner's card runs is still
    on it: a question, messages only the runner was given, or a wait for a card it no longer
    writes, its question already answered. However those runs ended, and whichever side synced
    last, whoever goes on with the task is owed all three."""
    if not has_new_claim(task=task) or task.field(key=FIELD_STATE):
        return False
    is_waiting_on_nothing = (
        task.step == TASK_STEP_NEEDS_YOU and not task.go_by and not task.open_question_count
    )
    openings = _closable_openings(task=task)
    return (
        is_waiting_on_nothing
        or bool(task.field(key=FIELD_READ_BEFORE))
        or any(not done and question.startswith(openings) for done, question in task.questions())
    )


def settle_leftovers(*, store: TaskStore, task_id: str) -> Task:
    """Close the runner's questions about the card and give its messages back, once."""

    def change(task: Task) -> Task:
        if not has_leftovers(task=task):
            return task
        return _dropped(task=task, event="card run closed: a session has the task")

    return store.edit(task_id=task_id, message="card run closed", change=change)


def _with_card(*, task: Task, output: RunOutput) -> Task:
    structured = output.structured
    if task.step == TASK_STEP_NEEDS_YOU and not task.go_by:
        # The try before this one failed or hit a hard stop, and asked him about it. His reply
        # and this card settle that.
        task = _with_answered(
            task=task,
            openings=CARD_QUESTION_OPENINGS,
            answer=CARD_FAILED_ANSWER,
        )
        # He replied to get this card, so it waits on him like any he asked for.
        task = task.with_fields(fields={"step": TASK_STEP_CARD_READY, FIELD_BACKLOG: ""})
    fields: dict[str, object] = {
        "kind": _text(structured=structured, key="kind"),
        "size": _text(structured=structured, key="size"),
        FIELD_REPO: _text(structured=structured, key="repo"),
        FIELD_PREPARED_BY: PREPARED_BY_RUNNER,
        FIELD_RUN: RUN_BACKGROUND,
        FIELD_STATE: "",
    }
    if not task.field(key=FIELD_INTAKE) and not task.has_card:
        # Written at the first card only, before the card run's own kind and project replace
        # the filed ones. A card written before this was recorded never gets an intake.
        fields[FIELD_INTAKE] = intake_of(task=task)
    title = " ".join(_text(structured=structured, key="title").split())[:TASK_MAX_TITLE_CHARS]
    if title:
        fields["title"] = title
    goal = _text(structured=structured, key="goal")
    if goal and not task.goal:
        fields["goal"] = goal
    if task.step in TASK_PRE_GO_STEPS:
        # Background work always waits for a go, whatever the size.
        fields["step"] = TASK_STEP_CARD_READY
    return (
        task.with_section(name=TASK_SECTION_CARD, text=_text(structured=structured, key="card"))
        .with_fields(fields=fields)
        .with_log_entry(event=f"card prepared in the background{_cost_note(output=output)}")
    )


def _failed(*, task: Task, question: str, detail: str, event: str) -> Task:
    task = _cleared(task=task).with_fields(fields={FIELD_RUN: RUN_BACKGROUND})
    if task.step in TASK_CLOSED_STEPS:
        return task.with_log_entry(event=event)
    return _apply_ask(task=task, question=question.format(detail=detail)).with_log_entry(
        event=event
    )


def settle_card(*, store: TaskStore, task_id: str, output: RunOutput) -> Task:
    """File the prepared card, or say on the task why there is none."""
    problem = None if output.is_ok else output.detail
    if output.is_ok:
        problem = card_problem(structured=output.structured)

    def change(task: Task) -> Task:
        if is_card_run_unwanted(task=task):
            return _dropped(task=task, event="card dropped: a session has the task")
        if problem is not None:
            return _failed(
                task=task,
                question=CARD_FAILED_QUESTION,
                detail=problem,
                event="background card preparation failed",
            )
        if task.step in TASK_CLOSED_STEPS:
            return _cleared(task=task).with_log_entry(event="card arrived after the task closed")
        return _with_card(task=task, output=output)

    return store.edit(task_id=task_id, message="background card", change=change)


def _with_result(*, task: Task, output: RunOutput) -> Task:
    structured = output.structured
    result = _text(structured=structured, key="result")
    task = _cleared(task=task)
    if result:
        task = task.with_section(name=TASK_SECTION_RESULT, text=result)
    pr_url = _text(structured=structured, key="pr_url")
    if pr_url.startswith(URL_PREFIXES):
        task = task.with_fields(fields={"pr": pr_url})
    if task.step in TASK_CLOSED_STEPS:
        return task.with_log_entry(event="result arrived after the task closed")
    asked = asked_questions(raw=structured.get("questions"))
    is_done = _text(structured=structured, key="outcome") == OUTCOME_DONE
    if is_done and not any(parts.required for _, parts in asked):
        return task.with_fields(fields={"step": TASK_STEP_IN_REVIEW}).with_log_entry(
            event=f"background run finished{_cost_note(output=output)}"
        )
    if is_done:
        asked = [(question, parts) for question, parts in asked if parts.required]
    for question, parts in asked or [(WORK_BLOCKED_QUESTION, BriefParts())]:
        task = _apply_ask(task=task, question=question, parts=parts)
    return task.with_log_entry(event=f"background run stopped{_cost_note(output=output)}")


def _asked_one(*, item: object) -> tuple[str, BriefParts] | None:
    """One question from run output: a plain string (older runs) or a brief object."""
    if isinstance(item, str):
        return (item, BriefParts()) if item.strip() else None
    if not isinstance(item, dict) or not str(item.get("question") or "").strip():
        return None
    options = item.get("options")
    return str(item["question"]), BriefParts(
        recommendation=str(item.get("recommendation") or ""),
        options=tuple(str(o) for o in options) if isinstance(options, list) else (),
        if_wrong=str(item.get("if_wrong") or ""),
        blocks=str(item.get("blocks") or ""),
        details=str(item.get("details") or ""),
        required=item.get("required") is True,
    )


def asked_questions(*, raw: object) -> list[tuple[str, BriefParts]]:
    """The run's questions with their brief parts; anything unreadable is skipped."""
    items = raw if isinstance(raw, list) else []
    return [found for item in items if (found := _asked_one(item=item)) is not None]


def settle_work(*, store: TaskStore, task_id: str, output: RunOutput) -> Task:
    """File the run's result: in review when done, waiting on Chris otherwise."""
    is_usable = output.is_ok and _text(structured=output.structured, key="outcome") in OUTCOMES

    def change(task: Task) -> Task:
        if not is_usable:
            return with_rule_result(
                has_result=False,
                task=_failed(
                    task=task,
                    question=WORK_FAILED_QUESTION,
                    detail=output.detail or NO_OUTPUT_DETAIL,
                    event="background run failed",
                )
            )
        # A result that came with any question, required or not, is not one to close quietly.
        has_result = bool(_text(structured=output.structured, key="result").strip()) and not (
            asked_questions(raw=output.structured.get("questions"))
        )
        return with_rule_result(task=_with_result(task=task, output=output), has_result=has_result)

    return store.edit(task_id=task_id, message="background result", change=change)


def settle_failure(
    *,
    store: TaskStore,
    task_id: str,
    is_card: bool,
    detail: str,
    fields: dict[str, object] | None = None,
) -> Task:
    """Say on the task that its run could not start, or was stopped. `fields` are written in the
    same edit, so the failure is never on file without them."""
    question = CARD_FAILED_QUESTION if is_card else WORK_FAILED_QUESTION
    event = f"background run failed: {detail}"

    def change(task: Task) -> Task:
        task = task.with_fields(fields=fields or {})
        if is_card and is_card_run_unwanted(task=task):
            return _dropped(task=task, event=event)
        return _failed(task=task, question=question, detail=detail, event=event)

    return store.edit(task_id=task_id, message="background run failed", change=change)
