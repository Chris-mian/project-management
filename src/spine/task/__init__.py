"""Task ledger: one markdown file per thing Chris asked for, from capture to done."""

from __future__ import annotations

import argparse
import functools
import json
import re
import subprocess
import sys
import uuid
from collections.abc import Callable
from pathlib import Path

from ..cli import EXIT_OK
from ..constants import (
    BRIEF_ID_PREFIX,
    TASK_AREAS,
    TASK_DEFAULT_CLI_SOURCE,
    TASK_FEEDBACK_GENERAL_LINE,
    TASK_FIELD_AREA,
    TASK_FIELD_DUE,
    TASK_FIELD_MILESTONE,
    TASK_FIELD_PRIORITY,
    TASK_GO_BY_VALUES,
    TASK_KINDS,
    TASK_PRE_GO_STEPS,
    TASK_PRIORITIES,
    TASK_PUSH_PENDING_MESSAGE,
    TASK_PUSHED_MESSAGE,
    TASK_SECTION_CARD,
    TASK_SECTION_FEEDBACK,
    TASK_SECTION_MISSING,
    TASK_SECTION_NEEDS_YOU,
    TASK_SECTION_RESULT,
    TASK_SESSION_SOURCE,
    TASK_SIZE_BIG,
    TASK_SIZES,
    TASK_SOURCES,
    TASK_STEP_CARD_READY,
    TASK_STEP_DONE,
    TASK_STEP_DROPPED,
    TASK_STEP_GO,
    TASK_STEP_IN_REVIEW,
    TASK_STEP_NEEDS_YOU,
    TASK_STEP_SAVED,
    TASK_STEP_SUGGESTED,
    TASK_STEP_WORKING,
    TASK_STEPS,
    TASK_UNSET,
    TASK_WAIVED_MARK,
)
from ..taskrun.constants import (
    FIELD_CLAIM,
    FIELD_GO_CARD,
    FIELD_STATE,
    STATE_WORKING,
)
from ..todo.dates import UnparseableDueDateError, parse_due
from .decision_briefs import (
    Brief,
    BriefParts,
    answer_message,
    brief_text,
    check_no_required_open,
    clean_part,
    find_open_brief,
    new_brief_id,
    open_briefs,
    parse_brief,
)
from .merge import merge_task_texts
from .messages import AUTHOR_YOU, Message, add_message, mark_read, unread
from .model import (
    InvalidTaskValueError,
    Task,
    TaskKind,
    TaskParseError,
    TaskSize,
    TaskSource,
    TaskStep,
    clean_value,
    new_task,
    now_stamp,
    parse_task,
    render_task,
    split_task_id,
    task_to_dict,
    validate_field,
)
from .store import (
    SessionTasks,
    TaskLockTimeoutError,
    TaskNotFoundError,
    TaskStore,
    machine_name,
    task_prefix,
)
from .sync import SyncResult, sync

__all__ = [
    "InvalidTaskValueError",
    "SessionTasks",
    "SyncResult",
    "Task",
    "TaskKind",
    "TaskLockTimeoutError",
    "TaskNotFoundError",
    "TaskParseError",
    "TaskSize",
    "TaskSource",
    "TaskStep",
    "TaskStore",
    "answer_brief",
    "current_task_view",
    "machine_name",
    "new_task",
    "now_stamp",
    "parse_task",
    "register_subcommand",
    "render_task",
    "split_task_id",
    "sync",
    "task_prefix",
    "task_to_dict",
]

EXIT_UNKNOWN_TASK = 4
EXIT_BAD_VALUE = 5
EXIT_UNREADABLE_TASK = 6
EXIT_WRONG_STEP = 7
EXIT_LOCKED = 8
FIELD_SEPARATOR = "\t"
CLAIM_ID_CHARS = 8
ANSWERED_QUESTION_TEMPLATE = "- [x] {question} — answer: {answer}"
UNANSWERED_QUESTION_PREFIX = "- [ ] "
QUESTION_LINE_PATTERN = re.compile(r"^- \[[ xX]\] ")
NEW_MESSAGES_HEADING = "New messages for this task:"
GIT_BINARY = "git"
NEEDS_YOU_WITHOUT_QUESTION = (
    "{task_id} cannot wait on Chris without a question he can answer. Run "
    + '`spine task ask --id {task_id} --question "<one line Chris can answer>"` instead; '
    + "it sets the step to needs_you."
)

Handler = Callable[[argparse.Namespace], int]

# Logged when a finished task is edited and stays finished; it is not a finish.
DONE_TASK_EDITED_EVENT = "edited while done"


