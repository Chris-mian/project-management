"""Task priority, due date and area; the one waiting-on-you count; the rail-and-panel page."""

from __future__ import annotations

import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from spine.cli import main
from spine.model import Project
from spine.registry import TomlProjectRegistry
from spine.serve import page_parts
from spine.serve.api import todos_payload
from spine.serve.page import _SCRIPT, page_script, render_page
from spine.serve.page_part import PagePart
from spine.task.messages import add_message
from spine.task.model import InvalidTaskValueError, new_task, render_task
from spine.task.store import TaskStore
from spine.taskboard import build_board
from spine.taskboard.board import waits_on_you

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone(timedelta(hours=-5)))
EXIT_BAD_VALUE = 5
NODE_CHECK_TIMEOUT_SECONDS = 30


@pytest.fixture(autouse=True)
def isolated_task_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    tasks_dir = tmp_path / "tasks"
    monkeypatch.setenv("SPINE_HOME", str(tmp_path / "spine-home"))
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tasks_dir))
    monkeypatch.setenv("SPINE_CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    monkeypatch.delenv("SPINE_TASK_PREFIX", raising=False)
    return tasks_dir


def _task(*, step: str = "saved", goal: str = "", **fields: str):
    return new_task(
        task_id="T1", title="Widgets", request="Widgets", source="t", step=step, goal=goal
    ).with_fields(fields=fields)


# ---- task fields ----------------------------------------------------------------------------


def test_imported_p_levels_read_as_priority_words() -> None:
    assert _task(priority="P0").priority == "urgent"
    assert _task(priority="P3").priority == "low"
    assert _task(priority="high").priority == "high"
    assert _task().priority == ""


def test_an_unknown_priority_or_area_is_refused() -> None:
    with pytest.raises(InvalidTaskValueError):
        _task(priority="soonish")
    with pytest.raises(InvalidTaskValueError):
        _task(area="hobbies")


def test_due_must_be_an_iso_date_in_the_file() -> None:
    assert _task(due="2026-12-20").due == "2026-12-20"
    with pytest.raises(InvalidTaskValueError):
        _task(due="fri")


def test_a_task_without_the_new_fields_still_writes_none_of_them() -> None:
    text = render_task(task=TaskStore().add(title="Plain", request="Plain", source="t"))
    assert "priority:" not in text and "due:" not in text and "area:" not in text


def test_start_sets_priority_due_and_area(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(
        [
            "task",
            "start",
            "--session",
            "s1",
            "Widgets",
            "--priority",
            "high",
            "--due",
            "2026-12-20",
            "--area",
            "platform",
        ]
    )
    assert code == 0
    task = TaskStore().get(task_id=capsys.readouterr().out.strip())
    assert (task.priority, task.due, task.area) == ("high", "2026-12-20", "platform")


def test_a_due_date_typed_as_a_word_is_stored_as_a_date(capsys: pytest.CaptureFixture[str]) -> None:
    TaskStore().add(title="Widgets", request="Widgets", source="t")
    assert main(["task", "step", "--id", "T1", "--due", "tomorrow"]) == 0
    stored = TaskStore().get(task_id="T1").due
    assert len(stored) == len("2026-12-20") and stored.count("-") == 2


def test_an_unreadable_due_date_is_a_bad_value(capsys: pytest.CaptureFixture[str]) -> None:
    TaskStore().add(title="Widgets", request="Widgets", source="t")
    assert main(["task", "step", "--id", "T1", "--due", "whenever-ish"]) == EXIT_BAD_VALUE


# ---- projects -------------------------------------------------------------------------------


def test_project_area_priority_and_target_round_trip(tmp_path: Path) -> None:
    registry = TomlProjectRegistry(path=tmp_path / "registry.toml")
    registry.add_project(
        project=Project(
            slug="relay",
            name="Relay",
            docs_dir=tmp_path,
            area="platform",
            priority="high",
            target="2027-01-15",
        )
    )
    project = registry.get("relay")
    assert (project.area, project.priority, project.target) == ("platform", "high", "2027-01-15")


def test_a_task_takes_its_projects_area_unless_it_names_its_own(tmp_path: Path) -> None:
    project = Project(slug="relay", name="Relay", docs_dir=tmp_path, area="platform")
    plain = _task(goal="relay")
    own = new_task(
        task_id="T2", title="Own", request="Own", source="t", step="saved", goal="relay"
    ).with_fields(fields={"area": "personal"})
    board = build_board(tasks=[plain, own], now=NOW, projects=[project]).as_dict()
    areas = {row["id"]: row["area"] for group in board["groups"] for row in group["tasks"]}
    assert areas == {"T1": "platform", "T2": "personal"}


def test_a_project_summary_counts_its_tasks(tmp_path: Path) -> None:
    project = Project(slug="relay", name="Relay", docs_dir=tmp_path, linear_project="Relay Ops")
    tasks = [
        _task(step="in_review", goal="relay"),
        new_task(task_id="T2", title="b", request="b", source="t", step="done", goal="relay"),
        new_task(task_id="T3", title="c", request="c", source="t", step="dropped", goal="relay"),
    ]
    summary = build_board(tasks=tasks, now=NOW, projects=[project]).as_dict()["projects"][0]
    assert (summary["open"], summary["done"], summary["waiting_on_you"]) == (1, 1, 1)
    assert summary["linear_project"] == "Relay Ops"


def test_a_goal_that_names_a_project_by_its_name_is_filed_under_its_slug(tmp_path: Path) -> None:
    project = Project(slug="project-relay", name="Relay", docs_dir=tmp_path, area="platform")
    by_name = _task(goal="relay")
    unknown = new_task(task_id="T2", title="b", request="b", source="t", step="saved", goal="other")
    board = build_board(tasks=[by_name, unknown], now=NOW, projects=[project]).as_dict()
    rows = {row["id"]: row for group in board["groups"] for row in group["tasks"]}
    assert (rows["T1"]["goal"], rows["T1"]["area"]) == ("project-relay", "platform")
    assert rows["T2"]["goal"] == "other"
    assert board["projects"][0]["open"] == 1


# ---- one waiting-on-you rule ----------------------------------------------------------------


def test_a_ready_result_waits_on_you_until_you_reply() -> None:
    ready = _task(step="in_review")
    assert waits_on_you(task=ready, now=NOW)
    replied = add_message(task=ready, author="you", text="also add stakeholders")
    assert not waits_on_you(task=replied, now=NOW)


def test_working_and_not_started_tasks_do_not_wait_on_you() -> None:
    assert not waits_on_you(task=_task(step="working"), now=NOW)
    assert not waits_on_you(task=_task(step="saved"), now=NOW)
    assert waits_on_you(task=_task(step="card_ready"), now=NOW)


def test_the_badge_count_adds_tasks_waiting_on_you_to_todos_due() -> None:
    store = TaskStore()
    store.add(title="Ready", request="Ready", source="t")
    store.update(task_id="T1", step="in_review")
    store.add(title="Running", request="Running", source="t")
    store.update(task_id="T2", step="working")
    payload = todos_payload()
    assert payload["task_waiting_on_you_count"] == 1
    assert payload["attention_count"] == payload["todo_attention_count"] + 1


# ---- the page -------------------------------------------------------------------------------


def test_the_page_has_a_rail_and_one_view_at_a_time() -> None:
    page = render_page()
    assert 'id="rail"' in page
    for view in ("tasks", "todos", "projects", "review", "sessions", "preview"):
        assert f'id="view-{view}"' in page
    for task_filter in ("all", "you", "week", "platform", "workflow", "personal", "done"):
        assert f'data-filter="{task_filter}"' in page


def test_a_task_opens_in_a_side_panel_and_rows_show_the_new_fields() -> None:
    page = render_page()
    assert 'id="detail"' in page and "function renderTaskPanel(" in page
    for cell in ("priorityCell(t.priority)", "areaChip(t.area)", "dueCell(t.due)", "linkChips(t)"):
        assert cell in page


def test_the_page_title_shows_the_badge_number() -> None:
    assert "attentionCount=j.attention_count||0" in render_page()


def test_the_page_has_a_dark_theme_and_a_switch() -> None:
    page = render_page()
    assert ':root[data-theme="dark"]' in page and 'id="theme"' in page


def test_a_proposed_change_starts_folded() -> None:
    assert "'Show change ('" in render_page()


def _node_check(*, script_text: str, folder: Path) -> subprocess.CompletedProcess[str]:
    script = folder / "page.js"
    script.write_text(script_text, encoding="utf-8")
    return subprocess.run(
        ["node", "--check", str(script)],
        capture_output=True,
        text=True,
        timeout=NODE_CHECK_TIMEOUT_SECONDS,
        check=False,
    )


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_page_script_parses(tmp_path: Path) -> None:
    result = _node_check(script_text=_SCRIPT, folder=tmp_path)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_every_page_part_script_parses(tmp_path: Path) -> None:
    for part in page_parts.PARTS:
        result = _node_check(script_text=part.script, folder=tmp_path)
        assert result.returncode == 0, part.name + ": " + result.stderr
    result = _node_check(script_text=page_script(), folder=tmp_path)
    assert result.returncode == 0, result.stderr


def test_a_page_part_lands_in_the_style_the_views_the_script_and_the_rail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(page_parts, "PARTS", ())
    bare = render_page()
    last = PagePart(
        name="sample",
        style=".sample{color:red}",
        script="function sampleBoot(){}",
        view='<section class="view" id="view-sample"></section>',
        nav='<button class="nav" data-show="sample">Sample</button>',
    )
    first = PagePart(
        name="top", nav='<button class="nav" data-show="top">Top</button>', nav_first=True
    )
    monkeypatch.setattr(page_parts, "PARTS", (last, first))
    page = render_page()
    assert ".sample{color:red}</style>" in page
    assert 'id="view-sample"></section>\n</main>' in page
    assert "function sampleBoot(){}</script>" in page
    rail = page[page.index('<nav class="rail"') : page.index("</nav>")]
    assert rail.index(first.nav) < rail.index("All open") < rail.index("Selection preview")
    assert rail.index("Selection preview") < rail.index(last.nav)
    assert len(page) > len(bare)


def test_a_part_names_are_unique() -> None:
    names = [part.name for part in page_parts.PARTS]
    assert len(names) == len(set(names))
