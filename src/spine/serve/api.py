"""Request handling for the dashboard, independent of the socket layer."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from ..dashboard import PickPreview
from ..model import Doc, Selection

if TYPE_CHECKING:
    from ..task.model import Task

ERROR_FIELD = "error"
PROJECTS_FIELD = "projects"
SESSIONS_FIELD = "sessions"
PROPOSALS_FIELD = "proposals"
COLLISIONS_FIELD = "collisions"
DECISIONS_FIELD = "decisions"
GROUPS_FIELD = "groups"
PROJECT_COUNTS_FIELD = "project_counts"
OPEN_TODOS_FIELD = "open_todos"
PRIORITIES_FIELD = "priorities"
OK_FIELD = "ok"
SYNC_STARTED_FIELD = "started"
KICKED_FIELD = "kicked"
HEALTH_UNAVAILABLE = "health analysis is unavailable"
EMPTY_TASK_MESSAGE = "describe a task to see what spine would load"
TODOS_UNAVAILABLE = "todos are unavailable"
EMPTY_TITLE_MESSAGE = "a todo needs a title"
TASK_NEEDS_YOU_COUNT_FIELD = "task_needs_you_count"
TASK_WAITING_COUNT_FIELD = "task_waiting_on_you_count"
# The menu-bar badge's number: todos due or late plus tasks waiting on Chris.
ATTENTION_COUNT_FIELD = "attention_count"
TODO_ATTENTION_COUNT_FIELD = "todo_attention_count"
TASK_BOARD_OK_FIELD = "task_board_ok"
TASK_PROBLEM_COUNT_FIELD = "task_problem_count"
TASKS_UNAVAILABLE = "tasks are unavailable"
EMPTY_TASK_TITLE_MESSAGE = "a task needs a title"
NO_TASK_NAMED_MESSAGE = "name a task"
NO_PROJECT_NAMED_MESSAGE = "name a project"
NO_PLAN_DOC_NAMED_MESSAGE = "name the document to read milestones from"
NO_MILESTONE_NAMED_MESSAGE = "name a milestone, `none` for no milestone, or `auto` for its ticket"
PROJECT_UNAVAILABLE = "the project page is unavailable"
LEAD_PLANS_UNAVAILABLE = "the lead plans could not be read"
TASK_MILESTONES_FIELD = "task_milestones"
EMPTY_TASK_MESSAGE_TEXT = "type a message"


def _doc_entry(*, doc: Doc) -> dict[str, object]:
    return {
        "doc_id": doc.doc_id,
        "title": doc.title,
        "kind": str(doc.kind),
        "read_when": str(doc.read_when),
        "line_count": doc.line_count,
    }


def projects_payload() -> dict[str, object]:
    """Every registered project's snapshot, or an error the page can render."""
    try:
        from ..health import build_all_snapshots
        from ..registry import load_registry
    except ImportError:
        return {PROJECTS_FIELD: [], ERROR_FIELD: HEALTH_UNAVAILABLE}
    try:
        snapshots = build_all_snapshots(registry=load_registry())
    except Exception as cause:
        return {PROJECTS_FIELD: [], ERROR_FIELD: f"{HEALTH_UNAVAILABLE}: {cause}"}
    return {PROJECTS_FIELD: [snapshot.as_dict() for snapshot in snapshots]}


def _preview_from(*, project_slug: str, task: str, selection: Selection) -> dict[str, object]:
    return PickPreview(
        project_slug=project_slug,
        task=task,
        chosen=tuple(_doc_entry(doc=doc) for doc in selection.chosen),
        dropped=tuple(_doc_entry(doc=doc) for doc in selection.dropped),
        total_lines=selection.total_lines,
        reason=selection.reason,
    ).as_dict()