def _guarded(handler: Handler) -> Handler:
    """Turn the store's errors into one stderr line and a distinct exit code."""

    @functools.wraps(handler)
    def run(args: argparse.Namespace) -> int:
        try:
            return handler(args)
        except TaskNotFoundError as missing:
            print(str(missing), file=sys.stderr)
            return EXIT_UNKNOWN_TASK
        except TaskParseError as unreadable:
            print(str(unreadable), file=sys.stderr)
            return EXIT_UNREADABLE_TASK
        except InvalidTaskValueError as bad:
            print(str(bad), file=sys.stderr)
            return EXIT_BAD_VALUE
        except TaskLockTimeoutError as locked:
            print(str(locked), file=sys.stderr)
            return EXIT_LOCKED

    return run


def _field_updates(*, args: argparse.Namespace, names: tuple[str, ...]) -> dict[str, str]:
    """The optional flags among `names` that were given on the command line."""
    updates = {name: getattr(args, name) for name in names if getattr(args, name, None) is not None}
    if updates.get(TASK_FIELD_DUE):
        try:
            updates[TASK_FIELD_DUE] = parse_due(text=updates[TASK_FIELD_DUE]) or ""
        except UnparseableDueDateError as unreadable:
            raise InvalidTaskValueError(str(unreadable)) from unreadable
    return updates


def _print_task_line(*, task: Task) -> None:
    print(
        FIELD_SEPARATOR.join(
            (task.task_id, task.step, task.size, task.kind, task.goal or "-", task.title)
        )
    )


def _print_id_and_step(*, task: Task) -> None:
    print(f"{task.task_id}{FIELD_SEPARATOR}{task.step}")


def _kick_runner() -> None:
    """Start a runner pass so a new message is seen now; imported here to avoid a cycle."""
    from ..taskrun import api as taskrun_api

    taskrun_api.kick()


def _take_unread(*, task: Task, taken: list[Message]) -> Task:
    """Collect the unread messages into `taken` and mark them read; unchanged when none."""
    waiting = unread(task=task)
    if not waiting:
        return task
    taken.extend(waiting)
    return mark_read(task=task)


def _push_message(*, store: TaskStore) -> str:
    pushed = store.last_sync is not None and store.last_sync.pushed
    return TASK_PUSHED_MESSAGE if pushed else TASK_PUSH_PENDING_MESSAGE


# ---- handlers ------------------------------------------------------------------------------


@_guarded
def _handle_add(args: argparse.Namespace) -> int:
    title = " ".join(args.title)
    store = TaskStore()
    task = store.add(
        title=title,
        request=args.request or title,
        source=args.source,
        kind=args.kind,
        goal=args.goal,
        step=args.step,
        wait_push_seconds=args.wait_push,
    )
    print(task.task_id)
    print(_push_message(store=store))
    if store.last_sync is not None and not store.last_sync.pushed:
        print(store.last_sync.reason, file=sys.stderr)
    return EXIT_OK


def _claimed(*, task: Task) -> Task:
    """The task with a new session claim, unless a run is working on it (see FIELD_CLAIM)."""
    if task.field(key=FIELD_STATE) == STATE_WORKING:
        return task
    claim = f"{now_stamp()} {uuid.uuid4().hex[:CLAIM_ID_CHARS]}"
    return task.with_fields(fields={FIELD_CLAIM: claim})


def _apply_start(*, task: Task, updates: dict[str, str], session_id: str) -> Task:
    """Owner and flags; step becomes working unless the task is big with no go yet. A session
    starting a task drops any earlier owner close, so it is not restored over the session."""
    from ..taskrun.constants import FIELD_OWNER_CLOSED

    # A session taking a task the rule closed ends that close and opens the task again; on an
    # open task it only marks it.
    was_rule_closed = bool(task.field(key="closed_by"))
    taken = _without_rule_close(task=task) if was_rule_closed else owner_touched()
    task = _claimed(task=task).with_fields(fields={**updates, **taken})
    if task.field(key=FIELD_OWNER_CLOSED):
        task = task.with_fields(fields={FIELD_OWNER_CLOSED: ""})
    if not (task.size == TASK_SIZE_BIG and not task.go_by):
        task = task.with_fields(fields={"step": TASK_STEP_WORKING})
    elif was_rule_closed:
        task = task.with_fields(fields={"step": TASK_STEP_CARD_READY})
    return task.with_log_entry(event=f"started by session {session_id}")


@_guarded
def _handle_start(args: argparse.Namespace) -> int:
    title = " ".join(args.title or ()).strip()
    if bool(args.id) == bool(title):
        print("give either --id or a title, not both and not neither", file=sys.stderr)
        return EXIT_BAD_VALUE
    store = TaskStore()
    updates = _field_updates(args=args, names=("kind", "size", "goal", *PLANNING_FIELDS))
    for key, value in updates.items():
        # Before the task is written, so a refused value does not leave a saved task behind.
        validate_field(key=key, value=clean_value(value=value))
    task_id = (
        args.id
        or store.add(
            title=title, request=title, source=TASK_SESSION_SOURCE, kind=args.kind or TASK_UNSET
        ).task_id
    )
    updates["owner"] = f"{machine_name()}:{args.session}"
    store.edit(
        task_id=task_id,
        message=f"start in session {args.session}",
        change=lambda task: _apply_start(task=task, updates=updates, session_id=args.session),
    )
    SessionTasks().bind(session_id=args.session, task_id=task_id)
    print(task_id)
    return EXIT_OK


