"""The morning briefing: per project, what stalled, waits, moved and comes next, kept short."""

from __future__ import annotations

import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from spine.cli import main
from spine.lead.briefing import (
    BriefingLine,
    build_briefing,
    extra_lines,
    moved_line,
    render_briefing,
)
from spine.model import Doc, DocKind, Project, ReadWhen
from spine.plan import plan_in
from spine.task.model import new_task

NOW = datetime(2026, 12, 15, 9, 0, tzinfo=timezone(timedelta(hours=-5)))
RECENT = (NOW - timedelta(hours=3)).isoformat()
OLD = (NOW - timedelta(days=3)).isoformat()
SLUG = "relay"
PROJECT = Project(slug=SLUG, name="Relay", docs_dir=Path("."))
PLAN_LINES = (
    "# Relay",
    "## Milestone 1 — One switch",
    "- [ ] Build the switch",
    "## Milestone 2 — Routes",
    "- [ ] Move route A",
)
NO_SOURCES: tuple[str, ...] = ()


def _plan():
    doc = Doc(
        doc_id=f"{SLUG}:README",
        path=Path("README.md"),
        kind=DocKind.ROLLOUT,
        read_when=ReadWhen.IN_AREA,
        title="README.md",
        body="\n".join(PLAN_LINES),
        project_slug=SLUG,
    )
    return plan_in(doc=doc)


def _task(*, task_id: str, step: str, log: tuple[str, ...] = (), **fields: str):
    task = new_task(
        task_id=task_id, title=f"title {task_id}", request="x", source="t", step=step, goal=SLUG
    ).with_fields(fields={"updated_at": OLD, **fields})
    return task.with_section(name="Log", text="\n".join(log)) if log else task


def _briefing(*, tasks, sources=NO_SOURCES) -> str:
    return build_briefing(
        projects=(PROJECT,), tasks=tasks, plans={SLUG: _plan()}, now=NOW, sources=sources
    )


# ---- moved ----------------------------------------------------------------------------------


def test_a_task_finished_since_yesterday_moved_and_an_older_one_did_not() -> None:
    since = NOW - timedelta(hours=24)
    fresh = _task(task_id="T1", step="done", log=(f"- {RECENT} done",))
    stale = _task(task_id="T2", step="done", log=(f"- {OLD} done",))
    assert moved_line(task=fresh, since=since, now=NOW) == "T1 finished: title T1"
    assert moved_line(task=stale, since=since, now=NOW) == ""


def test_an_open_task_moved_when_its_last_step_is_recent() -> None:
    since = NOW - timedelta(hours=24)
    moved = _task(task_id="T3", step="in_review", log=(f"- {OLD} step working", f"- {RECENT} step in_review"))
    still = _task(task_id="T4", step="working", log=(f"- {OLD} step working", f"- {RECENT} noted"))
    assert moved_line(task=moved, since=since, now=NOW) == "T3 now in review: title T3"
    assert moved_line(task=still, since=since, now=NOW) == ""


# ---- the whole briefing ---------------------------------------------------------------------


def test_one_block_per_project_with_waits_moved_and_next() -> None:
    tasks = (
        _task(task_id="T1", step="done", log=(f"- {RECENT} done",)),
        _task(task_id="T5", step="needs_you").with_section(
            name="Needs you", text="- [ ] Ship it on Friday?"
        ),
        _task(task_id="T6", step="working", milestone="milestone-1"),
    )
    text = _briefing(tasks=tasks)
    assert text.splitlines() == [
        "Relay",
        "- Waits on you: T5: Ship it on Friday?",
        "- Moved: T1 finished: title T1",
        "- Next: milestone-1 · T6 title T6",
        "- Next: 1 more on the board",
    ]


def test_nothing_to_report_is_an_empty_briefing() -> None:
    project = Project(slug="quiet", name="Quiet", docs_dir=Path("."))
    assert build_briefing(projects=(project,), tasks=(), plans={}, now=NOW, sources=()) == ""


def test_each_section_is_capped_and_says_how_many_more() -> None:
    tasks = tuple(
        _task(task_id=f"T{number}", step="done", log=(f"- {RECENT} done",))
        for number in range(1, 6)
    )
    lines = _briefing(tasks=tasks).splitlines()
    assert lines.count("- Moved: 3 more on the board") == 1
    assert sum(line.startswith("- Moved: T") for line in lines) == 2
    assert len(lines) <= 8


