"""Lead plans on Home: the list the page reads, and the part that shows plans to approve."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from spine.lead.plan_file import plan_path, write_plan_file
from spine.lead.plans import all_plans
from spine.serve.api import lead_plans_payload
from spine.serve.page import render_page
from spine.serve.page_parts import PARTS
from spine.serve.server import LEAD_PLANS_PATH, MUTATING_PATHS
from tests.test_lead_plan import _plan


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


def test_the_route_is_read_only_and_answers_json(tasks_dir: Path) -> None:
    assert LEAD_PLANS_PATH == "/api/lead/plans"
    assert LEAD_PLANS_PATH not in MUTATING_PATHS
    json.dumps(lead_plans_payload())


def test_the_part_comes_after_home_and_joins_its_top_hook() -> None:
    names = [part.name for part in PARTS]
    assert names.index("lead-plans") > names.index("home")
    page = render_page()
    assert "fetch('/api/lead/plans')" in page
    assert "if(typeof homeTop!=='undefined')homeTop.push(homeLeadPlans);" in page
    assert "pageHooks.reload.push(loadLeadPlans);" in page
    assert "if(load!==leadPlansLoad)return;" in page
    assert "textContent=''" not in page