def _read_card_text(*, args: argparse.Namespace) -> str:
    if args.stdin:
        return sys.stdin.read()
    return Path(args.file).expanduser().read_text(encoding="utf-8")


def _apply_card(*, task: Task, card: str, updates: dict[str, str]) -> Task:
    """Card text and flags; a big task not yet cleared moves to card_ready."""
    task = _claimed(task=task).with_section(name=TASK_SECTION_CARD, text=card)
    task = task.with_fields(fields=updates)
    if task.size == TASK_SIZE_BIG and task.step in TASK_PRE_GO_STEPS:
        task = task.with_fields(fields={"step": TASK_STEP_CARD_READY})
    return task.with_log_entry(event="card written")


@_guarded
def _handle_card(args: argparse.Namespace) -> int:
    card = _read_card_text(args=args)
    updates = _field_updates(args=args, names=("kind", "size", "goal", "ticket", *PLANNING_FIELDS))
    task = TaskStore().edit(
        task_id=args.id,
        message="card",
        change=lambda task: _apply_card(task=task, card=card, updates=updates),
    )
    _print_id_and_step(task=task)
    return EXIT_OK


def _without_rule_close(*, task: Task) -> dict[str, object]:
    """Fields that drop a close by rule and its record, for a step set by hand: the rule never
    closes what a person moved."""
    from ..taskrun.constants import FIELD_CLOSED_BY, FIELD_CLOSED_RESULT, FIELD_RULE_RESULT

    keys = (FIELD_RULE_RESULT, FIELD_CLOSED_BY, FIELD_CLOSED_RESULT)
    return {key: "" for key in keys if task.field(key=key)} | owner_touched()


def owner_touched() -> dict[str, object]:
    """The mark a hand-made move leaves for good: the rule never closes the task after it."""
    from ..taskrun.constants import FIELD_OWNER_TOUCHED, OWNER_TOUCHED_YES

    return {FIELD_OWNER_TOUCHED: OWNER_TOUCHED_YES}


def settled_fields(*, step: str) -> dict[str, object]:
    """Fields the owner's own move to `step` writes: a Done or Drop is recorded as his, so a
    close by rule never overrides it, and a move back to saved clears the old go."""
    from ..taskrun.constants import FIELD_CLOSED_BY, FIELD_OWNER_CLOSED, OWNER_CLOSED_TEMPLATE

    if step in (TASK_STEP_DONE, TASK_STEP_DROPPED):
        return {
            FIELD_OWNER_CLOSED: OWNER_CLOSED_TEMPLATE.format(step=step, at=now_stamp()),
            FIELD_CLOSED_BY: "",
            **owner_touched(),
        }
    return back_to_saved(step=step) | owner_touched()


def back_to_saved(*, step: str) -> dict[str, object]:
    """A task moved back to saved waits for a new go: the old go, or the rule's start, is
    cleared with it."""
    from ..taskrun.constants import (
        FIELD_CLOSED_BY,
        FIELD_GRANTED_CARD,
        FIELD_OWNER_CLOSED,
        FIELD_RULE_RESULT,
    )

    if step != TASK_STEP_SAVED:
        return {}
    return {
        "go_by": "",
        FIELD_GO_CARD: "",
        FIELD_GRANTED_CARD: "",
        FIELD_CLOSED_BY: "",
        FIELD_RULE_RESULT: "",
        FIELD_OWNER_CLOSED: "",
    }


def _apply_go(*, task: Task, by: str) -> Task:
    from ..taskrun.constants import FIELD_START_FAILED_AT

    check_no_required_open(task=task, action="go")
    # A go is also a retry: replies a failed start already had count again.
    task = task.with_fields(
        fields={
            "go_by": f"{by} {now_stamp()}",
            FIELD_GO_CARD: task.card_mark,
            FIELD_START_FAILED_AT: "",
        }
    )
    if task.step in TASK_PRE_GO_STEPS:
        task = task.with_fields(fields={"step": TASK_STEP_GO})
    return task.with_log_entry(event=f"go from {by}")


@_guarded
def _handle_go(args: argparse.Namespace) -> int:
    task = TaskStore().edit(
        task_id=args.id,
        message=f"go from {args.by}",
        change=lambda task: _apply_go(task=task, by=args.by),
    )
    _print_id_and_step(task=task)
    return EXIT_OK


