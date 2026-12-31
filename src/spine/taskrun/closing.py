"""Closing by rule: a result the rule's own work produced closes after quiet days, and a reply
after that reopens it.

Only the exact result recorded when the run finished can close: a later result, a new owner
message, an open question, a pull request or evidence that cannot be read keeps the task open.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime

from ..constants import (
    TASK_SECTION_RESULT,
    TASK_STEP_DONE,
    TASK_STEP_DROPPED,
    TASK_STEP_IN_REVIEW,
    TASK_STEP_WORKING,
)
from ..task.decision_briefs import open_briefs
from ..task.messages import owner_message_count, unread
from ..task.model import Task, now_stamp
from .api import has_new_claim
from .autonomy import Autonomy, is_rule_started, rule_resume_refusal
from .constants import (
    CLOSED_BY_RULE,
    CLOSED_BY_RULE_EVENT,
    FIELD_CLAIM,
    FIELD_CLOSED_BY,
    FIELD_CLOSED_RESULT,
    FIELD_CLOSED_SEEN,
    FIELD_OWNER_CLOSED,
    FIELD_REOPEN_SAW,
    FIELD_REOPENED_AT,
    FIELD_RULE_RESULT,
    OWNER_DISPOSITION_EVENT,
    REOPEN_SAW_NONE,
    REOPENED_BY_REPLY_EVENT,
    RULE_RESULT_DIGEST_HEX,
    RULE_RESULT_TEMPLATE,
    SECONDS_PER_DAY,
)

RULE_RESULT_PATTERN = re.compile(
    r"^at=(?P<at>\S+) result=(?P<digest>[0-9a-f]+) msgs=(?P<count>\d+)$"
)


def result_digest(*, task: Task) -> str:
    text = task.section(name=TASK_SECTION_RESULT).strip()
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:RULE_RESULT_DIGEST_HEX]


def with_rule_result(*, task: Task, has_result: bool) -> Task:
    """The task with the evidence a close by rule needs, when the rule's own work just finished
    with a result of its own to review; otherwise with no evidence, so nothing older closes it."""
    is_closable = (
        has_result
        and is_rule_started(task=task)
        and task.step == TASK_STEP_IN_REVIEW
        and not task.pr
        and not open_briefs(task=task)
    )
    evidence = (
        RULE_RESULT_TEMPLATE.format(
            at=now_stamp(), digest=result_digest(task=task), count=owner_message_count(task=task)
        )
        if is_closable
        else ""
    )
    return task.with_fields(fields={FIELD_RULE_RESULT: evidence})


def _evidence(*, task: Task) -> tuple[datetime, str, int] | None:
    """The recorded finish time, result digest and owner message count; None when unreadable."""
    found = RULE_RESULT_PATTERN.match(task.field(key=FIELD_RULE_RESULT))
    if found is None:
        return None
    try:
        at = datetime.fromisoformat(found["at"])
    except ValueError:
        return None
    if at.tzinfo is None:
        return None
    return at, found["digest"], int(found["count"])


def close_refusal(*, task: Task, autonomy: Autonomy, now: datetime) -> str:
    """Empty when the rule closes this task's result now; otherwise why it stays open."""
    if task.step != TASK_STEP_IN_REVIEW or task.pr or open_briefs(task=task) or unread(task=task):
        return "it is not a quiet result with nothing open"
    if has_new_claim(task=task) or task.owner:
        return "a session has taken the task"
    refusal = rule_resume_refusal(task=task, autonomy=autonomy, now=now)
    if refusal or autonomy.rule is None:
        return refusal or "autonomy is off"
    evidence = _evidence(task=task)
    if evidence is None:
        return "no readable record of the result the rule's work produced"
    at, digest, count = evidence
    if digest != result_digest(task=task) or count != owner_message_count(task=task):
        return "the result or the messages changed since the rule's work finished"
    if (now - at).total_seconds() < autonomy.rule.close_after_days * SECONDS_PER_DAY:
        return "not quiet long enough yet"
    return ""


def closed_by_rule(*, task: Task, days: int) -> Task:
    """Done by rule, naming the exact result it closed."""
    return task.with_fields(
        fields={
            "step": TASK_STEP_DONE,
            FIELD_CLOSED_BY: CLOSED_BY_RULE,
            FIELD_CLOSED_RESULT: task.field(key=FIELD_RULE_RESULT),
            FIELD_CLOSED_SEEN: "",
        }
    ).with_log_entry(event=CLOSED_BY_RULE_EVENT.format(days=days))


