"""The checks behind `spine task go --by request`: a go grounded in Chris's own prompt."""

from __future__ import annotations

from ..constants import (
    TASK_GO_REQUEST_MAX_QUOTE_CHARS,
    TASK_GO_REQUEST_MIN_WORDS,
    TASK_GO_REQUEST_PROMPT_WINDOW,
    TASK_GO_REQUEST_REFUSED_KINDS,
)
from ..taskrun.constants import FIELD_PREPARED_BY, FIELD_RUN, PREPARED_BY_RUNNER, RUN_BACKGROUND
from .model import InvalidTaskValueError, Task
from .prompts import is_quoted_from
from .store import SessionTasks

STILL_NEEDS_GO = "it still needs Chris's go"


def clean_quote(*, quote: str) -> str:
    """The quote on one line, cut to the length the task log keeps."""
    return " ".join(quote.split())[:TASK_GO_REQUEST_MAX_QUOTE_CHARS]


def request_go_refusal(*, task: Task, session_id: str, quote: str) -> str:
    """Why this task cannot take a go from the quoted prompt, or "" when it can."""
    label = task.task_id
    words = quote.split()
    if len(words) < TASK_GO_REQUEST_MIN_WORDS:
        return (
            f"quote at least {TASK_GO_REQUEST_MIN_WORDS} of Chris's words that ask for this "
            + "work, exactly as he typed them"
        )
    if SessionTasks().current(session_id=session_id) != task.task_id:
        return f"{label} is not this session's task; a go from a request stays in its session"
    if (
        task.field(key=FIELD_RUN) == RUN_BACKGROUND
        or task.field(key=FIELD_PREPARED_BY) == PREPARED_BY_RUNNER
    ):
        return f"{label} is the background runner's; a go there starts a run, so {STILL_NEEDS_GO}"
    if task.kind in TASK_GO_REQUEST_REFUSED_KINDS:
        return f"{label} sends or posts something, so {STILL_NEEDS_GO}"
    if not task.has_card:
        return f"{label} has no card on record; put the card on file first"
    if task.open_question_count:
        return f"{label} has an open question for Chris, so {STILL_NEEDS_GO}"
    if not is_quoted_from(
        quote=quote, session_id=session_id, window=TASK_GO_REQUEST_PROMPT_WINDOW
    ):
        return (
            "those words are not in the latest prompt Chris typed in this session, so "
            + STILL_NEEDS_GO
        )
    return ""


def require_request_go(*, task: Task, session_id: str, quote: str) -> Task:
    """The task unchanged when the go may be recorded; raises with the reason otherwise."""
    refusal = request_go_refusal(task=task, session_id=session_id, quote=quote)
    if refusal:
        raise InvalidTaskValueError(f"go not recorded: {refusal}")
    return task