def _apply_step(*, task: Task, args: argparse.Namespace) -> Task:
    was_rule_closed = bool(task.field(key="closed_by"))
    # Work on the task by hand (a step, a result, a blocker under Missing) takes it out of the
    # rule's hands for good. Filing details (ticket, milestone, priority, due, area) do not.
    # On a task the rule closed, a blocker keeps the close's record, so a reply still reopens it.
    is_work = args.step is not None or args.result is not None or args.missing is not None
    if is_work and was_rule_closed and args.step is None and args.result is None:
        task = task.with_fields(fields=owner_touched())
    elif is_work:
        task = task.with_fields(fields=_without_rule_close(task=task))
    if was_rule_closed and task.step == TASK_STEP_DONE and args.result is not None and args.step is None:
        # A new result on a task the rule closed goes back to review: nobody has accepted it.
        task = task.with_fields(fields={"step": TASK_STEP_IN_REVIEW})
    if args.result is not None:
        from ..taskrun.constants import FIELD_RULE_RESULT

        # A result written by hand is not the one the rule's work produced.
        task = task.with_section(name=TASK_SECTION_RESULT, text=args.result).with_fields(
            fields={FIELD_RULE_RESULT: "", **owner_touched()}
        )
    if args.missing is not None:
        task = task.with_section(name=TASK_SECTION_MISSING, text=args.missing)
    updates = _field_updates(
        args=args, names=("step", "pr", "branch", "worktree", "ticket", *PLANNING_FIELDS)
    )
    was_done = task.step == TASK_STEP_DONE
    if args.step in (TASK_STEP_GO, TASK_STEP_DONE):
        check_no_required_open(task=task, action=args.step)
    task = task.with_fields(fields=updates)
    if args.step == TASK_STEP_DROPPED or (
        args.step == TASK_STEP_DONE and (not was_done or was_rule_closed)
    ):
        task = task.with_fields(fields=settled_fields(step=args.step))
    if args.step == TASK_STEP_SAVED:
        task = task.with_fields(fields=back_to_saved(step=args.step))
    if args.step == TASK_STEP_NEEDS_YOU and task.open_question_count == 0:
        raise InvalidTaskValueError(NEEDS_YOU_WITHOUT_QUESTION.format(task_id=task.task_id))
    if was_done and task.step == TASK_STEP_DONE:
        # An edit to a finished task keeps when it finished, rather than finishing it again.
        from ..taskboard.actions import keep_finish_time

        return keep_finish_time(task=task).with_log_entry(event=DONE_TASK_EDITED_EVENT)
    return task.with_log_entry(event=f"step {task.step}")


@_guarded
def _handle_step(args: argparse.Namespace) -> int:
    # A running worker calls step as it goes, so messages sent mid-run reach it here.
    taken: list[Message] = []
    task = TaskStore().edit(
        task_id=args.id,
        message="step",
        change=lambda task: _take_unread(task=_apply_step(task=task, args=args), taken=taken),
    )
    _print_id_and_step(task=task)
    if taken:
        print(NEW_MESSAGES_HEADING)
        for message in taken:
            print(f"- {message.text}")
    return EXIT_OK


def _apply_ask(*, task: Task, question: str, parts: BriefParts | None = None) -> Task:
    """The question added as a brief under Needs you; the step becomes needs_you."""
    question = clean_part(text=question)
    if not question:
        raise InvalidTaskValueError("a question cannot be empty")
    # A question already open is not asked twice: a run that keeps stopping on the same
    # error must not bury the list under copies of it.
    same = [brief for brief in open_briefs(task=task) if brief.question == question]
    if not same:
        text = brief_text(question=question, parts=parts or BriefParts(), brief_id=new_brief_id())
        task = task.with_line_appended(
            name=TASK_SECTION_NEEDS_YOU, line=f"{UNANSWERED_QUESTION_PREFIX}{text}"
        )
    elif parts is not None and parts.required and not same[0].required:
        task = _made_required(task=task, brief=same[0], parts=parts)
    if parts is not None and parts.required and _awaits_go(task=task):
        # Go is refused until it is answered; the task keeps waiting for go meanwhile.
        return task.with_log_entry(event="asked")
    return task.with_fields(fields={"step": TASK_STEP_NEEDS_YOU}).with_log_entry(event="asked")


def _made_required(*, task: Task, brief: Brief, parts: BriefParts) -> Task:
    """The open question asked again as required: its line rewritten in place, id kept."""
    old_line = f"{UNANSWERED_QUESTION_PREFIX}{task.questions()[brief.number - 1][1]}"
    brief_id = brief.brief_id if brief.brief_id.startswith(BRIEF_ID_PREFIX) else new_brief_id()
    new_line = UNANSWERED_QUESTION_PREFIX + brief_text(
        question=brief.question, parts=parts, brief_id=brief_id
    )
    lines = task.section(name=TASK_SECTION_NEEDS_YOU).splitlines()
    index = next(i for i, line in enumerate(lines) if line.strip() == old_line)
    lines[index] = new_line
    return task.with_section(name=TASK_SECTION_NEEDS_YOU, text="\n".join(lines))