def pick_payload(*, project_slug: str, task: str, budget: int) -> dict[str, object]:
    """What the picker would inject for a task, or an error the page can render."""
    if not task.strip():
        return {ERROR_FIELD: EMPTY_TASK_MESSAGE}
    try:
        from ..index import open_graph_store
        from ..picker import BudgetedPicker
        from ..registry import load_registry
    except ImportError as cause:
        return {ERROR_FIELD: f"picker is unavailable: {cause}"}
    project = load_registry().get(project_slug)
    if project is None:
        return {ERROR_FIELD: f"no project registered under {project_slug!r}"}
    try:
        picker = BudgetedPicker(graph_store=open_graph_store())
        selection = picker.pick(project=project, task_context=task, line_budget=budget)
    except Exception as cause:
        return {ERROR_FIELD: f"selection failed: {cause}"}
    return _preview_from(project_slug=project_slug, task=task, selection=selection)


def sessions_payload() -> dict[str, object]:
    """Every session that has reported recently, plus its declared intent."""
    try:
        from ..live import LiveStore
    except ImportError:
        return {SESSIONS_FIELD: []}
    try:
        found = LiveStore().live_sessions()
    except Exception as cause:
        return {SESSIONS_FIELD: [], ERROR_FIELD: str(cause)}
    return {SESSIONS_FIELD: [session.as_dict() for session in found]}


def steer_payload(*, session_id: str, action: str, body: str) -> dict[str, object]:
    """Queue a steering instruction for a session."""
    try:
        from ..live import LiveStore, SteeringAction
    except ImportError as cause:
        return {ERROR_FIELD: f"steering is unavailable: {cause}"}
    if not session_id.strip():
        return {ERROR_FIELD: "name a session to steer"}
    try:
        chosen = SteeringAction(action)
    except ValueError:
        return {ERROR_FIELD: f"unknown action {action!r}"}
    message = LiveStore().steer(session_id=session_id, action=chosen, body=body)
    return {OK_FIELD: True, "message": message.as_dict()}


def collisions_payload() -> dict[str, object]:
    """Working sessions whose declared paths overlap."""
    try:
        from ..live import LiveStore
        from ..live.collisions import collisions_among
    except ImportError as cause:
        return {COLLISIONS_FIELD: [], ERROR_FIELD: str(cause)}
    try:
        found = collisions_among(sessions=LiveStore().live_sessions())
    except Exception as cause:
        return {COLLISIONS_FIELD: [], ERROR_FIELD: str(cause)}
    return {COLLISIONS_FIELD: [collision.as_dict() for collision in found]}


def decisions_payload() -> dict[str, object]:
    """Logged decisions nobody has acknowledged."""
    try:
        from ..decisions import DecisionStore
    except ImportError as cause:
        return {DECISIONS_FIELD: [], ERROR_FIELD: str(cause)}
    try:
        pending = DecisionStore().pending()
    except Exception as cause:
        return {DECISIONS_FIELD: [], ERROR_FIELD: str(cause)}
    return {DECISIONS_FIELD: [decision.as_dict() for decision in pending]}


def ack_payload(*, entry_id: str) -> dict[str, object]:
    """Mark one logged decision as seen."""
    if not entry_id:
        return {ERROR_FIELD: "no decision named"}
    from ..decisions import DecisionStore

    if DecisionStore().acknowledge(entry_id=entry_id):
        return {"ok": True, "entry_id": entry_id}
    return {ERROR_FIELD: f"no unacknowledged decision {entry_id!r}"}


def todos_payload() -> dict[str, object]:
    """The day view: overdue, a group per day to the horizon, undated, done today."""
    try:
        from ..todo import build_day_view, open_counts_by_project
    except ImportError as cause:
        return {GROUPS_FIELD: [], ERROR_FIELD: f"{TODOS_UNAVAILABLE}: {cause}"}
    try:
        from ..constants import TODO_PRIORITIES
        from ..todo import TodoStore

        view = build_day_view()
        counts = open_counts_by_project()
        open_todos = TodoStore().open_todos()
    except Exception as cause:
        return {GROUPS_FIELD: [], ERROR_FIELD: f"{TODOS_UNAVAILABLE}: {cause}"}
    board = task_board_summary()
    return {
        **view.as_dict(),
        PROJECT_COUNTS_FIELD: counts,
        OPEN_TODOS_FIELD: [todo.as_dict() for todo in open_todos],
        PRIORITIES_FIELD: list(TODO_PRIORITIES),
        **board,
        TODO_ATTENTION_COUNT_FIELD: view.attention_count,
        ATTENTION_COUNT_FIELD: view.attention_count + int(board[TASK_WAITING_COUNT_FIELD]),
    }


