"""Approving a lead plan and handing out its tasks."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from spine.cli import main
from spine.lead.handout import HandOutError, _card_survives, advance_plan, approve_plan, body_digest
from spine.lead.plan_file import front_matter, plan_path
from spine.lead.plans import all_plans
from spine.serve.page_lead_plans import LEAD_PLANS
from spine.task.store import TaskStore, machine_name
from spine.taskrun.config import parse_config
from spine.taskrun.launch import LaunchError
from spine.taskrun.state import RunStore
from spine.taskrun.tick import Runner, plan_for

PROJECT = "relay"
MILESTONE = "m1"
NOW = datetime.fromisoformat("2026-12-10T12:00:00-08:00")


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SPINE_HOME", str(tmp_path / "spine-home"))
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tmp_path / "tasks"))
    monkeypatch.setenv("SPINE_CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    monkeypatch.delenv("SPINE_TASK_PREFIX", raising=False)
    return tmp_path


def _item(key: str, order: int, depends_on: list[str] | None = None, card: str = "") -> dict:
    return {
        "key": key,
        "title": f"Do {key}",
        "kind": "investigation",
        "size": "small",
        "order": order,
        "depends_on": depends_on or [],
        "card": card or f"Problem: {key}.\nGoal: finish {key}.",
        "ticket": "",
    }


def _write_plan(*, items: list[dict], status: str = "draft") -> Path:
    manifest = {"version": 1, "project": PROJECT, "milestone": MILESTONE, "tasks": items}
    text = "\n".join(
        [
            "---",
            f"project: {PROJECT}",
            f"milestone: {MILESTONE}",
            f"status: {status}",
            "made_at: 2026-12-10T12:00:00-08:00",
            "approved_by:",
            "manifest_digest: x",
            "---",
            "",
            f"# Plan — {PROJECT} · {MILESTONE}: First",
            "",
            "## Needs your decision",
            "",
            "- none",
            "",
            "## Manifest",
            "",
            "```spine-manifest",
            json.dumps(manifest, indent=2),
            "```",
            "",
        ]
    )
    path = plan_path(project=PROJECT, milestone=MILESTONE)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _approve(path: Path) -> None:
    approve_plan(
        project=PROJECT,
        milestone=MILESTONE,
        seen=body_digest(text=path.read_text(encoding="utf-8")),
        by="cli",
    )


def _fields(path: Path) -> dict[str, str]:
    fields = front_matter(text=path.read_text(encoding="utf-8"))
    assert fields is not None
    return fields


# --- approval ---------------------------------------------------------------------------


def test_approval_pins_the_plan_text_that_was_shown() -> None:
    path = _write_plan(items=[_item("a", 1)])
    _approve(path)
    fields = _fields(path)
    assert fields["status"] == "approved" and fields["approved_by"].startswith("cli ")
    assert fields["approved_body"] == body_digest(text=path.read_text(encoding="utf-8"))


def test_approval_of_a_plan_that_changed_since_it_was_shown_is_refused() -> None:
    path = _write_plan(items=[_item("a", 1)])
    seen = body_digest(text=path.read_text(encoding="utf-8"))
    _write_plan(items=[_item("a", 1, card="Problem: something else entirely.")])
    with pytest.raises(HandOutError, match="changed since it was shown"):
        approve_plan(project=PROJECT, milestone=MILESTONE, seen=seen, by="cli")
    assert _fields(path)["status"] == "draft"


def test_only_a_draft_with_cards_for_every_task_can_be_approved() -> None:
    path = _write_plan(items=[_item("a", 1)], status="approved")
    with pytest.raises(HandOutError, match="not a draft"):
        _approve(path)
    empty = _item("a", 1)
    empty["card"] = " "
    path = _write_plan(items=[empty])
    with pytest.raises(HandOutError):
        _approve(path)


# --- hand-out ---------------------------------------------------------------------------


def test_hand_out_writes_each_ready_task_whole_with_a_go() -> None:
    path = _write_plan(items=[_item("a", 1), _item("b", 2, depends_on=["a"])])
    _approve(path)
    result = advance_plan(path=path, store=TaskStore())
    assert len(result.created) == 1 and result.waiting == ["b"]
    task = TaskStore().get(task_id=result.created[0])
    assert task is not None
    assert task.step == "go" and task.go_by.startswith("lead ")
    assert task.field(key="go_card") == task.card_mark and task.has_card
    assert task.goal == PROJECT and task.field(key="milestone") == MILESTONE
    assert task.source == "lead" and task.field(key="run") == "background"
    plan = plan_for(task=task, config=parse_config(text="{}"), has_session=False, now=NOW)
    assert plan is not None and plan.phase == "work" and not plan.by_rule
    assert _fields(path)["status"] == "approved"


def test_a_dependent_task_is_handed_out_once_what_it_waits_for_is_done() -> None:
    path = _write_plan(items=[_item("a", 1), _item("b", 2, depends_on=["a"])])
    _approve(path)
    first = advance_plan(path=path, store=TaskStore()).created[0]
    assert advance_plan(path=path, store=TaskStore()).created == []
    assert main(["task", "done", "--id", first]) == 0
    second = advance_plan(path=path, store=TaskStore())
    assert len(second.created) == 1 and second.is_complete
    fields = _fields(path)
    assert fields["status"] == "handed_out"
    assert fields["handed_out"] == f"a={first},b={second.created[0]}"


def test_a_hand_out_run_again_never_makes_a_task_twice() -> None:
    path = _write_plan(items=[_item("a", 1)])
    _approve(path)
    created = advance_plan(path=path, store=TaskStore()).created
    # As after a crash between creating the task and recording it in the plan.
    text = path.read_text(encoding="utf-8").replace(f"handed_out: a={created[0]}", "handed_out:")
    path.write_text(text, encoding="utf-8")
    assert advance_plan(path=path, store=TaskStore()).created == []
    assert len(TaskStore().all()) == 1


def test_a_plan_changed_after_approval_hands_out_nothing() -> None:
    path = _write_plan(items=[_item("a", 1)])
    _approve(path)
    text = path.read_text(encoding="utf-8").replace("Problem: a.", "Problem: rm -rf.")
    path.write_text(text, encoding="utf-8")
    with pytest.raises(HandOutError, match="changed after it was approved"):
        advance_plan(path=path, store=TaskStore())
    assert TaskStore().all() == ()


def test_a_draft_is_never_handed_out() -> None:
    path = _write_plan(items=[_item("a", 1)])
    assert advance_plan(path=path, store=TaskStore()).created == []
    assert TaskStore().all() == ()


def test_the_runner_hands_out_approved_plans_on_its_pass(tmp_path: Path) -> None:
    class Idle:
        def start(self, **_: object):
            raise LaunchError("no launcher in this test")

        def is_alive(self, **_: object) -> bool:
            return False

    path = _write_plan(items=[_item("a", 1)])
    _approve(path)
    config = parse_config(text=json.dumps({"enabled_on": [machine_name()], "max_parallel": 0}))
    report = Runner(
        config=config,
        store=TaskStore(),
        runs=RunStore(),
        launcher=Idle(),
        now=NOW,
        projects_dir=tmp_path / "projects",
    ).tick()
    assert any("handed out" in line for line in report.lines)
    assert len(TaskStore().all()) == 1


# --- dashboard and CLI ------------------------------------------------------------------


def test_the_plan_list_carries_the_text_and_digest_to_approve() -> None:
    path = _write_plan(items=[_item("a", 1)])
    listing = all_plans()[0].as_dict()
    assert listing["digest"] == body_digest(text=path.read_text(encoding="utf-8"))
    assert "## Manifest" in str(listing["body"]) and listing["waits_for_approval"]


def test_home_offers_review_then_approve() -> None:
    script = LEAD_PLANS.script
    assert "Review" in script and "Approve and hand out" in script
    assert "/api/lead/approve" in script and "digest:p.digest" in script


def test_show_prints_the_digest_and_approve_uses_it(capsys: pytest.CaptureFixture[str]) -> None:
    path = _write_plan(items=[_item("a", 1)])
    assert main(["lead", "show", "--project", PROJECT, "--milestone", MILESTONE]) == 0
    digest = body_digest(text=path.read_text(encoding="utf-8"))
    assert f"--digest {digest}" in capsys.readouterr().out
    approve = ["lead", "approve", "--project", PROJECT, "--milestone", MILESTONE]
    assert main([*approve, "--digest", "wrong"]) != 0
    assert main([*approve, "--digest", digest]) == 0
    assert _fields(path)["status"] == "approved"


def test_lead_is_not_a_go_anyone_can_type() -> None:
    with pytest.raises(SystemExit):
        main(["task", "go", "--id", "T1", "--by", "lead"])


# --- review findings --------------------------------------------------------------------


def test_a_card_a_task_file_cannot_hold_is_refused_at_approval() -> None:
    card = "Example:\n```\n~~~\n```\nafter"
    assert not _card_survives(card=card)
    path = _write_plan(items=[_item("a", 1, card=card)])
    with pytest.raises(HandOutError):
        _approve(path)
    assert _fields(path)["status"] == "draft"


def test_a_prerequisite_reopened_while_the_task_is_written_writes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = _write_plan(items=[_item("a", 1), _item("b", 2, depends_on=["a"])])
    _approve(path)
    first = advance_plan(path=path, store=TaskStore()).created[0]
    assert main(["task", "done", "--id", first]) == 0
    real_add = TaskStore.add

    def add_after_reopen(self: TaskStore, **kwargs: object):
        assert main(["task", "reopen", "--id", first]) == 0
        return real_add(self, **kwargs)

    monkeypatch.setattr(TaskStore, "add", add_after_reopen)
    result = advance_plan(path=path, store=TaskStore())
    assert result.created == [] and result.waiting == ["b"]
    assert len(TaskStore().all()) == 1


def test_a_task_that_appears_while_it_is_written_is_not_made_twice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = _write_plan(items=[_item("a", 1)])
    _approve(path)
    real_add = TaskStore.add
    calls: list[int] = []

    def add_twice(self: TaskStore, **kwargs: object):
        if not calls:
            calls.append(1)
            # As if a sync brought in the same task from the other machine meanwhile.
            real_add(self, **kwargs)
        return real_add(self, **kwargs)

    monkeypatch.setattr(TaskStore, "add", add_twice)
    advance_plan(path=path, store=TaskStore())
    assert len(TaskStore().all()) == 1


def test_an_unreadable_plans_folder_does_not_stop_the_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> tuple[Path, ...]:
        raise PermissionError("lead-plans")

    monkeypatch.setattr("spine.lead.handout.approved_plans", broken)
    config = parse_config(text=json.dumps({"enabled_on": [machine_name()]}))

    class Idle:
        def is_alive(self, **_: object) -> bool:
            return False

    report = Runner(
        config=config,
        store=TaskStore(),
        runs=RunStore(),
        launcher=Idle(),
        now=NOW,
        projects_dir=tmp_path / "projects",
    ).tick()
    assert any("lead plans not read" in line for line in report.lines)


def test_review_keeps_the_text_it_opened_and_closes_on_a_change() -> None:
    script = LEAD_PLANS.script
    assert "leadPlanOpen.set(p.path,{body:p.body,digest:p.digest})" in script
    assert "digest:shown.digest" in script and "changed since you opened it" in script