def _awaits_go(*, task: Task) -> bool:
    return task.has_card and not task.go_by and task.step in (TASK_STEP_CARD_READY, TASK_STEP_SAVED)


def _ask_parts(*, args: argparse.Namespace) -> BriefParts:
    return BriefParts(
        recommendation=args.rec or "",
        options=tuple(args.option or ()),
        if_wrong=args.if_wrong or "",
        blocks=args.blocks or "",
        details=args.details or "",
        required=bool(args.required),
    )


@_guarded
def _handle_ask(args: argparse.Namespace) -> int:
    question = " ".join(args.question.split())
    parts = _ask_parts(args=args)
    task = TaskStore().edit(
        task_id=args.id,
        message="ask",
        change=lambda task: _apply_ask(task=task, question=question, parts=parts),
    )
    print(f"{task.task_id}{FIELD_SEPARATOR}{len(task.questions())}")
    return EXIT_OK


def _answer_question(*, needs_you: str, number: int, answer: str) -> str:
    """Mark the `number`th question line (1-based, answered ones counted) as answered."""
    lines = needs_you.splitlines()
    seen = 0
    for index, line in enumerate(lines):
        stripped = line.strip()
        if QUESTION_LINE_PATTERN.match(stripped) is None:
            continue
        seen += 1
        if seen != number:
            continue
        if not stripped.startswith(UNANSWERED_QUESTION_PREFIX):
            raise InvalidTaskValueError(f"question {number} is already answered")
        question = stripped[len(UNANSWERED_QUESTION_PREFIX) :]
        lines[index] = ANSWERED_QUESTION_TEMPLATE.format(question=question, answer=answer)
        return "\n".join(lines)
    raise InvalidTaskValueError(f"there is no question {number}; the task has {seen}")


def _apply_answer(*, task: Task, number: int, answer: str) -> Task:
    text = _answer_question(
        needs_you=task.section(name=TASK_SECTION_NEEDS_YOU), number=number, answer=answer
    )
    task = task.with_section(name=TASK_SECTION_NEEDS_YOU, text=text)
    if task.open_question_count == 0 and task.step == TASK_STEP_NEEDS_YOU:
        task = task.with_fields(fields={"step": TASK_STEP_WORKING})
    return task.with_log_entry(event=f"answered question {number}")


def _apply_owner_answer(*, task: Task, number: int, answer: str) -> Task:
    """Chris's answer to question `number`: the line marked answered and, after go on a
    task the runner carries, sent to it as his message so the run resumes. A question about the card's own run
    gets the bare answer, as the reply it asks for, and before go the task waits where it was."""
    from ..taskrun.api import is_runner_carried
    from ..taskrun.autonomy import is_rule_started
    from ..taskrun.results import CARD_QUESTION_OPENINGS

    answer = clean_part(text=answer)
    # Work the autonomy rule started resumes on an answer, as work after a go does.
    has_go = bool(task.go_by) or is_rule_started(task=task)
    if not answer:
        raise InvalidTaskValueError("an answer cannot be empty")
    answered = _apply_answer(task=task, number=number, answer=answer)
    is_answered, text = task.questions()[number - 1]
    brief = parse_brief(text=text, answered=is_answered, number=number)
    if text.startswith(CARD_QUESTION_OPENINGS):
        if not has_go:
            answered = answered.with_fields(fields={"step": task.step})
        return add_message(task=answered, author=AUTHOR_YOU, text=answer)
    if not is_runner_carried(task=task):
        # A session reads its answers under Needs you.
        return answered
    if not has_go:
        # No run to resume: a carded task waits for go again once nothing is left to answer.
        is_settled = task.has_card and answered.step == TASK_STEP_WORKING
        return answered.with_fields(fields={"step": TASK_STEP_CARD_READY}) if is_settled else answered
    message = answer_message(brief=brief, answer=answer)
    return add_message(task=answered, author=AUTHOR_YOU, text=message)


def answer_brief(*, task: Task, brief_id: str, revision: str, answer: str) -> Task:
    """The dashboard's answer: the open question with this id, refused if it changed since."""
    brief = find_open_brief(task=task, brief_id=brief_id, revision=revision)
    return _apply_owner_answer(task=task, number=brief.number, answer=answer)


@_guarded
def _handle_answer(args: argparse.Namespace) -> int:
    answer = " ".join(args.text.split())
    task = TaskStore().edit(
        task_id=args.id,
        message=f"answer {args.n}",
        change=lambda task: _apply_owner_answer(task=task, number=args.n, answer=answer),
    )
    _print_id_and_step(task=task)
    _kick_runner()
    return EXIT_OK