def task_board_summary() -> dict[str, object]:
    """The Needs you count, with `task_board_ok` false when the board or any task file was
    unreadable (so the count may be short) and `task_problem_count` the unreadable files."""
    try:
        from ..taskboard import load_board

        board = load_board()
    except Exception:  # noqa: BLE001 - a board problem must not break the todo view
        return {
            TASK_NEEDS_YOU_COUNT_FIELD: 0,
            TASK_WAITING_COUNT_FIELD: 0,
            TASK_BOARD_OK_FIELD: False,
            TASK_PROBLEM_COUNT_FIELD: 0,
        }
    return {
        TASK_NEEDS_YOU_COUNT_FIELD: board.needs_you_count,
        TASK_WAITING_COUNT_FIELD: board.waiting_on_you_count,
        TASK_BOARD_OK_FIELD: not board.problems,
        TASK_PROBLEM_COUNT_FIELD: len(board.problems),
    }


def tasks_payload() -> dict[str, object]:
    """The task board: six groups, the needs-you count and the card metrics."""
    try:
        from ..taskboard import load_board
    except ImportError as cause:
        return {GROUPS_FIELD: [], ERROR_FIELD: f"{TASKS_UNAVAILABLE}: {cause}"}
    try:
        return load_board().as_dict()
    except Exception as cause:  # noqa: BLE001 - the page renders the error
        return {GROUPS_FIELD: [], ERROR_FIELD: f"{TASKS_UNAVAILABLE}: {cause}"}


def _task_write(*, write: Callable[[], Task], task_id: str) -> dict[str, object]:
    """Run one board write, turning the store's refusals into an error the page shows."""
    try:
        from ..task.model import InvalidTaskValueError, TaskParseError
        from ..task.store import TaskLockTimeoutError, TaskNotFoundError
        from ..taskboard.actions import (
            CardChangedError,
            UnknownMilestoneError,
            WrongStepError,
        )
    except ImportError as cause:
        return {ERROR_FIELD: f"{TASKS_UNAVAILABLE}: {cause}"}
    refusals = (
        InvalidTaskValueError,
        TaskParseError,
        TaskLockTimeoutError,
        WrongStepError,
        CardChangedError,
        UnknownMilestoneError,
    )
    try:
        task = write()
    except TaskNotFoundError:
        return {ERROR_FIELD: f"no task {task_id!r}"}
    except refusals as bad:
        return {ERROR_FIELD: str(bad)}
    return {OK_FIELD: True, "task_id": task.task_id, "step": task.step}


def _kick_after(*, payload: dict[str, object]) -> dict[str, object]:
    """Start a runner pass when the write landed, so the runner sees it at once."""
    if payload.get(OK_FIELD):
        try:
            from ..taskrun import api as taskrun_api
        except ImportError:
            return payload
        taskrun_api.kick()
    return payload


def task_sync_payload() -> dict[str, object]:
    """Bring task changes from other machines in now and not with the next timed sync. The
    page asks while a go waits for the runner's receipt; `started` says whether a sync began."""
    try:
        from ..task.resync import start_sync
    except ImportError as cause:
        return {ERROR_FIELD: f"{TASKS_UNAVAILABLE}: {cause}"}
    return {OK_FIELD: True, SYNC_STARTED_FIELD: start_sync()}


def task_kick_payload() -> dict[str, object]:
    """Wake the runner, on this machine or the one it runs on, and start a sync so what it
    writes comes back. `kicked` is False when the settings name nothing to run."""
    try:
        from ..task.resync import start_sync
        from ..taskrun import api as taskrun_api
    except ImportError as cause:
        return {ERROR_FIELD: f"{TASKS_UNAVAILABLE}: {cause}"}
    is_kickable = bool(taskrun_api.kick_command())
    taskrun_api.kick()
    return {OK_FIELD: True, KICKED_FIELD: is_kickable, SYNC_STARTED_FIELD: start_sync()}


