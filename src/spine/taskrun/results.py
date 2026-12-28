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
    TASK_STEP_CARD_READY,
    TASK_STEP_IN_REVIEW,
    TASK_STEP_NEEDS_YOU,
    TASK_UNSET,
)
from ..task import _apply_answer, _apply_ask
from ..task.model import Task
from ..task.store import TaskStore
from .constants import (
    BACKLOG_TAKEN,
    BACKLOG_YES,
    CARD_SIZES,
    FAILURE_DETAIL_MAX_CHARS,
    FIELD_BACKLOG,
    FIELD_PREPARED_BY,
    FIELD_REPO,
    FIELD_RUN,
    FIELD_STATE,
    OUTCOME_DONE,
    OUTCOMES,
    PREPARED_BY_RUNNER,
    RUN_BACKGROUND,
)
from .state import Run

CARD_FAILED_OPENING = "The card could not be prepared in the background:"
CARD_FAILED_ANSWER = "a later try wrote the card"
CARD_FAILED_QUESTION = CARD_FAILED_OPENING + " {detail} Reply on this task to have it tried again."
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


def has_failed_card(*, task: Task) -> bool:
    """Whether the task still asks about a card that could not be written."""
    return any(
        not is_answered and question.startswith(CARD_FAILED_OPENING)
        for is_answered, question in task.questions()
    )


def _is_taken_back(*, task: Task, is_backlog_run: bool) -> bool:
    """Whether a session took the task while the runner was writing its card. Starting a run
    sets the mark to yes or clears it, so any other value was written since."""
    mark = task.field(key=FIELD_BACKLOG)
    return mark == BACKLOG_TAKEN or (is_backlog_run and mark != BACKLOG_YES)


def _with_card(*, task: Task, output: RunOutput) -> Task:
    structured = output.structured
    if task.step == TASK_STEP_NEEDS_YOU and not task.go_by:
        # The try before this one failed and asked him about it. That is settled now.
        for number, (is_answered, question) in enumerate(task.questions(), start=1):
            if not is_answered and question.startswith(CARD_FAILED_OPENING):
                task = _apply_answer(task=task, number=number, answer=CARD_FAILED_ANSWER)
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


def settle_card(
    *, store: TaskStore, task_id: str, output: RunOutput, is_backlog_run: bool = False
) -> Task:
    """File the prepared card, or say on the task why there is none."""
    problem = None if output.is_ok else output.detail
    if output.is_ok:
        problem = card_problem(structured=output.structured)

    def change(task: Task) -> Task:
        if _is_taken_back(task=task, is_backlog_run=is_backlog_run):
            return _cleared(task=task).with_log_entry(event="card dropped: a session has the task")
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
    if _text(structured=structured, key="outcome") == OUTCOME_DONE:
        return task.with_fields(fields={"step": TASK_STEP_IN_REVIEW}).with_log_entry(
            event=f"background run finished{_cost_note(output=output)}"
        )
    raw_questions = structured.get("questions")
    questions = [
        " ".join(question.split())
        for question in (raw_questions if isinstance(raw_questions, list) else [])
        if isinstance(question, str) and question.strip()
    ] or [WORK_BLOCKED_QUESTION]
    for question in questions:
        task = _apply_ask(task=task, question=question)
    return task.with_log_entry(event=f"background run stopped{_cost_note(output=output)}")


def settle_work(*, store: TaskStore, task_id: str, output: RunOutput) -> Task:
    """File the run's result: in review when done, waiting on Chris otherwise."""
    is_usable = output.is_ok and _text(structured=output.structured, key="outcome") in OUTCOMES

    def change(task: Task) -> Task:
        if not is_usable:
            return _failed(
                task=task,
                question=WORK_FAILED_QUESTION,
                detail=output.detail or NO_OUTPUT_DETAIL,
                event="background run failed",
            )
        return _with_result(task=task, output=output)

    return store.edit(task_id=task_id, message="background result", change=change)


def settle_failure(
    *,
    store: TaskStore,
    task_id: str,
    is_card: bool,
    detail: str,
    fields: dict[str, object] | None = None,
    is_backlog_run: bool = False,
) -> Task:
    """Say on the task that its run could not start, or was stopped. `fields` are written in the
    same edit, so the failure is never on file without them; they come with a run that never
    started, which no session can have taken the task from."""
    question = CARD_FAILED_QUESTION if is_card else WORK_FAILED_QUESTION
    event = f"background run failed: {detail}"

    def change(task: Task) -> Task:
        if is_card and fields is None and _is_taken_back(task=task, is_backlog_run=is_backlog_run):
            return _cleared(task=task).with_log_entry(event=event)
        failed = _failed(task=task, question=question, detail=detail, event=event)
        return failed.with_fields(fields=fields or {})

    return store.edit(task_id=task_id, message="background run failed", change=change)
