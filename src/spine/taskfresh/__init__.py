"""Keep task records true: fill branch, worktree, pull request and ticket from the worktree
registry and GitHub, close tasks whose pull request merged, and write `<tasks dir>/_audit.md`."""

from __future__ import annotations

import argparse
import sys
from datetime import datetime

from ..cli import EXIT_OK
from ..task.store import TaskStore
from .run import FreshReport, run_fresh
from .sources import default_gh_runner, worktree_notes_path

__all__ = ["FreshReport", "register_subcommand", "run_fresh"]


def _print_to_stderr(line: str) -> None:
    print(line, file=sys.stderr)


def _summary(*, report: FreshReport, is_dry_run: bool) -> list[str]:
    verb = "would change" if is_dry_run else "changed"
    lines = [f"{plan.task_id}: {'; '.join(plan.events)}" for plan in report.changed]
    if is_dry_run:
        audit_state = "not written (dry run)"
    elif report.is_audit_written:
        audit_state = f"written to {report.audit_path}"
    else:
        audit_state = f"unchanged at {report.audit_path}"
    lines.append(
        f"{len(report.plans)} open tasks checked, {len(report.changed)} {verb}, "
        + f"{len(report.mismatches)} mismatches, {len(report.stale)} stale, "
        + f"{len(report.unmoved)} unmoved; audit {audit_state}"
    )
    return lines


def _notify_lines() -> list[str]:
    """Send what is due to Chris after the pass; a broken notifier never fails the pass."""
    try:
        from ..notify import notify_pass

        return notify_pass(is_dry_run=False)
    except Exception as failure:  # noqa: BLE001 - the task pass already succeeded.
        return [f"notify failed: {failure}"]


def _handle_run(args: argparse.Namespace) -> int:
    is_dry_run = bool(args.dry_run)
    report = run_fresh(
        store=TaskStore(),
        registry_path=worktree_notes_path(),
        runner=default_gh_runner,
        now=datetime.now().astimezone(),
        is_dry_run=is_dry_run,
        log=_print_to_stderr,
    )
    for line in _summary(report=report, is_dry_run=is_dry_run):
        print(line)
    if not is_dry_run:
        for line in _notify_lines():
            print(line)
    if is_dry_run:
        print()
        print(report.audit_text, end="")
    return EXIT_OK


def register_subcommand(subparsers: argparse._SubParsersAction) -> None:
    """Attach `spine taskfresh` to the CLI."""
    parser = subparsers.add_parser(
        "taskfresh", help="Fill task fields from worktrees and GitHub; write the task audit."
    )
    verbs = parser.add_subparsers(dest="taskfresh_command", metavar="VERB")
    run_parser = verbs.add_parser("run", help="One pass over every open task.")
    run_parser.add_argument(
        "--dry-run", action="store_true", help="Print what would change; write nothing."
    )
    run_parser.set_defaults(handler=_handle_run)