def test_a_long_line_is_clipped() -> None:
    line = BriefingLine(project_slug=SLUG, section="moved", text="word " * 100)
    rendered = render_briefing(lines=(line,), projects=(PROJECT,)).splitlines()[1]
    assert rendered.endswith("…") and len(rendered) < 160


# ---- lines from other modules ------------------------------------------------------------------


@pytest.fixture
def stalled_module(monkeypatch: pytest.MonkeyPatch):
    module = types.ModuleType("fake_stalled")
    module.calls = []

    def briefing_lines(*, now):
        module.calls.append(now)
        return (
            SimpleNamespace(project_slug=SLUG, section="stalled", text="T7 quiet for 3 days"),
            SimpleNamespace(project_slug=SLUG, section="waits", text="T5: Ship it on Friday?"),
            SimpleNamespace(project_slug=SLUG, section="bogus", text="dropped"),
        )

    module.briefing_lines = briefing_lines
    monkeypatch.setitem(sys.modules, "fake_stalled", module)
    return module


def test_stalled_lines_come_first_and_replace_the_own_waits(stalled_module) -> None:
    tasks = (
        _task(task_id="T5", step="needs_you").with_section(
            name="Needs you", text="- [ ] Ship it on Friday?"
        ),
    )
    lines = _briefing(tasks=tasks, sources=("fake_stalled:briefing_lines",)).splitlines()
    assert lines[1] == "- Stalled: T7 quiet for 3 days"
    assert lines.count("- Waits on you: T5: Ship it on Friday?") == 1
    assert not any("dropped" in line for line in lines)
    assert stalled_module.calls == [NOW]


def test_a_missing_source_is_skipped_and_the_own_waits_stay() -> None:
    lines, has_run = extra_lines(now=NOW, sources=("spine.no_such_module:briefing_lines",))
    assert (lines, has_run) == ([], False)


def test_a_failing_source_is_named_and_the_own_waits_stay(monkeypatch) -> None:
    module = types.ModuleType("broken_stalled")

    def briefing_lines(*, now):
        raise RuntimeError("disk gone")

    module.briefing_lines = briefing_lines
    monkeypatch.setitem(sys.modules, "broken_stalled", module)
    tasks = (
        _task(task_id="T5", step="needs_you").with_section(name="Needs you", text="- [ ] Q?"),
    )
    text = _briefing(tasks=tasks, sources=("broken_stalled:briefing_lines",))
    assert "broken_stalled:briefing_lines could not be read: disk gone" in text
    assert "- Waits on you: T5: Q?" in text


def test_the_command_prints_the_briefing(monkeypatch, capsys) -> None:
    monkeypatch.setattr("spine.lead.briefing.morning_briefing", lambda *, now: "Relay\n- Next: x")
    assert main(["lead", "briefing"]) == 0
    assert capsys.readouterr().out == "Relay\n- Next: x\n"


# ---- review follow-ups ------------------------------------------------------------------------


def test_a_step_change_recorded_by_the_freshness_job_counts_as_moved() -> None:
    since = NOW - timedelta(hours=24)
    task = _task(
        task_id="T8",
        step="in_review",
        log=(f"- {OLD} step working", f"- {RECENT} taskfresh: pull request #4 opened; step in_review"),
    )
    assert moved_line(task=task, since=since, now=NOW) == "T8 now in review: title T8"


def test_a_stamp_after_now_or_before_the_window_is_not_moved() -> None:
    since = NOW - timedelta(hours=24)
    later = (NOW + timedelta(hours=1)).isoformat()
    assert moved_line(
        task=_task(task_id="T9", step="done", log=(f"- {later} done",)), since=since, now=NOW
    ) == ""


def test_waits_shows_the_question_without_the_brief_metadata() -> None:
    from spine.task.decision_briefs import BriefParts, brief_text, new_brief_id

    line = brief_text(
        question="Ship Friday?", parts=BriefParts(recommendation="yes", required=True),
        brief_id=new_brief_id(),
    )
    task = _task(task_id="T5", step="needs_you").with_section(name="Needs you", text=f"- [ ] {line}")
    assert "- Waits on you: T5: Ship Friday?" in _briefing(tasks=(task,)).splitlines()


