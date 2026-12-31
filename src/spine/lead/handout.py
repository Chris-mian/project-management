"""Approving a lead plan, and handing out its tasks.

Approval pins the exact plan text the owner saw. The runner then hands the plan's tasks out: each
task is written whole in one go, with its card and a go from the approval, and only once every
task it depends on is done. A hand-out run again never makes a task twice.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from ..constants import (
    LEAD_BODY_DIGEST_HEX,
    LEAD_FIELD_APPROVED_BODY,
    LEAD_FIELD_APPROVED_BY,
    LEAD_FIELD_HANDED_OUT,
    LEAD_HANDED_OUT_JOINER,
    LEAD_HANDED_OUT_PAIR,
    LEAD_ITEM_TEMPLATE,
    LEAD_PLAN_FILE_SUFFIX,
    LEAD_PLAN_STATUS_APPROVED,
    LEAD_PLAN_STATUS_DRAFT,
    LEAD_PLAN_STATUS_HANDED_OUT,
    LEAD_TASK_SOURCE,
    TASK_FIELD_LEAD_ITEM,
    TASK_FIELD_MILESTONE,
    TASK_GO_BY_LEAD,
    TASK_SECTION_CARD,
    TASK_STEP_DONE,
    TASK_STEP_GO,
)
from ..task.model import Task, new_task, now_stamp, parse_task, render_task
from ..task.store import TaskStore
from ..taskrun.constants import FIELD_PREPARED_BY, FIELD_RUN, PREPARED_BY_RUNNER, RUN_BACKGROUND
from .manifest import Manifest, ManifestError, ManifestTask, read_manifest
from .plan_file import (
    FRONT_MATTER_FENCE,
    _read_in,
    _replace_in,
    front_matter,
    plan_lock,
    plan_path,
    plans_dir,
)


class HandOutError(ValueError):
    """The plan cannot be approved or handed out, and why."""


@dataclass(slots=True)
class HandOut:
    """What one hand-out pass did for one plan."""

    created: list[str] = field(default_factory=list)
    waiting: list[str] = field(default_factory=list)
    is_complete: bool = False


def split_front_matter(*, text: str) -> tuple[list[str], str]:
    """The front matter's lines and the body after its closing fence."""
    lines = text.split("\n")
    end = next(
        (index for index in range(1, len(lines)) if lines[index].strip() == FRONT_MATTER_FENCE),
        None,
    )
    if not lines or lines[0].strip() != FRONT_MATTER_FENCE or end is None:
        raise HandOutError("the plan's front matter cannot be read")
    return lines[1:end], "\n".join(lines[end + 1 :])


def body_digest(*, text: str) -> str:
    """The digest of everything below the front matter: the plan as the owner reads it."""
    _, body = split_front_matter(text=text)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:LEAD_BODY_DIGEST_HEX]


def with_front_matter(*, text: str, updates: dict[str, str]) -> str:
    """The plan text with these front matter keys set, the rest kept in order."""
    lines, body = split_front_matter(text=text)
    kept: list[str] = []
    for line in lines:
        key = line.split(":", 1)[0]
        kept.append(f"{key}: {updates.pop(key)}" if key in updates else line)
    kept += [f"{key}: {value}" for key, value in updates.items()]
    return "\n".join([FRONT_MATTER_FENCE, *kept, FRONT_MATTER_FENCE, body])


def _checked(*, text: str, project: str, milestone: str) -> tuple[dict[str, str], Manifest]:
    """The front matter and manifest, refused unless both name this project and milestone and
    every task has a card."""
    fields = front_matter(text=text)
    if fields is None:
        raise HandOutError("the plan's front matter cannot be read")
    try:
        manifest = read_manifest(text=text)
    except ManifestError as problem:
        raise HandOutError(f"the plan's manifest cannot be read: {problem}") from problem
    names = {fields.get("project"), manifest.project}, {fields.get("milestone"), manifest.milestone}
    if names != ({project}, {milestone}):
        raise HandOutError("the plan names another project or milestone than its file")
    if any(not _card_survives(card=item.card) for item in manifest.tasks):
        raise HandOutError("a task in the plan has no card, or one a task file cannot hold")
    return fields, manifest