def task_add_payload(*, title: str) -> dict[str, object]:
    """Capture a task from the board's add box."""
    if not title.strip():
        return {ERROR_FIELD: EMPTY_TASK_TITLE_MESSAGE}
    from ..taskboard.actions import add_task

    return _kick_after(payload=_task_write(write=lambda: add_task(title=title.strip()), task_id=""))


def task_go_payload(*, task_id: str, updated_at: str, card_mark: str) -> dict[str, object]:
    """Record a go from the dashboard for the card shown, `card_mark`, at `updated_at`."""
    if not task_id.strip():
        return {ERROR_FIELD: NO_TASK_NAMED_MESSAGE}
    from ..taskboard.actions import go_task

    return _kick_after(
        payload=_task_write(
            write=lambda: go_task(
                task_id=task_id.strip(), seen_updated_at=updated_at, seen_card=card_mark
            ),
            task_id=task_id,
        )
    )


def task_say_payload(*, task_id: str, text: str) -> dict[str, object]:
    """Send one message from the board's reply box to a task's thread."""
    if not task_id.strip():
        return {ERROR_FIELD: NO_TASK_NAMED_MESSAGE}
    if not text.strip():
        return {ERROR_FIELD: EMPTY_TASK_MESSAGE_TEXT}
    from ..task.store import TaskStore
    from ..taskrun.closing import with_owner_reply

    return _kick_after(
        payload=_task_write(
            write=lambda: TaskStore().edit(
                task_id=task_id.strip(),
                message="message from dashboard",
                change=lambda task: with_owner_reply(task=task, text=text),
            ),
            task_id=task_id,
        )
    )


def task_decided_payload(*, task_id: str, reverse: bool) -> dict[str, object]:
    """Mark a start by the autonomy rule as seen; with `reverse`, also ask for it undone."""
    if not task_id.strip():
        return {ERROR_FIELD: NO_TASK_NAMED_MESSAGE}
    from ..task.store import TaskStore
    from ..taskrun.autonomy import mark_decided

    return _kick_after(
        payload=_task_write(
            write=lambda: TaskStore().edit(
                task_id=task_id.strip(),
                message="rule start reversal asked" if reverse else "rule start seen",
                change=lambda task: mark_decided(task=task, reverse=reverse),
            ),
            task_id=task_id,
        )
    )


def task_answer_payload(
    *, task_id: str, brief_id: str, revision: str, answer: str
) -> dict[str, object]:
    """Answer one open question from the board, refused if it changed since the page loaded."""
    if not task_id.strip():
        return {ERROR_FIELD: NO_TASK_NAMED_MESSAGE}
    if not answer.strip():
        return {ERROR_FIELD: EMPTY_TASK_MESSAGE_TEXT}
    from ..task import answer_brief
    from ..task.store import TaskStore

    return _kick_after(
        payload=_task_write(
            write=lambda: TaskStore().edit(
                task_id=task_id.strip(),
                message=f"answer {brief_id} from dashboard",
                change=lambda task: answer_brief(
                    task=task, brief_id=brief_id.strip(), revision=revision.strip(), answer=answer
                ),
            ),
            task_id=task_id,
        )
    )


def task_resume_payload(*, task_id: str, updated_at: str) -> dict[str, object]:
    """Hand one stalled task, as the page showed it at `updated_at`, to the runner."""
    if not task_id.strip():
        return {ERROR_FIELD: NO_TASK_NAMED_MESSAGE}
    from ..taskboard.actions import resume_task

    return _kick_after(
        payload=_task_write(
            write=lambda: resume_task(task_id=task_id.strip(), seen_updated_at=updated_at),
            task_id=task_id,
        )
    )


def task_state_payload(*, task_id: str, action: str) -> dict[str, object]:
    """keep, discard, done, drop or reopen one task."""
    from ..taskboard.actions import STATE_ACTIONS, change_state

    if not task_id.strip():
        return {ERROR_FIELD: NO_TASK_NAMED_MESSAGE}
    if action not in STATE_ACTIONS:
        return {ERROR_FIELD: f"unknown action {action!r}"}
    return _task_write(
        write=lambda: change_state(task_id=task_id.strip(), action=action), task_id=task_id
    )