def _settle(
    *, task_id: str, step: str, clear_owner: bool, event: str, only_from: str | None = None
) -> int:
    """Move a task to `step`; with `only_from`, refuse unless it is currently that step."""

    def apply(task: Task) -> Task:
        if only_from is not None and task.step != only_from:
            raise _WrongStepError(f"{task_id} is {task.step}, not {only_from}")
        if step == TASK_STEP_DONE:
            check_no_required_open(task=task, action="done")
        fields = {"step": step, "owner": ""} if clear_owner else {"step": step}
        settled = settled_fields(step=step)
        return task.with_fields(fields={**fields, **settled}).with_log_entry(
            event=event
        )

    try:
        task = TaskStore().edit(task_id=task_id, message=event, change=apply)
    except _WrongStepError as wrong:
        print(str(wrong), file=sys.stderr)
        return EXIT_WRONG_STEP
    _print_id_and_step(task=task)
    return EXIT_OK


class _WrongStepError(Exception):
    """keep or discard on a task that is not a suggestion."""


@_guarded
def _handle_done(args: argparse.Namespace) -> int:
    return _settle(task_id=args.id, step=TASK_STEP_DONE, clear_owner=True, event="done")


@_guarded
def _handle_drop(args: argparse.Namespace) -> int:
    return _settle(task_id=args.id, step=TASK_STEP_DROPPED, clear_owner=True, event="dropped")


@_guarded
def _handle_reopen(args: argparse.Namespace) -> int:
    return _settle(task_id=args.id, step=TASK_STEP_SAVED, clear_owner=False, event="reopened")


@_guarded
def _handle_keep(args: argparse.Namespace) -> int:
    return _settle(
        task_id=args.id,
        step=TASK_STEP_SAVED,
        clear_owner=False,
        event="kept",
        only_from=TASK_STEP_SUGGESTED,
    )


@_guarded
def _handle_discard(args: argparse.Namespace) -> int:
    return _settle(
        task_id=args.id,
        step=TASK_STEP_DROPPED,
        clear_owner=False,
        event="discarded",
        only_from=TASK_STEP_SUGGESTED,
    )


@_guarded
def _handle_feedback(args: argparse.Namespace) -> int:
    store = TaskStore()
    line = " ".join((args.line or TASK_FEEDBACK_GENERAL_LINE).split())
    text = " ".join(args.text.split())
    task = store.append(
        task_id=args.id, section=TASK_SECTION_FEEDBACK, line=f"- {now_stamp()} {line}: {text}"
    )
    print(task.task_id)
    return EXIT_OK


@_guarded
def _handle_say(args: argparse.Namespace) -> int:
    from ..taskrun.closing import with_owner_reply

    task = TaskStore().edit(
        task_id=args.id,
        message="message",
        change=lambda task: with_owner_reply(task=task, text=args.text),
    )
    _print_id_and_step(task=task)
    _kick_runner()
    return EXIT_OK


@_guarded
def _handle_inbox(args: argparse.Namespace) -> int:
    store = TaskStore()
    task = store.get(task_id=args.id)
    if task is None:
        raise TaskNotFoundError(task_id=args.id)
    waiting = list(unread(task=task))
    if args.take and waiting:
        # Read again under the lock, so a message sent since is taken too.
        waiting = []
        store.edit(
            task_id=args.id,
            message="messages taken",
            change=lambda current: _take_unread(task=current, taken=waiting),
        )
    for message in waiting:
        print(f"{message.stamp} {message.text}")
    return EXIT_OK


@_guarded
def _handle_show(args: argparse.Namespace) -> int:
    task = TaskStore().get(task_id=args.id)
    if task is None:
        raise TaskNotFoundError(task_id=args.id)
    sys.stdout.write(render_task(task=task))
    return EXIT_OK


@_guarded
def _handle_list(args: argparse.Namespace) -> int:
    store = TaskStore()
    tasks = store.open_tasks() if args.open else store.all()
    if args.json:
        print(json.dumps([task_to_dict(task=task) for task in tasks], indent=2))
    else:
        for task in tasks:
            _print_task_line(task=task)
    for problem in store.problems():
        print(str(problem), file=sys.stderr)
    return EXIT_OK


@_guarded
def _handle_bind(args: argparse.Namespace) -> int:
    if TaskStore().get(task_id=args.id) is None:
        raise TaskNotFoundError(task_id=args.id)
    SessionTasks().bind(session_id=args.session, task_id=args.id)
    print(f"{args.session}{FIELD_SEPARATOR}{args.id}")
    return EXIT_OK