def test_a_source_item_that_fails_to_read_is_named_and_the_own_waits_stay(monkeypatch) -> None:
    class Exploding:
        project_slug = SLUG
        section = "stalled"

        @property
        def text(self):
            raise OSError("gone")

    module = types.ModuleType("exploding_stalled")
    module.briefing_lines = lambda *, now: (Exploding(),)
    monkeypatch.setitem(sys.modules, "exploding_stalled", module)
    tasks = (_task(task_id="T5", step="needs_you").with_section(name="Needs you", text="- [ ] Q?"),)
    text = _briefing(tasks=tasks, sources=("exploding_stalled:briefing_lines",))
    assert "exploding_stalled:briefing_lines could not be read: gone" in text
    assert "- Waits on you: T5: Q?" in text


def test_a_source_whose_own_import_is_missing_is_named(monkeypatch) -> None:
    import importlib

    real = importlib.import_module

    def importing(name, *args, **kwargs):
        if name == "fake_nested":
            raise ModuleNotFoundError("No module named 'spine.taskboard.stall'", name="spine.taskboard.stall")
        return real(name, *args, **kwargs)

    monkeypatch.setattr("spine.lead.briefing.importlib.import_module", importing)
    lines, has_run = extra_lines(now=NOW, sources=("fake_nested:briefing_lines",))
    assert not has_run and "could not be read" in lines[0].text


def test_what_could_not_be_read_comes_first_and_is_never_empty() -> None:
    text = build_briefing(
        projects=(), tasks=(), plans={}, now=NOW, sources=(),
        problems=("the project registry: permission denied",),
    )
    assert text == "Could not read\n- the project registry: permission denied"


def test_one_projects_unreadable_plan_does_not_cost_the_others(monkeypatch) -> None:
    from spine.lead import briefing

    other = Project(slug="other", name="Other", docs_dir=Path("."))

    def plan_of(*, project):
        if project.slug == "other":
            raise UnicodeDecodeError("utf-8", b"x", 0, 1, "bad byte")
        return _plan()

    monkeypatch.setattr("spine.taskboard.project.plan_of", plan_of)
    plans, problems = briefing._plans_of(projects=(PROJECT, other))
    assert set(plans) == {SLUG}
    assert problems[0].startswith("Other: its plan could not be read")


# ---- review follow-ups, round 2 -------------------------------------------------------------


def test_a_recent_drop_is_moved_and_a_middle_step_clause_is_not() -> None:
    since = NOW - timedelta(hours=24)
    dropped = _task(task_id="T10", step="dropped", log=(f"- {RECENT} step dropped",))
    middle = _task(task_id="T11", step="working", log=(f"- {RECENT} note; step working; follow-up",))
    assert moved_line(task=dropped, since=since, now=NOW) == "T10 now dropped: title T10"
    assert moved_line(task=middle, since=since, now=NOW) == ""


def test_a_source_item_missing_an_attribute_is_named(monkeypatch) -> None:
    module = types.ModuleType("partial_stalled")
    module.briefing_lines = lambda *, now: (SimpleNamespace(project_slug=SLUG, section="stalled"),)
    monkeypatch.setitem(sys.modules, "partial_stalled", module)
    tasks = (_task(task_id="T5", step="needs_you").with_section(name="Needs you", text="- [ ] Q?"),)
    text = _briefing(tasks=tasks, sources=("partial_stalled:briefing_lines",))
    assert "partial_stalled:briefing_lines could not be read" in text
    assert "- Waits on you: T5: Q?" in text


def _isolate(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tmp_path / "tasks"))
    (tmp_path / "tasks").mkdir()
    monkeypatch.setattr("spine.lead.briefing.BRIEFING_EXTRA_SOURCES", ())


def test_a_registry_that_does_not_decode_is_reported(monkeypatch, tmp_path: Path) -> None:
    from spine.lead import briefing
    from spine.paths import registry_path

    _isolate(monkeypatch, tmp_path)
    registry_path().parent.mkdir(parents=True, exist_ok=True)
    registry_path().write_bytes(b"\xff\xfe not toml")
    monkeypatch.setattr(briefing, "extra_lines", lambda **_: ([], False))
    assert briefing.morning_briefing(now=NOW).startswith("Could not read\n- the project registry:")