def owner_disposition(*, task: Task) -> str:
    """The step of the owner's own Done or Drop on a task the rule closed, or empty."""
    if task.field(key=FIELD_CLOSED_BY) != CLOSED_BY_RULE:
        return ""
    step = task.field(key=FIELD_OWNER_CLOSED).partition(" ")[0]
    return step if step in (TASK_STEP_DONE, TASK_STEP_DROPPED) else ""


def with_owner_disposition(*, task: Task) -> Task:
    """A rule close merged with the owner's own Done or Drop: his stands."""
    step = owner_disposition(task=task)
    return task.with_fields(fields={"step": step, FIELD_CLOSED_BY: ""}).with_log_entry(
        event=OWNER_DISPOSITION_EVENT.format(step=step)
    )


def is_objected(*, task: Task) -> bool:
    """Whether a task the rule closed has anything the close did not cover: an owner message,
    another result, a pull request, a go or an open question. Unreadable evidence counts."""
    if task.step != TASK_STEP_DONE or task.field(key=FIELD_CLOSED_BY) != CLOSED_BY_RULE:
        return False
    if owner_disposition(task=task):
        return False
    evidence = _evidence(task=task)
    if evidence is None or task.field(key=FIELD_CLOSED_RESULT) != task.field(key=FIELD_RULE_RESULT):
        # Unreadable, or a merge brought in another result than the one closed.
        return True
    _, digest, count = evidence
    return (
        owner_message_count(task=task) > count
        or digest != result_digest(task=task)
        or bool(task.pr or task.go_by or open_briefs(task=task))
        or has_new_claim(task=task)
    )


def _step_after_reopen(*, task: Task, is_same: bool) -> str:
    """Review, unless a session took the task meanwhile and has not filed another result."""
    return TASK_STEP_WORKING if has_new_claim(task=task) and is_same else TASK_STEP_IN_REVIEW


def reopened(*, task: Task) -> Task:
    """Back to review; the result stays, and keeps its own record only if it is still the one
    the rule's work produced."""
    is_same = result_digest(task=task) == (_evidence(task=task) or (None, "", 0))[1]
    fields: dict[str, object] = {
        "step": _step_after_reopen(task=task, is_same=is_same),
        FIELD_CLOSED_BY: "",
        FIELD_CLOSED_RESULT: "",
        FIELD_REOPENED_AT: now_stamp(),
        FIELD_RULE_RESULT: task.field(key=FIELD_RULE_RESULT) if is_same else "",
    }
    fields[FIELD_REOPEN_SAW] = task.field(key=FIELD_OWNER_CLOSED) or REOPEN_SAW_NONE
    return task.with_fields(fields=fields).with_log_entry(event=REOPENED_BY_REPLY_EVENT)


def owner_close_after_reopen(*, task: Task) -> str:
    """The owner's own Done or Drop the rule's last reopen did not see, on a task a merge left
    open beside that reopen; empty when there is none."""
    saw = task.field(key=FIELD_REOPEN_SAW)
    owner_closed = task.field(key=FIELD_OWNER_CLOSED)
    step = owner_closed.partition(" ")[0]
    if task.step in (TASK_STEP_DONE, TASK_STEP_DROPPED) or not saw:
        return ""
    if has_new_claim(task=task) and not _claimed_before_close(task=task, owner_closed=owner_closed):
        # A session started after the owner's close has the task now.
        return ""
    if step not in (TASK_STEP_DONE, TASK_STEP_DROPPED) or owner_closed == saw:
        return ""
    return step


def _claimed_before_close(*, task: Task, owner_closed: str) -> bool:
    """Whether the session claim on the task is the one current when the owner closed it."""
    recorded = owner_closed.partition(" claim=")[2]
    return bool(recorded) and recorded == task.field(key=FIELD_CLAIM).rpartition(" ")[2]


def with_owner_close(*, task: Task) -> Task:
    step = owner_close_after_reopen(task=task)
    return task.with_fields(fields={"step": step}).with_log_entry(
        event=OWNER_DISPOSITION_EVENT.format(step=step)
    )
