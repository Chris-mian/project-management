"""Session-start project context."""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

from ..cli import EXIT_ERROR, EXIT_OK
from ..constants import (
    AMBIGUOUS_PICK_CONFIDENCE,
    EXACT_MATCH_CONFIDENCE,
    MODEL_PICK_CONFIDENCE,
    MODEL_PICK_NO_PROJECT_SLUG,
    MODEL_UNAVAILABLE_RETRY_LIMIT,
    PICK_REASON_AMBIGUOUS_INDEX,
    PICK_REASON_ATTACHED,
    PICK_REASON_MODEL_NONE,
    PICK_REASON_MODEL_PICK,
    PICK_REASON_MODEL_UNAVAILABLE,
    SESSION_CONTEXT_TOTAL_BUDGET,
    SPINE_DISABLED_ENV_VAR,
    SPINE_SESSION_ID_ENV_VAR,
    TASK_CONTEXT_LINE_BUDGET,
)
from ..model import Doc, Project, Selection
from ..relevance import CatalogEntry
from .attach import (
    AMBIGUOUS_ATTACHMENT_SOURCE,
    TASK_SOURCE,
    Attachment,
    attach,
    current_branch,
    current_repo,
)
from .render import (
    DOC_SEPARATOR,
    always_read,
    must_read_paths,
    render_ambiguity,
    render_brief_index,
    render_context,
    render_must_read,
    render_overflow,
    render_project,
    render_task_context,
    render_unavailable_index,
)

__all__ = [
    "Attachment",
    "always_read",
    "attach",
    "context_for",
    "current_branch",
    "current_repo",
    "must_read_paths",
    "record_attachment",
    "register_subcommand",
    "registered_corpora",
    "render_ambiguity",
    "render_brief_index",
    "render_context",
    "render_must_read",
    "render_project",
    "render_task_context",
    "render_unavailable_index",
    "task_context_for",
]