def current_task_view(*, session_id: str) -> dict[str, object] | None:
    """What `spine task current --json` prints: the session's task in brief, or None."""
    sessions = SessionTasks()
    task_id = sessions.current(session_id=session_id)
    if task_id is None:
        return None
    task = TaskStore().get(task_id=task_id)
    if task is None:
        return None
    return {
        "id": task.task_id,
        "title": task.title,
        "step": task.step,
        "size": task.size,
        "kind": task.kind,
        "goal": task.goal or None,
        "has_card": task.has_card,
        "go_by": task.go_by or None,
        "waived": task.is_waived or sessions.is_waived(session_id=session_id),
    }


@_guarded
def _handle_current(args: argparse.Namespace) -> int:
    view = current_task_view(session_id=args.session)
    if args.json:
        print(json.dumps(view))
    elif view is not None:
        print(FIELD_SEPARATOR.join((str(view["id"]), str(view["step"]), str(view["title"]))))
    return EXIT_OK


@_guarded
def _handle_waive(args: argparse.Namespace) -> int:
    sessions = SessionTasks()
    sessions.waive(session_id=args.session)
    task_id = sessions.current(session_id=args.session)
    store = TaskStore()
    if task_id is not None and store.get(task_id=task_id) is not None:
        store.edit(
            task_id=task_id,
            message="card waived",
            change=lambda task: task.with_fields(
                fields={"waived": f"{TASK_WAIVED_MARK} {now_stamp()}"}
            ).with_log_entry(event="card waived"),
        )
    print(f"{args.session}{FIELD_SEPARATOR}{task_id or '-'}")
    return EXIT_OK


# ---- parser --------------------------------------------------------------------------------


PLANNING_FIELDS = (
    TASK_FIELD_PRIORITY,
    TASK_FIELD_DUE,
    TASK_FIELD_AREA,
    TASK_FIELD_MILESTONE,
)


def _add_field_flags(parser: argparse.ArgumentParser, *, names: tuple[str, ...]) -> None:
    choices = {
        "kind": TASK_KINDS,
        "size": TASK_SIZES,
        TASK_FIELD_PRIORITY: TASK_PRIORITIES,
        TASK_FIELD_AREA: TASK_AREAS,
    }
    for name in names:
        parser.add_argument(f"--{name}", default=None, choices=choices.get(name))


def _register_capture(verbs: argparse._SubParsersAction) -> None:
    adder = verbs.add_parser("add", help="Capture a task. Prints the id, then the push state.")
    adder.add_argument("title", nargs="+")
    adder.add_argument("--request", default=None, help="Chris's words; defaults to the title.")
    adder.add_argument("--source", default=TASK_DEFAULT_CLI_SOURCE, choices=TASK_SOURCES)
    adder.add_argument("--kind", default=TASK_UNSET, choices=TASK_KINDS)
    adder.add_argument("--goal", default=None, help="spine project slug.")
    adder.add_argument(
        "--step", default=TASK_STEP_SAVED, choices=(TASK_STEP_SAVED, TASK_STEP_SUGGESTED)
    )
    adder.add_argument(
        "--wait-push",
        type=float,
        default=0.0,
        metavar="SECONDS",
        help="Wait this long for the push to land (0: push in the background).",
    )
    adder.set_defaults(handler=_handle_add)

    starter = verbs.add_parser("start", help="Bind a session to a task and start working it.")
    starter.add_argument("title", nargs="*", help="Title of a new task, when --id is not given.")
    starter.add_argument("--session", required=True)
    starter.add_argument("--id", default=None)
    _add_field_flags(starter, names=("kind", "size", "goal", *PLANNING_FIELDS))
    starter.set_defaults(handler=_handle_start)

    carder = verbs.add_parser("card", help="Put the card on file; a big task becomes card_ready.")
    carder.add_argument("--id", required=True)
    source = carder.add_mutually_exclusive_group(required=True)
    source.add_argument("--file", default=None)
    source.add_argument("--stdin", action="store_true")
    _add_field_flags(carder, names=("kind", "size", "goal", "ticket", *PLANNING_FIELDS))
    carder.set_defaults(handler=_handle_card)