def _card_survives(*, card: str) -> bool:
    """Whether the card reads back whole from a task file, as the runner will read it."""
    if not card.strip():
        return False
    task = new_task(task_id="T1", title="check", request="", source=LEAD_TASK_SOURCE)
    written = task.with_section(name=TASK_SECTION_CARD, text=card.strip())
    return parse_task(text=render_task(task=written)).card == written.card


def approve_plan(*, project: str, milestone: str, seen: str, by: str) -> None:
    """Approve the draft plan whose text has the digest `seen`, the one the owner was shown."""
    path = plan_path(project=project, milestone=milestone)
    with plan_lock(path=path) as folder:
        text = _read_in(folder=folder, name=path.name)
        if text is None:
            raise HandOutError(f"no plan at {path}")
        fields, _ = _checked(text=text, project=project, milestone=milestone)
        if fields.get("status") != LEAD_PLAN_STATUS_DRAFT:
            raise HandOutError(f"the plan is {fields.get('status') or 'unreadable'}, not a draft")
        digest = body_digest(text=text)
        if digest != seen:
            raise HandOutError("the plan changed since it was shown; read it again")
        approved = with_front_matter(
            text=text,
            updates={
                "status": LEAD_PLAN_STATUS_APPROVED,
                LEAD_FIELD_APPROVED_BY: f"{by} {now_stamp()}",
                LEAD_FIELD_APPROVED_BODY: digest,
            },
        )
        _replace_in(folder=folder, name=path.name, text=approved)


def _handed(*, fields: dict[str, str]) -> dict[str, str]:
    pairs = fields.get(LEAD_FIELD_HANDED_OUT, "").split(LEAD_HANDED_OUT_JOINER)
    found = (pair.partition(LEAD_HANDED_OUT_PAIR) for pair in pairs if pair)
    return {key: task_id for key, _, task_id in found if key and task_id}


def _handed_text(*, handed: dict[str, str]) -> str:
    return LEAD_HANDED_OUT_JOINER.join(f"{k}{LEAD_HANDED_OUT_PAIR}{v}" for k, v in handed.items())


class NotHandedOut(Exception):
    """Found under the task-store lock: the task exists already, or is not ready after all."""


def ready_task(
    *, item: ManifestTask, ident: str, milestone: str, recheck: Callable[[], None]
) -> Callable[[Task], Task]:
    """The rest of a handed-out task, written with it: its card, its plan item and a go.
    `recheck` runs first, under the task-store lock, and raises NotHandedOut to write nothing."""

    def finish(task: Task) -> Task:
        recheck()
        task = task.with_section(name=TASK_SECTION_CARD, text=item.card.strip())
        fields = {
            FIELD_RUN: RUN_BACKGROUND,
            FIELD_PREPARED_BY: PREPARED_BY_RUNNER,
            TASK_FIELD_LEAD_ITEM: ident,
            TASK_FIELD_MILESTONE: milestone,
        }
        if item.ticket:
            fields["ticket"] = item.ticket
        task = task.with_fields(fields=fields)
        go = {"go_by": f"{TASK_GO_BY_LEAD} {now_stamp()}", "go_card": task.card_mark}
        return task.with_fields(fields={**go, "step": TASK_STEP_GO}).with_log_entry(
            event="go from the approved lead plan"
        )

    return finish


def _is_ready(*, item: ManifestTask, handed: dict[str, str], store: TaskStore) -> bool:
    """Whether every task this one depends on was handed out and is done now."""
    for key in item.depends_on:
        task = store.get(task_id=handed[key]) if key in handed else None
        if task is None or task.step != TASK_STEP_DONE:
            return False
    return True


