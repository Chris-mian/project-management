"""Lead plans on Home: the list the page reads, and the part that shows plans to approve."""

from __future__ import annotations

from pathlib import Path

import pytest

from spine.lead.plan_file import plan_path, write_plan_file
from spine.lead.plans import all_plans
from spine.serve.api import lead_plans_payload
from spine.serve.page import render_page
from spine.serve.page_parts import PARTS
from spine.serve.server import LEAD_PLANS_PATH, MUTATING_PATHS
from tests.test_lead_plan import _plan
from tests.test_serve import _get, running_server  # noqa: F401 - a fixture used by name


@pytest.fixture
def tasks_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tmp_path))
    return tmp_path


def test_no_plans_folder_is_an_empty_list(tasks_dir: Path) -> None:
    assert lead_plans_payload() == {"plans": []}


def test_a_draft_waits_for_approval_with_what_it_asks(tasks_dir: Path) -> None:
    write_plan_file(plan=_plan(), made_at="2026-12-15T12:00:00-05:00")
    (listed,) = lead_plans_payload()["plans"]
    assert listed["project"] == "relay" and listed["milestone"] == "milestone-1"
    assert listed["status"] == "draft" and listed["waits_for_approval"] is True
    assert listed["tasks"] == 2 and listed["decisions"] == 1
    assert listed["title"].startswith("Plan — relay · milestone-1")
    assert listed["problem"] == ""


def test_an_approved_plan_no_longer_waits(tasks_dir: Path) -> None:
    path = write_plan_file(plan=_plan(), made_at="x")
    path.write_text(path.read_text().replace("status: draft", "status: approved"))
    (listed,) = all_plans()
    assert listed.status == "approved" and not listed.waits_for_approval


def test_a_broken_plan_is_listed_with_its_problem(tasks_dir: Path) -> None:
    path = plan_path(project="relay", milestone="m9")
    path.parent.mkdir(parents=True)
    path.write_text("---\nproject: relay\nstatus: draft\n---\n# Plan — no manifest\n")
    (listed,) = all_plans()
    assert "found 0" in listed.problem and not listed.waits_for_approval


def test_the_route_answers_the_list_over_http(tasks_dir: Path, running_server) -> None:  # noqa: F811
    write_plan_file(plan=_plan(), made_at="x")
    status, payload = _get(server=running_server, path=LEAD_PLANS_PATH)
    assert status == 200
    assert [plan["milestone"] for plan in payload["plans"]] == ["milestone-1"]
    assert LEAD_PLANS_PATH not in MUTATING_PATHS


def test_a_folder_that_cannot_be_listed_is_an_error_not_an_empty_list(
    tasks_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_plan_file(plan=_plan(), made_at="x")

    def refuse(self):
        raise PermissionError("no entry")

    monkeypatch.setattr(Path, "iterdir", refuse)
    payload = lead_plans_payload()
    assert payload["plans"] == [] and "no entry" in payload["error"]


def test_one_broken_manifest_does_not_hide_the_other_plans(tasks_dir: Path) -> None:
    good = write_plan_file(plan=_plan(), made_at="x")
    broken = plan_path(project="relay", milestone="m9")
    broken.write_text(good.read_text().replace('"order": 1', '"order": ' + "9" * 5000, 1))
    listed = {Path(plan["path"]).name: plan for plan in lead_plans_payload()["plans"]}
    assert listed["relay--milestone-1.md"]["waits_for_approval"] is True
    assert "not JSON" in listed["relay--m9.md"]["problem"]


def test_the_part_comes_after_home_and_joins_its_top_hook() -> None:
    names = [part.name for part in PARTS]
    assert names.index("lead-plans") > names.index("home")
    assert names.index("lead-plans") > names.index("stalled")
    page = render_page()
    assert "await readJson('/api/lead/plans')" in page
    assert "pageHooks.reload.push(loadLeadPlans);" in page
    assert "pageHooks.reload.push(loadLeadPlans);\nloadLeadPlans();" in page
    assert "{leadPlans=[];leadPlansError='Could not read the plans: '+e}" in page
    assert "const ready=shown.filter(p=>p.waits_for_approval).length;" in page
    assert "if(typeof homeTop!=='undefined')homeTop.push(homeLeadPlans);" in page
    assert "pageHooks.reload.push(loadLeadPlans);" in page
    assert "if(load!==leadPlansLoad)return;" in page
    assert "textContent=''" not in page


def test_a_plan_with_no_status_is_listed_with_a_problem(tasks_dir: Path) -> None:
    path = write_plan_file(plan=_plan(), made_at="x")
    path.write_text(path.read_text().replace("status: draft\n", ""))
    (listed,) = all_plans()
    assert listed.problem.startswith("its status '' is not one of") and not listed.waits_for_approval


def test_a_misspelt_status_is_listed_with_a_problem(tasks_dir: Path) -> None:
    path = write_plan_file(plan=_plan(), made_at="x")
    path.write_text(path.read_text().replace("status: draft", "status: draf"))
    (listed,) = all_plans()
    assert "'draf' is not one of draft, approved, handed_out" in listed.problem
