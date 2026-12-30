"""Milestones as a project's plan names them, and a project's tasks filed under them."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from spine.cli import main
from spine.model import Doc, DocKind, Project, ReadWhen
from spine.plan import plan_in, primary_plan
from spine.plan.dates import target_date
from spine.plan.tickets import tickets_in
from spine.registry import TomlProjectRegistry
from spine.serve.api import (
    project_page_payload,
    project_plan_doc_payload,
    task_milestone_payload,
)
from spine.serve.page import render_page
from spine.serve.server import MUTATING_PATHS, PROJECT_PLAN_DOC_PATH, TASK_MILESTONE_PATH
from spine.task.model import InvalidTaskValueError, Task, new_task, render_task
from spine.task.store import TaskStore
from spine.taskboard.actions import UnknownMilestoneError, file_under
from spine.taskboard.board import finished_at, group_key, logged_done_at
from spine.taskboard.project import (
    KEPT_OUT,
    PLACED_BY_TICKET,
    PLACED_EXPLICITLY,
    PlanCandidate,
    open_task_milestones,
    pin_plan_doc,
    place,
    project_view,
    ticket_owners,
)

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone(timedelta(hours=-5)))
LONG_AGO = "2026-10-01T09:00:00-05:00"
SLUG = "relay"
PLAN_LINES = (
    "# Relay",
    "## Open work",
    "### Fix now",
    "- [ ] Tidy the readme (REL-1)",
    "### Milestone 1 — One switch (target Jan 15, 2027)",
    "- [ ] Build the switch (REL-10)",
    "- [x] Decide the name (REL-11)",
    "#### Notes",
    "- [ ] Write the note (REL-12)",
    "### Milestone 2 — Every route (target Feb 3)",
    "- [ ] Move route A (REL-20)",
    "- [ ] Move route B (REL-10)",
    "### Appendix",
    "- [ ] Not milestone work (REL-30)",
)
PLAN_BODY = "\n".join(PLAN_LINES)


@pytest.fixture(autouse=True)
def isolated_task_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SPINE_HOME", str(tmp_path / "spine-home"))
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tmp_path / "tasks"))
    monkeypatch.setenv("SPINE_CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    monkeypatch.delenv("SPINE_TASK_PREFIX", raising=False)
    return tmp_path


def _doc(*, body: str = PLAN_BODY, path: str = "README.md") -> Doc:
    return Doc(
        doc_id=f"{SLUG}:{Path(path).stem}",
        path=Path(path),
        kind=DocKind.ROLLOUT,
        read_when=ReadWhen.IN_AREA,
        title=path,
        body=body,
        project_slug=SLUG,
    )


def _task(*, task_id: str, step: str = "saved", goal: str = SLUG, **fields: str) -> Task:
    return new_task(
        task_id=task_id, title=task_id, request=task_id, source="t", step=step, goal=goal
    ).with_fields(fields=fields)


def _project(*, docs_dir: Path = Path("."), plan_doc: str | None = None) -> Project:
    return Project(slug=SLUG, name="Relay", docs_dir=docs_dir, plan_doc=plan_doc)


# ---- what the plan document states -----------------------------------------------------------


def test_each_milestone_gets_a_short_key_from_its_heading() -> None:
    assert [milestone.key for milestone in plan_in(doc=_doc()).milestones] == [
        "milestone-1",
        "milestone-2",
    ]
    body = "## M2 — Rollout\n## Phase 3: cleanup\n## OPS-M4 last"
    assert [milestone.key for milestone in plan_in(doc=_doc(body=body)).milestones] == [
        "m2",
        "phase-3",
        "ops-m4",
    ]


def test_a_key_used_twice_in_one_document_is_numbered() -> None:
    body = "## M1 — first\n## M1 — again\n## M1 — third"
    assert [milestone.key for milestone in plan_in(doc=_doc(body=body)).milestones] == [
        "m1",
        "m1-2",
        "m1-3",
    ]


def test_a_numbered_key_never_lands_on_one_another_heading_has() -> None:
    body = "## Milestone 2 — Alpha\n## Milestone 2 — Beta\n## Milestone 2-2 — Gamma"
    keys = [milestone.key for milestone in plan_in(doc=_doc(body=body)).milestones]
    # The heading that states `2-2` keeps it, so a repeat added above it moves none of its tasks.
    assert keys == ["milestone-2", "milestone-2-3", "milestone-2-2"]


def test_a_heading_that_emits_no_milestone_reserves_no_key() -> None:
    body = (
        "## Milestone 2 — Alpha\n- [ ] One\n## Milestone 2-2 — Open questions\n"
        + "- Which way?\n## Milestone 2 — Beta\n- [ ] Two"
    )
    plan = plan_in(doc=_doc(body=body))
    assert [milestone.key for milestone in plan.milestones] == ["milestone-2", "milestone-2-2"]
    assert [(item.title, item.milestone_key) for item in plan.items] == [
        ("One", "milestone-2"),
        ("Two", "milestone-2-2"),
    ]


@pytest.mark.parametrize("indent", ["    ", "        ", "\t"])
def test_a_fence_inside_a_list_item_is_still_a_fence(indent: str) -> None:
    lines = (
        "## M1 — Build",
        "- An example:",
        f"{indent}```markdown",
        f"{indent}- [ ] Not work",
        f"{indent}```",
        "- [ ] Ship",
    )
    plan = plan_in(doc=_doc(body="\n".join(lines)))
    assert [(item.title, item.milestone_key) for item in plan.items] == [("Ship", "m1")]


def test_an_indented_fence_line_inside_a_top_level_example_does_not_close_it() -> None:
    lines = (
        "## M1 — Build",
        "```markdown",
        "    ```",
        "## M2 — Example",
        "- [ ] Fake",
        "```",
        "- [ ] Ship",
    )
    plan = plan_in(doc=_doc(body="\n".join(lines)))
    assert [milestone.key for milestone in plan.milestones] == ["m1"]
    assert [(item.title, item.milestone_key) for item in plan.items] == [("Ship", "m1")]


@pytest.mark.parametrize(
    "lines",
    [
        ("## M1 — Build", "  ```markdown", "## M2 — Example", "- [ ] Fake", "  ```", "- [ ] Ship"),
        ("## M1 — Build", "- Example:", "    ```", "  - [ ] Fake", "    ```", "- [ ] Ship"),
    ],
    ids=["indented-top-level-fence", "item-fence-with-less-indented-body"],
)
def test_a_less_indented_line_inside_a_fence_stays_in_the_example(lines: tuple[str, ...]) -> None:
    plan = plan_in(doc=_doc(body="\n".join(lines)))
    assert [milestone.key for milestone in plan.milestones] == ["m1"]
    assert [(item.title, item.milestone_key) for item in plan.items] == [("Ship", "m1")]


def test_an_unclosed_fence_after_a_nested_bullet_ends_with_its_own_item() -> None:
    lines = ("## M1 — Build", "- Example:", "  - Setup", "  ```", "  - [ ] Fake", "## M2 — Next",
             "- [ ] Ship")
    plan = plan_in(doc=_doc(body="\n".join(lines)))
    assert [milestone.key for milestone in plan.milestones] == ["m1", "m2"]
    assert [(item.title, item.milestone_key) for item in plan.items] == [("Ship", "m2")]


def test_a_fence_opener_closes_the_list_items_it_is_left_of() -> None:
    lines = ("## M1 — Build", "- Setup", "  - Install", "", "```sh", "echo ready", "```", "",
             "  ```markdown", "## M2 — Example only", "  ```", "", "## M3 — Ship", "- [ ] Ship")
    plan = plan_in(doc=_doc(body="\n".join(lines)))
    assert [milestone.key for milestone in plan.milestones] == ["m1", "m3"]
    assert [(item.title, item.milestone_key) for item in plan.items] == [("Ship", "m3")]


def test_a_fence_four_spaces_in_inside_a_list_item_closes_and_work_after_it_counts() -> None:
    lines = ("## M1 — Release", "- Release instructions:", "    ```sh", "    echo ready", "    ```",
             "  - [ ] Ship (REL-30)")
    plan = plan_in(doc=_doc(body="\n".join(lines)))
    assert [(item.title, item.milestone_key) for item in plan.items] == [("Ship (REL-30)", "m1")]


def test_a_deeper_fence_inside_a_top_level_example_does_not_close_it() -> None:
    lines = ("## M1 — Build", "  ```markdown", "    ```sh", "    echo ready", "    ```",
             "## M2 — Example", "- [x] Sample checkbox", "  ```", "## M3 — Release", "- [ ] Ship")
    plan = plan_in(doc=_doc(body="\n".join(lines)))
    assert [milestone.key for milestone in plan.milestones] == ["m1", "m3"]
    assert [(item.title, item.milestone_key) for item in plan.items] == [("Ship", "m3")]


def test_a_wrapped_list_item_keeps_its_fence_inside_it() -> None:
    lines = ("## M1 — Prepare", "- Copy the release command from this", "example in the runbook.",
             "", "  ```sh", "    echo ready", "    ```", "", "## M2 — Release", "- [ ] Ship (REL-30)")
    plan = plan_in(doc=_doc(body="\n".join(lines)))
    assert [milestone.key for milestone in plan.milestones] == ["m1", "m2"]
    assert [(item.title, item.milestone_key) for item in plan.items] == [("Ship (REL-30)", "m2")]


def test_four_spaces_in_outside_a_list_is_code_not_a_fence() -> None:
    lines = ("## M1 — Build", "", "- Setup", "", "```sh", "echo ready", "```", "",
             "    ```markdown", "", "## M2 — Ship", "- [ ] Ship")
    plan = plan_in(doc=_doc(body="\n".join(lines)))
    assert [milestone.key for milestone in plan.milestones] == ["m1", "m2"]
    assert [(item.title, item.milestone_key) for item in plan.items] == [("Ship", "m2")]


def test_an_unclosed_fence_in_a_list_item_ends_with_the_item() -> None:
    lines = ("## M1 — Build", "- Example:", "    ```", "    - [ ] Fake", "## M2 — Next", "- [ ] Ship")
    plan = plan_in(doc=_doc(body="\n".join(lines)))
    assert [milestone.key for milestone in plan.milestones] == ["m1", "m2"]
    assert [(item.title, item.milestone_key) for item in plan.items] == [("Ship", "m2")]


def test_backticks_with_a_backtick_after_them_are_inline_code_not_a_fence() -> None:
    lines = ("## M1 — Build", "```inline``` code", "- [ ] Ship")
    plan = plan_in(doc=_doc(body="\n".join(lines)))
    assert [(item.title, item.milestone_key) for item in plan.items] == [("Ship", "m1")]


def test_a_top_level_heading_indented_up_to_three_spaces_ends_the_milestone() -> None:
    lines = ("## M1 — Build", "- [ ] Ship", "   # Appendix", "- [ ] Elsewhere")
    plan = plan_in(doc=_doc(body="\n".join(lines)))
    assert [(item.title, item.milestone_key) for item in plan.items] == [
        ("Ship", "m1"),
        ("Elsewhere", ""),
    ]


def test_a_heading_inside_a_fenced_example_is_not_the_plan() -> None:
    lines = (
        "## M1 — Build",
        "```markdown",
        "## Example",
        "- [ ] Not work",
        "```",
        "- [ ] Ship (REL-30)",
    )
    plan = plan_in(doc=_doc(body="\n".join(lines)))
    assert [(item.title, item.milestone_key) for item in plan.items] == [("Ship (REL-30)", "m1")]


@pytest.mark.parametrize(
    ("opening", "inner", "closing"),
    [("~~~", "```", "~~~"), ("````markdown", "```", "````"), ("```", "~~~", "`````")],
)
def test_a_fence_ends_only_at_its_own_kind_of_line(opening: str, inner: str, closing: str) -> None:
    lines = (
        "## M1 — Build",
        opening,
        inner,
        "## M2 — Example",
        "- [ ] Not work",
        inner,
        closing,
        "- [ ] Ship",
    )
    plan = plan_in(doc=_doc(body="\n".join(lines)))
    assert [milestone.key for milestone in plan.milestones] == ["m1"]
    assert [(item.title, item.milestone_key) for item in plan.items] == [("Ship", "m1")]


def test_a_fence_between_two_tables_ends_the_first(tmp_path: Path) -> None:
    lines = (
        "## M1 — Build",
        "| Item | Status |",
        "|---|---|",
        "| First | done |",
        "```",
        "example",
        "```",
        "| Status | Item |",
        "|---|---|",
        "| open | Second |",
    )
    plan = plan_in(doc=_doc(body="\n".join(lines)))
    assert [item.title for item in plan.items] == ["First", "Second"]


def test_a_top_level_heading_ends_the_milestone_above_it() -> None:
    lines = ("## M1 — Build", "- [ ] Ship (REL-1)", "# Appendix", "- [ ] Elsewhere (REL-2)")
    plan = plan_in(doc=_doc(body="\n".join(lines)))
    assert [(item.title, item.milestone_key) for item in plan.items] == [
        ("Ship (REL-1)", "m1"),
        ("Elsewhere (REL-2)", ""),
    ]


def test_a_sibling_heading_that_is_not_a_milestone_ends_the_milestone() -> None:
    state = plan_in(doc=_doc())
    under = {item.title: item.milestone_key for item in state.items}
    assert under["Tidy the readme (REL-1)"] == ""
    assert under["Write the note (REL-12)"] == "milestone-1"
    assert under["Not milestone work (REL-30)"] == ""


def test_an_item_carries_the_tickets_on_its_line() -> None:
    state = plan_in(doc=_doc())
    assert {item.title: item.tickets for item in state.items}["Build the switch (REL-10)"] == (
        "REL-10",
    )
    table = "## M1 — Table\n| Item | Status | PR |\n|---|---|---|\n| Ship it | done | REL-7 |"
    assert plan_in(doc=_doc(body=table)).items[0].tickets == ("REL-7",)


def test_a_ticket_url_yields_its_id_and_a_lowercase_word_is_not_a_ticket() -> None:
    assert tickets_in(text="https://tracker.example/issue/REL-42/title") == ("REL-42",)
    assert tickets_in(text="see rel-42 and M8 and v2-3") == ()


def test_a_target_becomes_a_date_only_when_it_states_a_year() -> None:
    first, second = plan_in(doc=_doc()).milestones
    assert (first.target, first.target_date) == ("Jan 15, 2027", "2027-01-15")
    assert (second.target, second.target_date) == ("Feb 3", None)
    assert target_date(text="2027-03-09, stretch") == "2027-03-09"
    assert target_date(text="9 March 2027") == "2027-03-09"
    assert target_date(text=None) is None


def test_a_pinned_document_is_the_plan_even_when_another_records_more_done_work() -> None:
    richer = _doc(body="## M9 — Other\n- [x] a\n- [x] b\n- [x] c", path="other.md")
    docs = (richer, _doc())
    assert primary_plan(docs=docs, project_slug=SLUG).milestones[0].key == "m9"
    pinned = primary_plan(docs=docs, project_slug=SLUG, plan_path=Path("README.md"))
    assert pinned.milestones[0].key == "milestone-1"


def test_a_pinned_document_that_is_missing_yields_no_plan() -> None:
    assert not primary_plan(docs=(_doc(),), project_slug=SLUG, plan_path=Path("gone.md")).has_plan


def test_a_pin_names_one_path_and_not_any_path_that_ends_the_same(tmp_path: Path) -> None:
    docs_dir = tmp_path / "archive"
    project = _project(docs_dir=docs_dir, plan_doc="archive/plan.md")
    only = _doc(path=str(docs_dir / "plan.md"))
    assert not primary_plan(docs=(only,), project_slug=SLUG, plan_path=project.plan_path).has_plan
    there = _doc(path=str(docs_dir / "archive" / "plan.md"))
    assert primary_plan(docs=(there,), project_slug=SLUG, plan_path=project.plan_path).has_plan


def test_the_pinned_plan_document_round_trips_through_the_registry(tmp_path: Path) -> None:
    registry = TomlProjectRegistry(path=tmp_path / "registry.toml")
    registry.add_project(project=_project(docs_dir=tmp_path, plan_doc="README.md"))
    assert registry.get(SLUG).plan_doc == "README.md"
    registry.add_project(project=_project(docs_dir=tmp_path))
    assert registry.get(SLUG).plan_doc is None


# ---- the task's milestone field --------------------------------------------------------------


def test_a_milestone_must_be_a_key() -> None:
    assert _task(task_id="T1", milestone="milestone-2").milestone == "milestone-2"
    with pytest.raises(InvalidTaskValueError):
        _task(task_id="T1", milestone="Milestone 2")


def test_start_with_a_milestone_that_is_not_a_key_writes_no_task() -> None:
    assert main(["task", "start", "--session", "s1", "Widgets", "--milestone", "Milestone 2"]) != 0
    assert TaskStore().all() == ()


def test_start_files_a_task_under_a_milestone(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["task", "start", "--session", "s1", "Widgets", "--milestone", "m2"]) == 0
    assert TaskStore().get(task_id=capsys.readouterr().out.strip()).milestone == "m2"


def test_start_takes_a_milestone_with_spaces_around_it(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["task", "start", "--session", "s1", "Widgets", "--milestone", " m2 "]) == 0
    assert TaskStore().get(task_id=capsys.readouterr().out.strip()).milestone == "m2"


# ---- where a task goes -----------------------------------------------------------------------


def _placed(*, task: Task):
    plan = plan_in(doc=_doc())
    return place(task=task, plan=plan, owners=ticket_owners(plan=plan))


def test_the_tasks_own_milestone_wins_over_its_ticket() -> None:
    placed = _placed(task=_task(task_id="T1", milestone="milestone-2", ticket="REL-11"))
    assert (placed.key, placed.how) == ("milestone-2", PLACED_EXPLICITLY)


def test_a_milestone_the_plan_does_not_have_places_nothing_and_says_so() -> None:
    placed = _placed(task=_task(task_id="T1", milestone="milestone-9", ticket="REL-11"))
    assert placed.key == "" and "milestone-9" in placed.problem


def test_a_task_kept_out_by_hand_stays_out_whatever_its_ticket_says() -> None:
    plan = plan_in(doc=_doc())
    kept_out = _task(task_id="T1", ticket="REL-20", milestone="none")
    placement = place(task=kept_out, plan=plan, owners=ticket_owners(plan=plan))
    assert (placement.key, placement.how, placement.problem) == ("", KEPT_OUT, "")


def test_a_ticket_under_one_milestone_places_the_task() -> None:
    placed = _placed(task=_task(task_id="T1", ticket="REL-20"))
    assert (placed.key, placed.how) == ("milestone-2", PLACED_BY_TICKET)


def test_a_ticket_under_two_milestones_places_nothing_and_says_so() -> None:
    placed = _placed(task=_task(task_id="T1", ticket="REL-10"))
    assert placed.key == ""
    assert "milestone-1" in placed.problem and "milestone-2" in placed.problem


def test_a_ticket_outside_every_milestone_or_no_ticket_is_unplaced() -> None:
    for ticket in ("REL-1", "REL-30", "REL-999", ""):
        placed = _placed(task=_task(task_id="T1", ticket=ticket))
        assert (placed.key, placed.problem) == ("", "")


# ---- the project page ------------------------------------------------------------------------


def _view(*, tasks: list[Task], plan_doc: str | None = None, body: str = PLAN_BODY):
    return project_view(
        project=_project(plan_doc=plan_doc), tasks=tasks, plan=plan_in(doc=_doc(body=body)), now=NOW
    ).as_dict()


def test_the_page_counts_the_same_tasks_its_lists_show_including_old_done_ones() -> None:
    tasks = [
        _task(task_id="T1", ticket="REL-11", step="done").with_fields(
            fields={"updated_at": LONG_AGO}
        ),
        _task(task_id="T2", ticket="REL-12"),
        _task(task_id="T3"),
        _task(task_id="T4", step="dropped", ticket="REL-20"),
        _task(task_id="T5", goal="other", ticket="REL-20"),
    ]
    page = _view(tasks=tasks)
    first, second = page["milestones"]
    listed = [row["id"] for group in page["milestones"] for row in group["tasks"]]
    listed += [row["id"] for row in page["unplaced"]]
    assert sorted(listed) == ["T1", "T2", "T3"]
    assert (page["done"], page["open"]) == (1, 2)
    assert (first["done"], first["total"]) == (1, 2)
    assert (second["done"], second["total"]) == (0, 0)


def test_waiting_tasks_come_first_and_done_ones_last() -> None:
    tasks = [
        _task(task_id="T1", milestone="milestone-1", step="done"),
        _task(task_id="T2", milestone="milestone-1", step="working"),
        _task(task_id="T3", milestone="milestone-1", step="in_review"),
    ]
    rows = _view(tasks=tasks)["milestones"][0]["tasks"]
    assert [row["id"] for row in rows] == ["T3", "T2", "T1"]


def test_the_current_milestone_is_the_first_with_an_open_task() -> None:
    tasks = [
        _task(task_id="T1", milestone="milestone-1", step="done"),
        _task(task_id="T2", milestone="milestone-2"),
    ]
    assert [group["is_current"] for group in _view(tasks=tasks)["milestones"]] == [False, True]


def test_with_no_open_task_the_plans_own_current_milestone_is_used() -> None:
    assert [group["is_current"] for group in _view(tasks=[])["milestones"]] == [True, False]


def test_open_plan_items_leave_out_done_ones_and_ones_a_task_carries() -> None:
    first = _view(tasks=[_task(task_id="T1", ticket="REL-10")])["milestones"][0]
    assert [item["title"] for item in first["open_items"]] == ["Write the note (REL-12)"]
    assert (first["plan_done"], first["plan_total"]) == (1, 3)


def test_a_project_without_milestones_says_why() -> None:
    body = "## Notes\n- [ ] something"
    assert "no document states milestones" in _view(tasks=[], body=body)["problems"][0]
    pinned = _view(tasks=[], body=body, plan_doc="plan.md")
    assert "plan.md" in pinned["problems"][0]


def test_an_unpinned_project_whose_plan_names_no_milestone_points_at_the_ones_that_do() -> None:
    offered = (PlanCandidate(plan_doc="README.md", milestone_count=1, item_count=1),)
    view = project_view(
        project=_project(),
        tasks=[],
        plan=plan_in(doc=_doc(body="## Notes\n- [x] done already")),
        now=NOW,
        candidates=offered,
    ).as_dict()
    assert "pick one that does" in view["problems"][0]


def test_only_open_tasks_get_a_milestone_chip() -> None:
    tasks = [
        _task(task_id="T1", ticket="REL-20"),
        _task(task_id="T2", ticket="REL-20", step="done"),
        _task(task_id="T3"),
    ]
    found = open_task_milestones(
        projects=[_project()], tasks=tasks, plans={SLUG: plan_in(doc=_doc())}
    )
    assert found == {
        "T1": {"key": "milestone-2", "title": "Milestone 2 — Every route", "how": PLACED_BY_TICKET}
    }


# ---- filing a task from the page -------------------------------------------------------------


def _keys(slug: str) -> tuple[str, ...] | None:
    return ("milestone-1", "milestone-2") if slug == SLUG else None


def test_filing_a_task_writes_the_key_and_clearing_removes_it() -> None:
    store = TaskStore()
    task_id = store.add(title="Widgets", request="Widgets", source="t", goal=SLUG).task_id
    assert file_under(task_id=task_id, milestone="milestone-2", keys_of=_keys).milestone == (
        "milestone-2"
    )
    assert file_under(task_id=task_id, milestone="none", keys_of=_keys).milestone == "none"
    assert file_under(task_id=task_id, milestone="", keys_of=_keys).milestone == ""


def test_filing_a_finished_task_does_not_finish_it_again() -> None:
    store = TaskStore()
    task_id = store.add(title="Old", request="Old", source="t", goal=SLUG, step="done").task_id
    old = store.get(task_id=task_id).with_line_appended(name="Log", line=f"- {LONG_AGO} done")
    assert group_key(task=old, now=NOW) is None
    store.edit(task_id=task_id, message="log", change=lambda task: old)
    filed = file_under(task_id=task_id, milestone="milestone-1", keys_of=_keys)
    assert group_key(task=filed, now=datetime.now().astimezone()) is None


@pytest.mark.parametrize(
    "event", ["done", "done from dashboard", "step done", "pull request #30 merged; step done"]
)
def test_each_way_a_task_is_logged_done_gives_its_finish_time(event: str) -> None:
    task = _task(task_id="T1", step="done").with_line_appended(
        name="Log", line=f"- {LONG_AGO} {event}"
    )
    assert finished_at(task=task) == datetime.fromisoformat(LONG_AGO)


@pytest.mark.parametrize(
    "event", ["noted: next step done by QA", "done-ish was the plan", "steps done elsewhere"]
)
def test_prose_that_mentions_done_is_not_a_finish_time(event: str) -> None:
    task = _task(task_id="T1", step="done").with_line_appended(
        name="Log", line=f"- {LONG_AGO} {event}"
    )
    assert logged_done_at(task=task) is None


def test_a_sync_note_with_a_clause_after_step_done_still_gives_the_finish_time() -> None:
    event = "taskfresh: pull request #30 merged; step done; worktree removed"
    task = _task(task_id="T1", step="done").with_line_appended(
        name="Log", line=f"- {LONG_AGO} {event}"
    )
    assert logged_done_at(task=task) == datetime.fromisoformat(LONG_AGO)


@pytest.mark.parametrize("updated_at", [LONG_AGO, LONG_AGO.replace("T", " ")])
def test_filing_a_finished_task_whose_log_never_said_done_keeps_its_finish_time(
    updated_at: str,
) -> None:
    store = TaskStore()
    task_id = store.add(title="Old", request="Old", source="t", goal=SLUG, step="done").task_id
    # Written straight to the file: an edit through the store would stamp `updated_at` now.
    aged = store.get(task_id=task_id).with_fields(fields={"updated_at": updated_at})
    store.path_for(task_id=task_id).write_text(render_task(task=aged), encoding="utf-8")
    filed = file_under(task_id=task_id, milestone="milestone-1", keys_of=_keys)
    assert filed.milestone == "milestone-1"
    # Filed seconds after creation would hide a lost finish time; filed months later does not.
    assert logged_done_at(task=filed) == datetime.fromisoformat(LONG_AGO)
    assert f"- {LONG_AGO} done, time kept" in filed.section(name="Log")


def test_filing_keeps_a_finish_time_to_the_fraction_of_a_second() -> None:
    store = TaskStore()
    task_id = store.add(title="Old", request="Old", source="t", goal=SLUG, step="done").task_id
    precise = "2026-10-01T09:00:00.900000+00:00"
    aged = store.get(task_id=task_id).with_fields(fields={"updated_at": precise})
    store.path_for(task_id=task_id).write_text(render_task(task=aged), encoding="utf-8")
    filed = file_under(task_id=task_id, milestone="milestone-1", keys_of=_keys)
    assert logged_done_at(task=filed) == datetime.fromisoformat(precise)


def test_a_key_the_plan_does_not_have_is_refused() -> None:
    task_id = TaskStore().add(title="Widgets", request="Widgets", source="t", goal=SLUG).task_id
    with pytest.raises(UnknownMilestoneError, match="milestone-1, milestone-2"):
        file_under(task_id=task_id, milestone="milestone-7", keys_of=_keys)
    assert TaskStore().get(task_id=task_id).milestone == ""


def test_a_task_outside_a_registered_project_cannot_be_filed() -> None:
    store = TaskStore()
    loose = store.add(title="Loose", request="Loose", source="t").task_id
    elsewhere = store.add(title="Else", request="Else", source="t", goal="unknown").task_id
    for task_id in (loose, elsewhere):
        with pytest.raises(UnknownMilestoneError):
            file_under(task_id=task_id, milestone="milestone-1", keys_of=_keys)


# ---- over the registry and the docs dir ------------------------------------------------------


def _registered(*, tmp_path: Path) -> Path:
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    (docs_dir / "README.md").write_text(PLAN_BODY, encoding="utf-8")
    (docs_dir / "notes.md").write_text("# Notes\n\nNothing planned here.\n", encoding="utf-8")
    TomlProjectRegistry().add_project(project=_project(docs_dir=docs_dir))
    return docs_dir


def test_the_page_offers_the_documents_that_name_milestones(tmp_path: Path) -> None:
    _registered(tmp_path=tmp_path)
    page = project_page_payload(slug=SLUG)
    assert page["candidates"] == [{"plan_doc": "README.md", "milestones": 2, "items": 7}]
    assert page["plan_doc"] == ""


def test_pinning_a_document_is_kept_and_one_without_milestones_is_refused(tmp_path: Path) -> None:
    _registered(tmp_path=tmp_path)
    assert pin_plan_doc(slug=SLUG, plan_doc="README.md").plan_doc == "README.md"
    assert project_page_payload(slug=SLUG)["plan_doc"] == "README.md"
    with pytest.raises(ValueError, match="notes.md"):
        pin_plan_doc(slug=SLUG, plan_doc="notes.md")
    assert TomlProjectRegistry().get(SLUG).plan_doc == "README.md"
    assert pin_plan_doc(slug="nobody", plan_doc="README.md") is None


def test_the_page_payload_names_what_is_wrong_with_the_request(tmp_path: Path) -> None:
    assert "name a project" in project_page_payload(slug=" ")["error"]
    assert "nobody" in project_page_payload(slug="nobody")["error"]


def test_filing_from_the_page_checks_the_key_against_the_projects_plan(tmp_path: Path) -> None:
    _registered(tmp_path=tmp_path)
    task_id = TaskStore().add(title="Widgets", request="Widgets", source="t", goal=SLUG).task_id
    assert task_milestone_payload(task_id=task_id, milestone="milestone-2")["ok"] is True
    assert (
        "milestone-9" in task_milestone_payload(task_id=task_id, milestone="milestone-9")["error"]
    )
    assert TaskStore().get(task_id=task_id).milestone == "milestone-2"


def test_a_task_whose_goal_is_the_projects_name_can_be_filed_from_the_page(tmp_path: Path) -> None:
    _registered(tmp_path=tmp_path)
    task_id = TaskStore().add(title="Widgets", request="Widgets", source="t", goal="Relay").task_id
    assert task_id in {row["id"] for row in project_page_payload(slug=SLUG)["unplaced"]}
    assert task_milestone_payload(task_id=task_id, milestone="milestone-2")["ok"] is True
    second = project_page_payload(slug=SLUG)["milestones"][1]
    assert [row["id"] for row in second["tasks"]] == [task_id]


def test_a_request_that_names_no_value_changes_nothing(tmp_path: Path) -> None:
    _registered(tmp_path=tmp_path)
    task_id = TaskStore().add(title="Widgets", request="Widgets", source="t", goal=SLUG).task_id
    task_milestone_payload(task_id=task_id, milestone="milestone-2")
    assert "error" in task_milestone_payload(task_id=task_id, milestone=" ")
    assert TaskStore().get(task_id=task_id).milestone == "milestone-2"
    assert task_milestone_payload(task_id=task_id, milestone="auto")["ok"] is True
    assert TaskStore().get(task_id=task_id).milestone == ""
    pin_plan_doc(slug=SLUG, plan_doc="README.md")
    assert "error" in project_plan_doc_payload(slug=SLUG, plan_doc="")
    assert TomlProjectRegistry().get(SLUG).plan_doc == "README.md"


def test_the_dashboard_carries_the_project_page() -> None:
    page = render_page()
    assert 'id="view-project"' in page
    assert "function openProject(" in page
    # A pin goes to the project its button was drawn for, and one count describes a milestone.
    assert "pinPlanDoc(p.slug," in page
    assert "plan lists" not in page
    # The panel reads the row on screen, and an older list of projects never replaces a newer.
    assert "[...pageHooks.rows.flatMap(f=>f()),...openRows(),...doneRows()]" in page
    assert "shownView==='project'&&projectPage?" in page
    assert "if(load!==projectsLoad)return;" in page
    # A failed request is dropped when a newer one started, and a failed reload clears the rows.
    assert "if(load===projectsLoad)swapIn(host,el('p','err','Could not reach" in page
    assert "function projectFailed(host,message){\n  projectPage=null;" in page
    assert "if(selectedTask&&shownView==='project')renderTaskPanel();\n}" in page
    assert "if(load!==taskMilestonesLoad)return;" in page
    # Leaving the project page reads an open panel again from the board's own rows.
    assert "if(name==='tasks'){renderTasks();if(selectedTask)renderTaskPanel()}" in page
    assert "if(isCurrent())projectFailed(host," in page


def test_the_writes_are_post_only() -> None:
    assert {TASK_MILESTONE_PATH, PROJECT_PLAN_DOC_PATH} <= MUTATING_PATHS


def test_a_pin_never_brings_back_a_project_removed_meanwhile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import spine.taskboard.project as project_module

    _registered(tmp_path=tmp_path)
    offered = project_module.plan_candidates

    def remove_then_offer(**kwargs: object) -> object:
        TomlProjectRegistry().remove_project(slug=SLUG)
        return offered(**kwargs)

    monkeypatch.setattr(project_module, "plan_candidates", remove_then_offer)
    assert pin_plan_doc(slug=SLUG, plan_doc="README.md") is None
    assert TomlProjectRegistry().get(SLUG) is None


def test_a_pin_is_checked_again_against_the_docs_the_entry_has_when_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import spine.taskboard.project as project_module

    _registered(tmp_path=tmp_path)
    moved = tmp_path / "moved"
    moved.mkdir()
    (moved / "other.md").write_text(PLAN_BODY, encoding="utf-8")
    offered = project_module.plan_candidates
    calls = []

    def move_then_offer(**kwargs: object) -> object:
        if not calls:
            TomlProjectRegistry().add_project(project=_project(docs_dir=moved))
        calls.append(1)
        return offered(**kwargs)

    monkeypatch.setattr(project_module, "plan_candidates", move_then_offer)
    with pytest.raises(project_module.UnknownPlanDocError):
        pin_plan_doc(slug=SLUG, plan_doc="README.md")
    kept = TomlProjectRegistry().get(SLUG)
    assert kept is not None and kept.docs_dir == moved and kept.plan_doc is None


def test_filing_a_finished_task_from_the_command_line_keeps_its_finish_time() -> None:
    store = TaskStore()
    task_id = store.add(title="Old", request="Old", source="t", goal=SLUG, step="done").task_id
    aged = store.get(task_id=task_id).with_fields(fields={"updated_at": LONG_AGO})
    store.path_for(task_id=task_id).write_text(render_task(task=aged), encoding="utf-8")
    assert main(["task", "step", "--id", task_id, "--milestone", "milestone-1"]) == 0
    filed = store.get(task_id=task_id)
    assert filed.milestone == "milestone-1" and filed.step == "done"
    assert logged_done_at(task=filed) == datetime.fromisoformat(LONG_AGO)
