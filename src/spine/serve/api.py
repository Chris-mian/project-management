"""Request handling for the dashboard, independent of the socket layer."""

from __future__ import annotations

from ..dashboard import PickPreview
from ..model import Doc, Selection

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
HEALTH_UNAVAILABLE = "health analysis is unavailable"
EMPTY_TASK_MESSAGE = "describe a task to see what spine would load"
TODOS_UNAVAILABLE = "todos are unavailable"
EMPTY_TITLE_MESSAGE = "a todo needs a title"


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
    return {
        **view.as_dict(),
        PROJECT_COUNTS_FIELD: counts,
        OPEN_TODOS_FIELD: [todo.as_dict() for todo in open_todos],
        PRIORITIES_FIELD: list(TODO_PRIORITIES),
    }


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