def context_for(*, cwd: Path, session_id: str | None, budget: int) -> str:
    """The injection payload for a session, the disambiguation prompt when several
    projects tie, or empty when none applies."""
    from ..index import load_corpus

    attachment = attach(cwd=cwd, session_id=session_id)
    attached = [
        project for project in attachment.projects if project.docs_dir.is_dir()
    ]
    if not attached:
        candidates = tuple(
            project for project in attachment.ambiguous if project.docs_dir.is_dir()
        )
        if not candidates:
            return render_ambiguity(projects=attachment.ambiguous)
        record_attachment(
            session_id=session_id,
            projects=candidates,
            confidence=AMBIGUOUS_PICK_CONFIDENCE,
            reason=PICK_REASON_AMBIGUOUS_INDEX,
        )
        return render_brief_index(
            corpora=tuple(
                (project, load_corpus(docs_dir=project.docs_dir, project_slug=project.slug))
                for project in candidates
            )
        )
    record_attachment(
        session_id=session_id,
        projects=tuple(attached),
        confidence=EXACT_MATCH_CONFIDENCE,
        reason=PICK_REASON_ATTACHED,
    )
    share = max(budget // len(attached), 1)
    blocks = [
        render_project(
            project=project,
            docs=load_corpus(docs_dir=project.docs_dir, project_slug=project.slug),
            budget=share,
        )
        for project in attached
    ]
    return render_context(rendered_projects=tuple(blocks), budget=budget)


def record_attachment(
    *,
    session_id: str | None,
    projects: tuple[Project, ...],
    confidence: float,
    reason: str,
) -> None:
    """Record which projects a session belongs to, one row each and no chosen documents.

    A resolved session records at full confidence; a tied one records every candidate at zero,
    which says the cluster is known and the project is not.
    """
    from ..picker.record import SqlitePickRecorder

    if not session_id:
        return
    recorder = SqlitePickRecorder()
    empty = Selection(chosen=(), dropped=(), total_lines=0, reason=reason)
    for project in projects:
        recorder.record(
            session_id=session_id,
            project_slug=project.slug,
            selection=empty,
            confidence=confidence,
        )


TASK_CONTEXT_HEADER = "# For this task"


@dataclass(frozen=True, slots=True)
class TaskPick:
    """A task block and whether the pick is final; an unanswered model leaves it open."""

    text: str
    is_settled: bool


def task_context_for(*, cwd: Path, session_id: str | None, task: str, budget: int) -> str:
    """Task-relevant documents for a session, chosen by the relevance model and recorded.

    A session with no bound task picks once. A session with a bound task picks once per task
    id and goal, so binding a new task, or setting its goal, picks again.

    A model that could not answer settles nothing, so the next prompt asks again. Only the first
    unanswered prompt for a session or task shows anything; after MODEL_UNAVAILABLE_RETRY_LIMIT
    of them spine stops asking for that session or task. Returns empty when no project has
    documents, when this session (or this task) already had a pick, or when the model judged
    nothing relevant.
    """
    from ..picker.record import has_pick_for_session
    from .bound import bound_task, last_picked_task, pick_key, remember_picked_task

    if not session_id or not task.strip():
        return ""
    bound = bound_task(session_id=session_id)
    if bound is None:
        if has_pick_for_session(session_id=session_id):
            return ""
        scope = MODEL_PICK_NO_PROJECT_SLUG
        if _outages(session_id=session_id, scope=scope) >= MODEL_UNAVAILABLE_RETRY_LIMIT:
            return ""
        pick = _task_payload(
            cwd=cwd, session_id=session_id, topic=task, budget=budget, scope=scope
        )
        return pick.text if pick is not None else ""
    key = pick_key(task=bound)
    if last_picked_task(session_id=session_id) == key:
        return ""
    if _outages(session_id=session_id, scope=key) >= MODEL_UNAVAILABLE_RETRY_LIMIT:
        remember_picked_task(session_id=session_id, key=key)
        return ""
    topic = "\n".join(part for part in (bound.title, task) if part.strip())
    pick = _task_payload(cwd=cwd, session_id=session_id, topic=topic, budget=budget, scope=key)
    if pick is None:
        return ""
    if pick.is_settled:
        remember_picked_task(session_id=session_id, key=key)
    return pick.text


def _outages(*, session_id: str, scope: str) -> int:
    """Unanswered picks recorded so far for this session's task, or for the session when unbound."""
    from ..picker.record import count_reason_for_session

    return count_reason_for_session(
        session_id=session_id, reason=PICK_REASON_MODEL_UNAVAILABLE, project_slug=scope
    )


def _task_payload(
    *, cwd: Path, session_id: str, topic: str, budget: int, scope: str
) -> TaskPick | None:
    """The `# For this task` block: a task goal's must-read files first, then chosen documents.

    The corpus is every registered project's documents, whatever folder the session is in.
    None means there was nothing to choose from and no must-read, so no pick was made. An
    unanswered pick shows the block only the first time for its scope; a repeat shows nothing.
    """
    attachment = attach(cwd=cwd, session_id=session_id, opening_prompt=topic)
    must_read = (
        render_must_read(project=attachment.projects[0])
        if attachment.source == TASK_SOURCE and attachment.projects
        else ""
    )
    corpora = registered_corpora()
    if not corpora and not must_read:
        return None
    blocks: list[str] = [must_read] if must_read else []
    is_settled = True
    if corpora:
        was_down_before = _outages(session_id=session_id, scope=scope) > 0
        judged, is_settled = _judged_blocks(
            corpora=corpora, session_id=session_id, task=topic, budget=budget, scope=scope
        )
        if not is_settled and was_down_before:
            return TaskPick(text="", is_settled=False)
        blocks.extend(judged)
    if not blocks:
        return TaskPick(text="", is_settled=is_settled)
    return TaskPick(
        text=DOC_SEPARATOR.join((TASK_CONTEXT_HEADER, *blocks)), is_settled=is_settled
    )


def registered_corpora() -> tuple[tuple[Project, tuple[Doc, ...]], ...]:
    """Every registered project that has documents on disk, with its whole documents.

    Read from the docs folders, never the graph store, which can hold documents since deleted.
    Log entries are left out: the model chooses among files, not sections.
    """
    from ..index import load_corpus
    from ..registry import load_registry

    found: list[tuple[Project, tuple[Doc, ...]]] = []
    for project in load_registry().all_projects():
        if not project.docs_dir.is_dir():
            continue
        try:
            loaded = load_corpus(docs_dir=project.docs_dir, project_slug=project.slug)
        except (OSError, ValueError) as cause:
            print(f"spine: skipped {project.slug} documents: {cause}", file=sys.stderr)
            continue
        docs = tuple(doc for doc in loaded if not doc.is_entry)
        if docs:
            found.append((project, docs))
    return tuple(found)


def _catalog(
    *, corpora: tuple[tuple[Project, tuple[Doc, ...]], ...]
) -> tuple[tuple[CatalogEntry, ...], dict[str, tuple[Project, Doc]]]:
    """One catalog line per document, and the document behind each key."""
    entries: list[CatalogEntry] = []
    by_key: dict[str, tuple[Project, Doc]] = {}
    for project, docs in corpora:
        for doc in docs:
            if doc.doc_id in by_key:
                continue
            by_key[doc.doc_id] = (project, doc)
            entries.append(
                CatalogEntry(
                    key=doc.doc_id,
                    project_name=project.name,
                    title=doc.title,
                    brief=doc.brief or doc.title,
                )
            )
    return tuple(entries), by_key


def _judged_blocks(
    *,
    corpora: tuple[tuple[Project, tuple[Doc, ...]], ...],
    session_id: str,
    task: str,
    budget: int,
    scope: str,
) -> tuple[list[str], bool]:
    """Rendered blocks for the documents the model chose, and whether the pick is settled.

    Bodies go in the model's order while they fit the budget; a chosen document that does not
    fit is listed by path instead, never dropped. An unanswered model gives the index of every
    document and records a row under its scope that leaves the next prompt free to ask again.
    """
    from .. import relevance
    from ..classify.client import ModelUnavailableError

    catalog, by_key = _catalog(corpora=corpora)
    try:
        keys = relevance.default_judge().relevant_docs(task=task, catalog=catalog)
    except ModelUnavailableError:
        _record_model_row(
            session_id=session_id, reason=PICK_REASON_MODEL_UNAVAILABLE, project_slug=scope
        )
        index = render_unavailable_index(corpora=corpora, budget=budget)
        return ([index] if index else []), False
    chosen = [by_key[key] for key in dict.fromkeys(keys) if key in by_key]
    if not chosen:
        _record_model_row(
            session_id=session_id,
            reason=PICK_REASON_MODEL_NONE,
            project_slug=MODEL_PICK_NO_PROJECT_SLUG,
        )
        return [], True
    fitted: list[tuple[Project, Doc]] = []
    overflow: list[tuple[Project, Doc]] = []
    spent = 0
    for project, doc in chosen:
        if spent + doc.line_count <= budget:
            fitted.append((project, doc))
            spent += doc.line_count
        else:
            overflow.append((project, doc))
    _record_model_picks(session_id=session_id, fitted=fitted, overflow=overflow)
    projects_in_order = list(dict.fromkeys(project.slug for project, _ in fitted))
    blocks = [
        render_task_context(
            project=next(project for project, _ in fitted if project.slug == slug),
            docs=tuple(doc for project, doc in fitted if project.slug == slug),
        )
        for slug in projects_in_order
    ]
    listed = render_overflow(docs=tuple(doc for _, doc in overflow))
    if listed:
        blocks.append(listed)
    return blocks, True


def _record_model_row(*, session_id: str, reason: str, project_slug: str) -> None:
    """One row for a model pick that touched no project, under the slug given."""
    from ..picker.record import SqlitePickRecorder

    SqlitePickRecorder().record(
        session_id=session_id,
        project_slug=project_slug,
        selection=Selection(chosen=(), reason=reason),
        confidence=MODEL_PICK_CONFIDENCE,
    )


def _record_model_picks(
    *,
    session_id: str,
    fitted: list[tuple[Project, Doc]],
    overflow: list[tuple[Project, Doc]],
) -> None:
    """One row per project the model chose from: bodies given as chosen, listed ones as dropped."""
    from ..picker.record import SqlitePickRecorder

    recorder = SqlitePickRecorder()
    slugs = dict.fromkeys(project.slug for project, _ in (*fitted, *overflow))
    for slug in slugs:
        given = tuple(doc for project, doc in fitted if project.slug == slug)
        listed = tuple(doc for project, doc in overflow if project.slug == slug)
        recorder.record(
            session_id=session_id,
            project_slug=slug,
            selection=Selection(
                chosen=given,
                dropped=listed,
                total_lines=sum(doc.line_count for doc in given),
                reason=PICK_REASON_MODEL_PICK,
            ),
            confidence=MODEL_PICK_CONFIDENCE,
        )


def _session_id_from(*, override: str | None) -> str | None:
    import os

    return override or os.environ.get(SPINE_SESSION_ID_ENV_VAR)


def _handle_context(args: argparse.Namespace) -> int:
    import os

    if os.environ.get(SPINE_DISABLED_ENV_VAR):
        return EXIT_OK
    try:
        payload = context_for(
            cwd=Path(args.cwd).expanduser() if args.cwd else Path.cwd(),
            session_id=_session_id_from(override=args.session),
            budget=args.budget,
        )
    except Exception as cause:
        print(f"spine: could not build project context: {cause}", file=sys.stderr)
        return EXIT_OK
    if payload:
        print(payload)
    return EXIT_OK


def _handle_which(args: argparse.Namespace) -> int:
    attachment = attach(
        cwd=Path(args.cwd).expanduser() if args.cwd else Path.cwd(),
        session_id=_session_id_from(override=args.session),
    )
    if not attachment.projects:
        if attachment.ambiguous:
            print("ambiguous — pick one:", file=sys.stderr)
            for project in sorted(attachment.ambiguous, key=lambda found: found.slug):
                print(f"{project.slug}\t{AMBIGUOUS_ATTACHMENT_SOURCE}")
                print(f"  spine session set --project {project.slug}", file=sys.stderr)
            return EXIT_OK
        print("no project", file=sys.stderr)
        return EXIT_OK
    for project in attachment.projects:
        print(f"{project.slug}\t{attachment.source}")
    for line in attachment.evidence:
        print(f"  {line}", file=sys.stderr)
    return EXIT_OK


def _handle_task(args: argparse.Namespace) -> int:
    import os

    if os.environ.get(SPINE_DISABLED_ENV_VAR):
        return EXIT_OK
    try:
        payload = task_context_for(
            cwd=Path(args.cwd).expanduser() if args.cwd else Path.cwd(),
            session_id=_session_id_from(override=args.session),
            task=args.task,
            budget=args.budget,
        )
    except Exception as cause:
        print(f"spine: could not build task context: {cause}", file=sys.stderr)
        return EXIT_OK
    if payload:
        print(payload)
    return EXIT_OK


def _handle_mustread(args: argparse.Namespace) -> int:
    from ..registry import RegistryError, load_registry

    try:
        project = load_registry().get(args.project)
    except RegistryError as error:
        print(str(error), file=sys.stderr)
        return EXIT_ERROR
    if project is None:
        print(f"no project {args.project!r}", file=sys.stderr)
        return EXIT_ERROR
    for path in must_read_paths(project=project):
        print(path)
    return EXIT_OK


def register_subcommand(subparsers: argparse._SubParsersAction) -> None:
    """Attach `spine context` to the CLI."""
    parser = subparsers.add_parser("context", help="Project context for a starting session.")
    parser.add_argument("--cwd", default=None, help="Directory to resolve from.")
    parser.add_argument("--session", default=None, help="Session id; defaults to the environment.")
    parser.add_argument(
        "--budget", type=int, default=SESSION_CONTEXT_TOTAL_BUDGET, help="Line budget."
    )
    parser.set_defaults(handler=_handle_context)

    verbs = parser.add_subparsers(dest="context_command", metavar="VERB")
    which = verbs.add_parser("which", help="Print which projects this session attaches to.")
    which.add_argument("--cwd", default=None)
    which.add_argument("--session", default=None)
    which.set_defaults(handler=_handle_which)

    task = verbs.add_parser("task", help="Documents for what this session is about to do.")
    task.add_argument("--task", required=True, help="What the session is about to work on.")
    task.add_argument("--cwd", default=None)
    task.add_argument("--session", default=None)
    task.add_argument(
        "--budget", type=int, default=TASK_CONTEXT_LINE_BUDGET, help="Line budget."
    )
    task.set_defaults(handler=_handle_task)

    mustread = verbs.add_parser(
        "mustread", help="Print a project's must-read paths, one per line."
    )
    mustread.add_argument("--project", required=True, help="Project slug.")
    mustread.set_defaults(handler=_handle_mustread)
