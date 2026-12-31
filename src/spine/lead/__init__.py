"""The lead: a read-only plan for a milestone with its manifest, and the morning briefing."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime

from ..cli import EXIT_ERROR, EXIT_OK

EXIT_UNKNOWN_PROJECT = 4


def _facts_for(*, project_slug: str, milestone: str, now: datetime):
    """The milestone's facts from one read of the project, or None after saying why."""
    from ..taskboard.board import _registered_projects
    from ..taskboard.project import _all_tasks, _docs_of, _plan_in, project_view
    from .facts import UnknownMilestoneError, milestone_facts

    projects, _ = _registered_projects()
    project = next((known for known in projects if known.slug == project_slug), None)
    if project is None:
        print(f"no project registered under {project_slug!r}", file=sys.stderr)
        return None
    docs = _docs_of(project=project)
    view = project_view(
        project=project,
        tasks=_all_tasks(projects=projects),
        plan=_plan_in(project=project, docs=docs),
        now=now,
    )
    try:
        return milestone_facts(view=view, key=milestone, docs=docs, now=now)
    except UnknownMilestoneError as error:
        print(str(error), file=sys.stderr)
        return None


def _handle_plan(args: argparse.Namespace) -> int:
    from ..classify.client import ModelUnavailableError
    from .client import AnthropicLead, PlanResponseError
    from .plan_file import PlanLockedError, UnsafeNameError, write_plan_file
    from .prompt import lead_prompt

    now = datetime.now().astimezone()
    facts = _facts_for(project_slug=args.project, milestone=args.milestone, now=now)
    if facts is None:
        return EXIT_UNKNOWN_PROJECT
    if args.dry_run:
        print(lead_prompt(facts=facts))
        return EXIT_OK
    try:
        plan = AnthropicLead().plan(facts=facts)
        path = write_plan_file(plan=plan, made_at=now.isoformat(timespec="seconds"))
    except (ModelUnavailableError, PlanResponseError, PlanLockedError, UnsafeNameError) as error:
        print(f"no plan written: {error}", file=sys.stderr)
        return EXIT_ERROR
    print(path)
    return EXIT_OK


def _handle_manifest(args: argparse.Namespace) -> int:
    from .manifest import ManifestError, read_manifest
    from .plan_file import UnsafeNameError, plan_path

    try:
        path = plan_path(project=args.project, milestone=args.milestone)
    except UnsafeNameError as error:
        print(str(error), file=sys.stderr)
        return EXIT_ERROR
    try:
        manifest = read_manifest(text=path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        print(f"no plan at {path}", file=sys.stderr)
        return EXIT_ERROR
    except ManifestError as error:
        print(f"{path}: {error}", file=sys.stderr)
        return EXIT_ERROR
    print(json.dumps(manifest.as_dict(), indent=2, ensure_ascii=False))
    return EXIT_OK


def _handle_briefing(args: argparse.Namespace) -> int:
    from .briefing import morning_briefing

    text = morning_briefing(now=datetime.now().astimezone())
    print(text or "nothing to report this morning")
    return EXIT_OK


def register_subcommand(subparsers: argparse._SubParsersAction) -> None:
    """Attach `spine lead` to the CLI."""
    parser = subparsers.add_parser("lead", help="The lead's plan for a milestone.")
    verbs = parser.add_subparsers(dest="lead_command", metavar="VERB")

    planner = verbs.add_parser("plan", help="Write one plan for a milestone; changes nothing else.")
    planner.add_argument("--project", required=True)
    planner.add_argument("--milestone", required=True, help="The milestone's key, e.g. m3.")
    planner.add_argument(
        "--dry-run", action="store_true", help="Print what the model would be told; no call."
    )
    planner.set_defaults(handler=_handle_plan)

    reader = verbs.add_parser("manifest", help="Print a plan's manifest as checked JSON.")
    reader.add_argument("--project", required=True)
    reader.add_argument("--milestone", required=True)
    reader.set_defaults(handler=_handle_manifest)

    briefer = verbs.add_parser("briefing", help="The morning briefing, by project.")
    briefer.set_defaults(handler=_handle_briefing)
