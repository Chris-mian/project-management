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
    assert moved_line(task=fresh, since=since) == "T1 finished: title T1"
    assert moved_line(task=stale, since=since) == ""


def test_an_open_task_moved_when_its_last_step_is_recent() -> None:
    since = NOW - timedelta(hours=24)
    moved = _task(task_id="T3", step="in_review", log=(f"- {OLD} step working", f"- {RECENT} step in_review"))
    still = _task(task_id="T4", step="working", log=(f"- {OLD} step working", f"- {RECENT} noted"))
    assert moved_line(task=moved, since=since) == "T3 now in review: title T3"
    assert moved_line(task=still, since=since) == ""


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