def _register_progress(verbs: argparse._SubParsersAction) -> None:
    goer = verbs.add_parser("go", help="Record Chris's go.")
    goer.add_argument("--id", required=True)
    goer.add_argument("--by", required=True, choices=TASK_GO_BY_VALUES)
    goer.set_defaults(handler=_handle_go)

    stepper = verbs.add_parser("step", help="Record progress; with no flags, just marks activity.")
    stepper.add_argument("--id", required=True)
    stepper.add_argument("--step", default=None, choices=TASK_STEPS)
    stepper.add_argument("--result", default=None)
    stepper.add_argument("--missing", default=None)
    for name in ("pr", "branch", "worktree", "ticket"):
        stepper.add_argument(f"--{name}", default=None)
    _add_field_flags(stepper, names=PLANNING_FIELDS)
    stepper.set_defaults(handler=_handle_step)

    asker = verbs.add_parser("ask", help="Add a question for Chris; the step becomes needs_you.")
    asker.add_argument("--id", required=True)
    asker.add_argument("--question", required=True)
    asker.add_argument("--rec", default=None, help="The answer you recommend.")
    asker.add_argument("--option", action="append", default=None, help="One possible answer.")
    asker.add_argument("--if-wrong", default=None, help="What a wrong answer costs.")
    asker.add_argument("--blocks", default=None, help="What waits on the answer.")
    asker.add_argument("--details", default=None)
    asker.add_argument(
        "--required", action="store_true", help="Go and done are refused until it is answered."
    )
    asker.set_defaults(handler=_handle_ask)

    answerer = verbs.add_parser("answer", help="Answer question N (1-based) under Needs you.")
    answerer.add_argument("--id", required=True)
    answerer.add_argument("--n", type=int, required=True)
    answerer.add_argument("--text", required=True)
    answerer.set_defaults(handler=_handle_answer)

    feedback = verbs.add_parser("feedback", help="Record Chris's correction to the card.")
    feedback.add_argument("--id", required=True)
    feedback.add_argument("--line", default=None, help='Card line it is about; default "general".')
    feedback.add_argument("--text", required=True)
    feedback.set_defaults(handler=_handle_feedback)

    sayer = verbs.add_parser("say", help="Send the task a message: a correction, answer or more.")
    sayer.add_argument("--id", required=True)
    sayer.add_argument("--text", required=True)
    sayer.set_defaults(handler=_handle_say)

    inbox = verbs.add_parser("inbox", help="Print the messages the worker has not been given.")
    inbox.add_argument("--id", required=True)
    inbox.add_argument("--take", action="store_true", help="Also mark them read.")
    inbox.set_defaults(handler=_handle_inbox)


def _register_settle(verbs: argparse._SubParsersAction) -> None:
    for verb, help_text, handler in (
        ("done", "Mark a task done.", _handle_done),
        ("drop", "Drop a task without doing it.", _handle_drop),
        ("reopen", "Move a done or dropped task back to saved.", _handle_reopen),
        ("keep", "Keep a suggested task (it becomes saved).", _handle_keep),
        ("discard", "Discard a suggested task (it becomes dropped).", _handle_discard),
        ("show", "Print the task file.", _handle_show),
    ):
        parser = verbs.add_parser(verb, help=help_text)
        parser.add_argument("--id", required=True)
        parser.set_defaults(handler=handler)

    lister = verbs.add_parser("list", help="Every task, or only open ones.")
    lister.add_argument("--json", action="store_true")
    lister.add_argument("--open", action="store_true")
    lister.set_defaults(handler=_handle_list)


def _register_sessions(verbs: argparse._SubParsersAction) -> None:
    binder = verbs.add_parser("bind", help="Point a session at a task.")
    binder.add_argument("--session", required=True)
    binder.add_argument("--id", required=True)
    binder.set_defaults(handler=_handle_bind)

    current = verbs.add_parser("current", help="The session's task, if any.")
    current.add_argument("--session", required=True)
    current.add_argument("--json", action="store_true")
    current.set_defaults(handler=_handle_current)

    waiver = verbs.add_parser("waive", help='Record "no card" for the session\'s task.')
    waiver.add_argument("--session", required=True)
    waiver.set_defaults(handler=_handle_waive)


def _handle_merge_file(args: argparse.Namespace) -> int:
    """Git merge driver for task files: write the merge into OURS, or leave a normal conflict."""
    ours_path = Path(args.ours)
    merged = merge_task_texts(
        base=Path(args.base).read_text(encoding="utf-8"),
        ours=ours_path.read_text(encoding="utf-8"),
        theirs=Path(args.theirs).read_text(encoding="utf-8"),
    )
    if merged is None:
        return subprocess.run(
            [
                GIT_BINARY,
                "merge-file",
                "-L",
                "ours",
                "-L",
                "base",
                "-L",
                "theirs",
                args.ours,
                args.base,
                args.theirs,
            ],
            check=False,
        ).returncode
    ours_path.write_text(merged, encoding="utf-8")
    return EXIT_OK


def _register_merge(verbs: argparse._SubParsersAction) -> None:
    merger = verbs.add_parser(
        "merge-file", help="Git merge driver for task files (base ours theirs [path])."
    )
    merger.add_argument("base")
    merger.add_argument("ours")
    merger.add_argument("theirs")
    merger.add_argument("path", nargs="?", default="")
    merger.set_defaults(handler=_handle_merge_file)


def register_subcommand(subparsers: argparse._SubParsersAction) -> None:
    """Attach `spine task` to the CLI."""
    parser = subparsers.add_parser("task", help="The task ledger: capture, card, go, done.")
    verbs = parser.add_subparsers(dest="task_command", metavar="VERB")
    _register_capture(verbs)
    _register_progress(verbs)
    _register_merge(verbs)
    _register_settle(verbs)
    _register_sessions(verbs)