def lead_approve_payload(*, project: str, milestone: str, digest: str) -> dict[str, object]:
    """Approve the lead plan shown with `digest`; the runner hands out its tasks."""
    from ..lead.handout import HandOutError, approve_plan
    from ..lead.plan_file import UnsafeNameError

    try:
        approve_plan(project=project, milestone=milestone, seen=digest, by="dashboard")
    except (OSError, UnsafeNameError, HandOutError) as problem:
        return {ERROR_FIELD: str(problem)}
    return _kick_after(payload={"ok": True})


def lead_plans_payload() -> dict[str, object]:
    """Every lead plan on file, or an error the page shows."""
    try:
        from ..lead.plans import plans_payload

        return plans_payload()
    except Exception as cause:  # noqa: BLE001 - the page renders the error
        return {"plans": [], ERROR_FIELD: f"{LEAD_PLANS_UNAVAILABLE}: {cause}"}


def project_page_payload(*, slug: str) -> dict[str, object]:
    """One project's milestones with its tasks under them, or an error the page shows."""
    if not slug.strip():
        return {ERROR_FIELD: NO_PROJECT_NAMED_MESSAGE}
    try:
        from ..taskboard.project import load_project_view

        view = load_project_view(slug=slug.strip())
    except Exception as cause:  # noqa: BLE001 - the page renders the error
        return {ERROR_FIELD: f"{PROJECT_UNAVAILABLE}: {cause}"}
    if view is None:
        return {ERROR_FIELD: f"no project {slug!r}"}
    return view.as_dict()


def project_plan_doc_payload(*, slug: str, plan_doc: str) -> dict[str, object]:
    """Pin the document a project's milestones are read from."""
    if not slug.strip():
        return {ERROR_FIELD: NO_PROJECT_NAMED_MESSAGE}
    if not plan_doc.strip():
        return {ERROR_FIELD: NO_PLAN_DOC_NAMED_MESSAGE}
    try:
        from ..taskboard.project import pin_plan_doc

        pinned = pin_plan_doc(slug=slug.strip(), plan_doc=plan_doc.strip())
    except Exception as cause:  # noqa: BLE001 - the page renders the error
        return {ERROR_FIELD: str(cause)}
    if pinned is None:
        return {ERROR_FIELD: f"no project {slug!r}"}
    return {OK_FIELD: True, "plan_doc": pinned.plan_doc or ""}


def task_milestones_payload() -> dict[str, object]:
    """Per open task that has one, its milestone; empty with an error when plans cannot load."""
    try:
        from ..taskboard.project import load_open_task_milestones

        return {TASK_MILESTONES_FIELD: load_open_task_milestones()}
    except Exception as cause:  # noqa: BLE001 - the task list still renders without chips
        return {TASK_MILESTONES_FIELD: {}, ERROR_FIELD: f"{PROJECT_UNAVAILABLE}: {cause}"}


def task_milestone_payload(*, task_id: str, milestone: str) -> dict[str, object]:
    """File one task under a milestone of its project's plan. `none` keeps it out of every
    milestone and `auto` leaves the choice to its ticket; a request that names nothing is
    refused, so a dropped field never clears what was set."""
    from ..constants import TASK_MILESTONE_BY_TICKET
    from ..taskboard.actions import file_under

    if not task_id.strip():
        return {ERROR_FIELD: NO_TASK_NAMED_MESSAGE}
    wanted = milestone.strip()
    if not wanted:
        return {ERROR_FIELD: NO_MILESTONE_NAMED_MESSAGE}
    key = "" if wanted == TASK_MILESTONE_BY_TICKET else wanted
    return _task_write(
        write=lambda: file_under(task_id=task_id.strip(), milestone=key), task_id=task_id
    )