def _hand_out_items(
    *, manifest: Manifest, handed: dict[str, str], body: str, store: TaskStore, result: HandOut
) -> None:
    existing = {
        task.field(key=TASK_FIELD_LEAD_ITEM): task.task_id
        for task in store.all()
        if task.field(key=TASK_FIELD_LEAD_ITEM)
    }
    for item in sorted(manifest.tasks, key=lambda task: task.order):
        ident = LEAD_ITEM_TEMPLATE.format(
            project=manifest.project, milestone=manifest.milestone, key=item.key, body=body
        )
        if item.key in handed or ident in existing:
            handed.setdefault(item.key, existing.get(ident, ""))
            continue
        if not _is_ready(item=item, handed=handed, store=store):
            result.waiting.append(item.key)
            continue
        _create(
            item=item, ident=ident, manifest=manifest, handed=handed, store=store, result=result
        )


def _create(
    *,
    item: ManifestTask,
    ident: str,
    manifest: Manifest,
    handed: dict[str, str],
    store: TaskStore,
    result: HandOut,
) -> None:
    """Write the item's task, checking again under the task-store lock that it is ready and
    not there yet: a reopened prerequisite or a sync that brought the task in writes nothing."""

    def recheck() -> None:
        if any(task.field(key=TASK_FIELD_LEAD_ITEM) == ident for task in store.all()):
            raise NotHandedOut(f"{item.key} is on file already")
        if not _is_ready(item=item, handed=handed, store=store):
            raise NotHandedOut(f"{item.key} is not ready")

    try:
        task = store.add(
            title=item.title,
            request=item.card,
            source=LEAD_TASK_SOURCE,
            kind=item.kind,
            size=item.size,
            goal=manifest.project,
            finish=ready_task(
                item=item, ident=ident, milestone=manifest.milestone, recheck=recheck
            ),
        )
    except NotHandedOut:
        result.waiting.append(item.key)
        return
    handed[item.key] = task.task_id
    result.created.append(task.task_id)


def advance_plan(*, path: Path, store: TaskStore) -> HandOut:
    """Hand out every task of an approved plan that is ready; record what was handed out."""
    result = HandOut()
    with plan_lock(path=path) as folder:
        text = _read_in(folder=folder, name=path.name)
        fields = front_matter(text=text or "")
        if text is None or fields is None:
            return result
        if fields.get("status") not in (LEAD_PLAN_STATUS_APPROVED, LEAD_PLAN_STATUS_HANDED_OUT):
            return result
        _, manifest = _checked(
            text=text, project=fields.get("project", ""), milestone=fields.get("milestone", "")
        )
        body = fields.get(LEAD_FIELD_APPROVED_BODY, "")
        if not body or body_digest(text=text) != body:
            raise HandOutError("the plan changed after it was approved; nothing handed out")
        if store.problems():
            raise HandOutError("some task files cannot be read; nothing handed out")
        handed = _handed(fields=fields)
        try:
            _hand_out_items(manifest=manifest, handed=handed, body=body, store=store, result=result)
        finally:
            result.is_complete = len(handed) == len(manifest.tasks)
            status = LEAD_PLAN_STATUS_HANDED_OUT if result.is_complete else fields["status"]
            updated = with_front_matter(
                text=text,
                updates={"status": status, LEAD_FIELD_HANDED_OUT: _handed_text(handed=handed)},
            )
            _replace_in(folder=folder, name=path.name, text=updated)
    return result


def approved_plans() -> tuple[Path, ...]:
    """Plan files that may have tasks left to hand out."""
    try:
        paths = sorted(plans_dir().iterdir())
    except FileNotFoundError:
        return ()
    return tuple(
        path
        for path in paths
        if path.suffix == LEAD_PLAN_FILE_SUFFIX and not path.name.startswith(".")
    )
