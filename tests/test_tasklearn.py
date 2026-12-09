"""spine tasklearn against temp dirs and a fake same-correction judge; never a real model."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta
from pathlib import Path

import pytest

from spine.classify.client import ModelUnavailableError
from spine.cli import main
from spine.task.store import TaskStore
from spine.tasklearn import (
    LearnLedger,
    ModelCorrectionJudge,
    apply_feedback,
    parse_card,
    render_card,
    undo_permanent_line,
)

TODAY = date(2026, 12, 9)
REAL_CARDS_DIR = Path("~/dev/docs/claude-config/cards").expanduser()

# A copy of claude-config/cards/investigation.md as of this build.
INVESTIGATION_CARD = """# Card template: investigation

Lines every card has: Understood · Done means · Plan · Won't do · Need from you · Read / Not read.

## This kind must also state
- The question in one sentence, and the decision it feeds.
- Each source to be used and why it is in; what is deliberately left out.
- The time range covered.
- When to stop, and what Chris receives at the end.

## Permanent checklist
Lines Chris has corrected before for this kind. Seven at most.
- Open the primary material (the thread, the PRs, the doc) before sizing the plan, not a summary of it.
- A search that returns nothing is not proof of absence; say which second check was run.
- Say next to every number which environment it comes from.

## Recently corrected
One line per correction, with its date. A line that does not repeat within 30 days is removed.
A line that repeats moves to the permanent checklist.
"""


class FakeJudge:
    """Matches when a keyword shared with an earlier line appears; records every call."""

    def __init__(self, *, keyword: str | None = None, failure: Exception | None = None) -> None:
        self.keyword = keyword
        self.failure = failure
        self.calls: list[tuple[str, str, tuple[str, ...]]] = []

    def same_as(self, *, kind: str, correction: str, earlier: Sequence[str]) -> int | None:
        self.calls.append((kind, correction, tuple(earlier)))
        if self.failure is not None:
            raise self.failure
        if self.keyword is None or self.keyword not in correction:
            return None
        for index, text in enumerate(earlier):
            if self.keyword in text:
                return index
        return None


class RaisingMessages:
    def create(self, **keywords: object) -> object:
        raise RuntimeError("503 overloaded")


class RaisingClient:
    messages = RaisingMessages()


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SPINE_HOME", str(tmp_path / "spine-home"))
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tmp_path / "tasks"))
    monkeypatch.setenv("SPINE_CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    monkeypatch.delenv("SPINE_TASK_PREFIX", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    cards = tmp_path / "claude-config" / "cards"
    cards.mkdir(parents=True)
    (cards / "investigation.md").write_text(INVESTIGATION_CARD, encoding="utf-8")
    return tmp_path


def _cards(root: Path) -> Path:
    return root / "claude-config" / "cards"


def _changes(root: Path) -> str:
    return (root / "tasks" / "_card-changes.md").read_text(encoding="utf-8")


def _task_with_feedback(*, kind: str, lines: Sequence[str]) -> str:
    store = TaskStore()
    task = store.add(title=f"{kind} task", request="r", source="t", kind=kind)
    for line in lines:
        store.append(task_id=task.task_id, section="Feedback", line=line)
    return task.task_id


def _feedback(*, day: date, text: str, card_line: str = "general") -> str:
    return f"- {day.isoformat()}T10:00:00-08:00 {card_line}: {text}"


def _card(root: Path, kind: str = "investigation"):
    return parse_card(text=(_cards(root) / f"{kind}.md").read_text(encoding="utf-8"))


def test_first_correction_is_filed_dated_and_logged_once(isolated_env: Path) -> None:
    task_id = _task_with_feedback(
        kind="investigation", lines=[_feedback(day=TODAY, text="State the time range covered.")]
    )
    result = apply_feedback(judge=FakeJudge(), today=TODAY)
    card = _card(isolated_env)
    assert [(e.day, e.text, e.task_ids) for e in card.recent] == [
        (TODAY, "State the time range covered.", (task_id,))
    ]
    text = (_cards(isolated_env) / "investigation.md").read_text(encoding="utf-8")
    assert f"- 2026-12-09 State the time range covered. ({task_id})" in text
    assert "## This kind must also state\n- The question in one sentence" in text
    assert len(card.checklist) == 3
    assert "2026-12-09 · investigation · added to Recently corrected · State the time " in _changes(
        isolated_env
    )
    assert result.filed == 1
    again = apply_feedback(judge=FakeJudge(), today=TODAY)
    assert (again.filed, again.changes) == (0, ())


def test_card_line_prefixes_a_non_general_correction(isolated_env: Path) -> None:
    _task_with_feedback(
        kind="investigation",
        lines=[_feedback(day=TODAY, text="name the window", card_line="Done means")],
    )
    apply_feedback(judge=FakeJudge(), today=TODAY)
    assert _card(isolated_env).recent[0].text == "Done means: name the window"


def test_repeated_correction_moves_to_permanent_checklist(isolated_env: Path) -> None:
    first = _task_with_feedback(
        kind="investigation",
        lines=[_feedback(day=TODAY - timedelta(days=3), text="State the time range covered.")],
    )
    apply_feedback(judge=FakeJudge(keyword="time range"), today=TODAY)
    second = _task_with_feedback(
        kind="investigation", lines=[_feedback(day=TODAY, text="Say which time range you looked at")]
    )
    judge = FakeJudge(keyword="time range")
    result = apply_feedback(judge=judge, today=TODAY)
    card = _card(isolated_env)
    assert card.recent == ()
    assert card.checklist[-1] == "State the time range covered."
    assert len(card.checklist) == 4
    assert judge.calls == [
        ("investigation", "Say which time range you looked at", ("State the time range covered.",))
    ]
    assert [c.action for c in result.changes] == ["moved to Permanent checklist (corrected twice)"]
    assert f"State the time range covered. · {first}, {second}" in _changes(isolated_env)


def test_two_corrections_in_one_run_promote(isolated_env: Path) -> None:
    _task_with_feedback(
        kind="investigation",
        lines=[
            _feedback(day=TODAY - timedelta(days=1), text="cite the env for numbers"),
            _feedback(day=TODAY, text="numbers need the env next to them"),
        ],
    )
    apply_feedback(judge=FakeJudge(keyword="env"), today=TODAY)
    card = _card(isolated_env)
    assert card.checklist[-1] == "cite the env for numbers"
    assert card.recent == ()


def test_no_api_key_files_but_never_promotes(isolated_env: Path) -> None:
    _task_with_feedback(
        kind="investigation",
        lines=[
            _feedback(day=TODAY - timedelta(days=1), text="State the time range covered."),
            _feedback(day=TODAY, text="State the time range covered, again"),
        ],
    )
    result = apply_feedback(judge=ModelCorrectionJudge(), today=TODAY)
    card = _card(isolated_env)
    assert len(card.checklist) == 3
    assert [e.text for e in card.recent] == [
        "State the time range covered.",
        "State the time range covered, again",
    ]
    assert any("ANTHROPIC_API_KEY is not set" in note for note in result.notes)


def test_api_error_files_but_never_promotes(
    isolated_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    _task_with_feedback(
        kind="investigation",
        lines=[
            _feedback(day=TODAY - timedelta(days=1), text="a"),
            _feedback(day=TODAY, text="b"),
        ],
    )
    result = apply_feedback(judge=ModelCorrectionJudge(client=RaisingClient()), today=TODAY)
    assert [e.text for e in _card(isolated_env).recent] == ["a", "b"]
    assert any("503 overloaded" in note for note in result.notes)


def test_judge_failure_is_tried_once_per_run(isolated_env: Path) -> None:
    _task_with_feedback(
        kind="investigation",
        lines=[_feedback(day=TODAY, text=text) for text in ("one", "two", "three")],
    )
    judge = FakeJudge(failure=ModelUnavailableError("down"))
    apply_feedback(judge=judge, today=TODAY)
    assert len(judge.calls) == 1
    assert len(_card(isolated_env).recent) == 3


def test_lines_older_than_thirty_days_are_dropped(isolated_env: Path) -> None:
    path = _cards(isolated_env) / "investigation.md"
    old = (TODAY - timedelta(days=31)).isoformat()
    fresh = (TODAY - timedelta(days=29)).isoformat()
    path.write_text(
        INVESTIGATION_CARD + f"- {old} Old one-off (T1)\n- {fresh} Fresh one (T2)\n- undated line\n",
        encoding="utf-8",
    )
    result = apply_feedback(judge=FakeJudge(), today=TODAY)
    assert [e.text for e in _card(isolated_env).recent] == ["Fresh one", "undated line"]
    assert [(c.action, c.line, c.task_ids) for c in result.changes] == [
        ("dropped from Recently corrected (no repeat in 30 days)", "Old one-off", ("T1",))
    ]
    assert "- undated line\n" in path.read_text(encoding="utf-8")


def test_full_checklist_records_a_proposal_instead(isolated_env: Path) -> None:
    path = _cards(isolated_env) / "investigation.md"
    extra = "".join(f"- extra rule {n}\n" for n in range(4))
    yesterday = (TODAY - timedelta(days=1)).isoformat()
    full = INVESTIGATION_CARD.replace(
        "it comes from.\n", f"it comes from.\n{extra}"
    ) + f"- {yesterday} Name the owner of each finding (T7)\n"
    path.write_text(full, encoding="utf-8")
    assert len(_card(isolated_env).checklist) == 7
    task_id = _task_with_feedback(
        kind="investigation", lines=[_feedback(day=TODAY, text="Say who owns each finding")]
    )
    result = apply_feedback(judge=FakeJudge(keyword="own"), today=TODAY)
    card = _card(isolated_env)
    assert len(card.checklist) == 7
    assert [(e.text, e.day, e.task_ids) for e in card.recent] == [
        ("Name the owner of each finding", TODAY, ("T7", task_id))
    ]
    assert [c.action for c in result.changes] == [
        "proposed for Permanent checklist (checklist is full; not added)"
    ]
    assert LearnLedger().proposals() == (
        ("investigation", "Name the owner of each finding", ("T7", task_id)),
    )


def test_undo_removes_the_line_and_blocks_its_return(isolated_env: Path) -> None:
    removed = undo_permanent_line(kind="investigation", line_number=3, today=TODAY)
    assert removed == "Say next to every number which environment it comes from."
    assert len(_card(isolated_env).checklist) == 2
    assert "removed from Permanent checklist by undo" in _changes(isolated_env)

    _task_with_feedback(
        kind="investigation",
        lines=[
            _feedback(day=TODAY - timedelta(days=1), text="every number needs its environment"),
            _feedback(day=TODAY, text="number without environment again"),
        ],
    )
    judge = FakeJudge(keyword="environment")
    apply_feedback(judge=judge, today=TODAY)
    card = _card(isolated_env)
    assert len(card.checklist) == 2
    assert [e.text for e in card.recent] == ["every number needs its environment"]
    assert judge.calls[0][2] == (removed,)


def test_undo_rejects_unknown_line(isolated_env: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["tasklearn", "undo", "--kind", "investigation", "--line", "9"]) == 5
    assert main(["tasklearn", "undo", "--kind", "code", "--line", "1"]) == 4
    assert len(_card(isolated_env).checklist) == 3


def test_unset_kind_files_under_general_created_on_first_use(isolated_env: Path) -> None:
    assert not (_cards(isolated_env) / "general.md").exists()
    task_id = _task_with_feedback(kind="unset", lines=[_feedback(day=TODAY, text="Shorter replies")])
    apply_feedback(judge=FakeJudge(), today=TODAY)
    text = (_cards(isolated_env) / "general.md").read_text(encoding="utf-8")
    assert "## Permanent checklist\n" in text and "## Recently corrected\n" in text
    assert text.endswith(f"- 2026-12-09 Shorter replies ({task_id})\n")
    assert "· general · added to Recently corrected · Shorter replies" in _changes(isolated_env)


def test_dry_run_writes_nothing(isolated_env: Path) -> None:
    before = (_cards(isolated_env) / "investigation.md").read_text(encoding="utf-8")
    _task_with_feedback(kind="investigation", lines=[_feedback(day=TODAY, text="x")])
    _task_with_feedback(kind="unset", lines=[_feedback(day=TODAY, text="y")])
    result = apply_feedback(judge=FakeJudge(), today=TODAY, is_dry_run=True)
    assert len(result.changes) == 2
    assert (_cards(isolated_env) / "investigation.md").read_text(encoding="utf-8") == before
    assert not (_cards(isolated_env) / "general.md").exists()
    assert not (isolated_env / "tasks" / "_card-changes.md").exists()
    assert apply_feedback(judge=FakeJudge(), today=TODAY).filed == 2


def test_cli_apply_runs_without_a_key(
    isolated_env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _task_with_feedback(kind="investigation", lines=[_feedback(day=date.today(), text="cli one")])
    assert main(["tasklearn", "apply", "--dry-run"]) == 0
    assert "added to Recently corrected · cli one" in capsys.readouterr().out
    assert main(["tasklearn", "apply"]) == 0
    assert [e.text for e in _card(isolated_env).recent] == ["cli one"]


def test_render_round_trips_the_template_unchanged() -> None:
    assert render_card(card=parse_card(text=INVESTIGATION_CARD)) == INVESTIGATION_CARD


@pytest.mark.skipif(not REAL_CARDS_DIR.is_dir(), reason="real card templates not on this machine")
def test_real_templates_have_both_headings_and_round_trip() -> None:
    kinds = ("investigation", "code", "review", "design", "doc", "data", "message")
    for kind in kinds:
        path = REAL_CARDS_DIR / f"{kind}.md"
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        assert "\n## Permanent checklist\n" in text and "\n## Recently corrected\n" in text
        card = parse_card(text=text)
        assert 0 < len(card.checklist) <= 7
        assert render_card(card=card) == text