def test_a_task_file_that_does_not_read_is_reported(monkeypatch, tmp_path: Path) -> None:
    from spine.lead import briefing

    _isolate(monkeypatch, tmp_path)
    (tmp_path / "tasks" / "T1.md").write_text("not a task file", encoding="utf-8")
    monkeypatch.setattr(briefing, "extra_lines", lambda **_: ([], False))
    assert "- task file:" in briefing.morning_briefing(now=NOW)


def test_a_pinned_plan_with_no_milestones_and_an_unreadable_folder_are_reported(tmp_path: Path) -> None:
    from spine.lead.briefing import _pin_problems
    from spine.plan.model import PlanState

    pinned = Project(slug="p", name="Pinned", docs_dir=tmp_path, plan_doc="README.md")
    absent = Project(slug="a", name="Absent", docs_dir=tmp_path / "gone")
    locked = Project(slug="l", name="Locked", docs_dir=tmp_path / "locked")
    plans = {"p": PlanState(project_slug="p")}
    real_stat = Path.stat

    def stat(self, *args, **kwargs):
        if self.name == "locked":
            raise PermissionError("denied")
        return real_stat(self, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Path, "stat", stat)
        problems = _pin_problems(projects=(pinned, absent, locked), plans=plans)
    assert problems == [
        "Pinned: its pinned plan README.md names no milestone",
        "Locked: its documents could not be read: denied",
    ]


# ---- review follow-ups, round 3 -------------------------------------------------------------


@pytest.mark.parametrize(
    ("event", "said"),
    [("dropped", "now dropped"), ("dropped from dashboard", "now dropped"), ("go from cli", "go given")],
)
def test_drops_and_gos_as_the_writers_log_them_count_as_moved(event: str, said: str) -> None:
    since = NOW - timedelta(hours=24)
    task = _task(task_id="T12", step="dropped", log=(f"- {OLD} step working", f"- {RECENT} {event}"))
    assert moved_line(task=task, since=since, now=NOW) == f"T12 {said}: title T12"


def test_a_task_filed_under_no_project_still_reports_movement() -> None:
    unfiled = _task(task_id="T13", step="done", log=(f"- {RECENT} done",)).with_fields(fields={"goal": ""})
    text = _briefing(tasks=(unfiled,))
    assert "no project\n- Moved: T13 finished: title T13" in text


def test_a_pinned_plan_whose_folder_is_gone_is_reported(tmp_path: Path) -> None:
    from spine.lead.briefing import _pin_problems

    gone = Project(slug="g", name="Gone", docs_dir=tmp_path / "gone", plan_doc="README.md")
    assert _pin_problems(projects=(gone,), plans={}) == ["Gone: its pinned plan README.md is missing"]


# ---- review follow-ups, round 4 -------------------------------------------------------------


def test_a_go_on_a_running_task_says_go_given_not_a_step() -> None:
    since = NOW - timedelta(hours=24)
    task = _task(task_id="T14", step="working", log=(f"- {OLD} step working", f"- {RECENT} go from cli"))
    assert moved_line(task=task, since=since, now=NOW) == "T14 go given: title T14"


def test_a_source_line_for_an_unregistered_project_lands_under_no_project(stalled_module) -> None:
    stalled_module.briefing_lines = lambda *, now: (
        SimpleNamespace(project_slug="retired", section="waits", text="T15: Q?"),
    )
    unfiled = _task(task_id="T15", step="needs_you", log=(f"- {RECENT} step needs_you",)).with_fields(
        fields={"goal": "retired"}
    )
    text = _briefing(tasks=(unfiled,), sources=("fake_stalled:briefing_lines",))
    assert text.count("no project") == 1
    assert "retired" not in text.splitlines()[0]


def test_a_progress_update_that_logs_step_go_is_not_a_new_go() -> None:
    since = NOW - timedelta(hours=24)
    task = _task(task_id="T16", step="go", log=(f"- {RECENT} step go",))
    assert moved_line(task=task, since=since, now=NOW) == "T16 now go: title T16"