def todo_add_payload(
    *, title: str, due: str, project_slug: str, priority: str = ""
) -> dict[str, object]:
    """Capture a todo from the dashboard, reading the due date a human typed."""
    try:
        from ..constants import TODO_MAX_TITLE_CHARS
        from ..todo import (
            TodoStore,
            UnknownPriorityError,
            UnparseableDueDateError,
            parse_due,
            parse_priority,
        )
    except ImportError as cause:
        return {ERROR_FIELD: f"{TODOS_UNAVAILABLE}: {cause}"}
    if not title.strip():
        return {ERROR_FIELD: EMPTY_TITLE_MESSAGE}
    try:
        due_date = parse_due(text=due) if due.strip() else None
        level = parse_priority(text=priority)
    except (UnparseableDueDateError, UnknownPriorityError) as bad:
        return {ERROR_FIELD: str(bad)}
    added = TodoStore().add(
        title=title.strip()[:TODO_MAX_TITLE_CHARS],
        due=due_date,
        project_slug=project_slug.strip() or None,
        priority=level,
    )
    return {OK_FIELD: True, "todo": added.as_dict()}


def todo_priority_payload(*, todo_id: str, priority: str) -> dict[str, object]:
    """Change one todo's priority."""
    try:
        from ..todo import TodoStore, UnknownPriorityError, parse_priority
    except ImportError as cause:
        return {ERROR_FIELD: f"{TODOS_UNAVAILABLE}: {cause}"}
    if not todo_id.strip():
        return {ERROR_FIELD: "name a todo"}
    try:
        level = parse_priority(text=priority)
    except UnknownPriorityError as bad:
        return {ERROR_FIELD: str(bad)}
    if not TodoStore().prioritize(todo_id=todo_id, priority=level):
        return {ERROR_FIELD: f"no todo {todo_id!r}"}
    return {OK_FIELD: True, "todo_id": todo_id, "priority": level}


def todo_state_payload(*, todo_id: str, action: str) -> dict[str, object]:
    """Complete, reopen, or drop one todo."""
    try:
        from ..todo import TodoStore
    except ImportError as cause:
        return {ERROR_FIELD: f"{TODOS_UNAVAILABLE}: {cause}"}
    if not todo_id.strip():
        return {ERROR_FIELD: "name a todo"}
    store = TodoStore()
    verbs = {"done": store.complete, "reopen": store.reopen, "drop": store.drop}
    apply_action = verbs.get(action)
    if apply_action is None:
        return {ERROR_FIELD: f"unknown action {action!r}"}
    if not apply_action(todo_id=todo_id):
        return {ERROR_FIELD: f"no todo {todo_id!r}"}
    return {OK_FIELD: True, "todo_id": todo_id}


def todo_defer_payload(*, todo_id: str, due: str) -> dict[str, object]:
    """Move one todo to another day, or to no day at all."""
    try:
        from ..todo import TodoStore, UnparseableDueDateError, parse_due
    except ImportError as cause:
        return {ERROR_FIELD: f"{TODOS_UNAVAILABLE}: {cause}"}
    try:
        due_date = parse_due(text=due) if due.strip() else None
    except UnparseableDueDateError as bad:
        return {ERROR_FIELD: str(bad)}
    if not TodoStore().defer(todo_id=todo_id, due=due_date):
        return {ERROR_FIELD: f"no todo {todo_id!r}"}
    return {OK_FIELD: True, "todo_id": todo_id, "due": due_date}


def proposals_payload() -> dict[str, object]:
    """Proposals waiting on a decision, newest first."""
    try:
        from ..proposals import ProposalStore
    except ImportError:
        return {PROPOSALS_FIELD: []}
    try:
        pending = ProposalStore().pending()
    except Exception as cause:
        return {PROPOSALS_FIELD: [], ERROR_FIELD: str(cause)}
    return {PROPOSALS_FIELD: [proposal.as_dict() for proposal in pending]}


def decide_payload(*, proposal_id: str, accept: bool) -> dict[str, object]:
    """Accept or reject a proposal, applying the edit when accepted."""
    try:
        from ..proposals import decide_proposal
    except ImportError as cause:
        return {ERROR_FIELD: f"proposals are unavailable: {cause}"}
    if not proposal_id.strip():
        return {ERROR_FIELD: "name a proposal to decide"}
    succeeded, message = decide_proposal(proposal_id=proposal_id, accept=accept)
    if not succeeded:
        return {ERROR_FIELD: message}
    return {OK_FIELD: True, "message": message}
