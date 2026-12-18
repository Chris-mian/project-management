"""`spine task …` verbs through the real argument parser, against temp dirs."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from spine.cli import SUBCOMMAND_MODULES, main
from spine.task.store import SessionTasks, TaskStore

EXIT_UNKNOWN_TASK = 4
EXIT_BAD_VALUE = 5
EXIT_WRONG_STEP = 7


@pytest.fixture(autouse=True)
def isolated_task_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    tasks_dir = tmp_path / "tasks"
    monkeypatch.setenv("SPINE_HOME", str(tmp_path / "spine-home"))
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tasks_dir))
    monkeypatch.delenv("SPINE_TASK_PREFIX", raising=False)
    return tasks_dir


def run(capsys: pytest.CaptureFixture[str], *arguments: str) -> tuple[int, list[str]]:
    code = main(["task", *arguments])
    return code, capsys.readouterr().out.splitlines()


def test_cli_lists_every_planned_module() -> None:
    for name in (
        "task",
        "taskprompt",
        "taskstop",
        "taskboard",
        "tasksweep",
        "taskimport",
        "taskfresh",
        "tasklearn",
    ):
        assert name in SUBCOMMAND_MODULES


def test_add_prints_id_then_push_state(capsys: pytest.CaptureFixture[str]) -> None:
    code, lines = run(capsys, "add", "Writer", "stalls", "--source", "later", "--kind", "data")
    assert code == 0
    assert lines == ["T1", "saved on this Mac, push pending"]
    task = TaskStore().get(task_id="T1")
    assert (task.title, task.source, task.kind, task.request) == (
        "Writer stalls",
        "later",
        "data",
        "Writer stalls",
    )


def test_big_task_flow_start_card_go(capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, "add", "Big", "thing", "--request", "Chris's words")
    code, lines = run(capsys, "start", "--session", "s1", "--id", "T1", "--size", "big")
    assert (code, lines) == (0, ["T1"])
    task = TaskStore().get(task_id="T1")
    assert task.step == "saved", "big with no go must not start working"
    assert task.owner.endswith(":s1")
    card = Path(TaskStore().tasks_dir.parent / "card.md")
    card.write_text("Goal: x\n- [ ] done means")
    code, lines = run(capsys, "card", "--id", "T1", "--file", str(card), "--kind", "code")
    assert lines == ["T1\tcard_ready"]
    code, lines = run(capsys, "current", "--session", "s1", "--json")
    view = json.loads(lines[0])
    assert view == {
        "id": "T1",
        "title": "Big thing",
        "step": "card_ready",
        "size": "big",
        "kind": "code",
        "goal": None,
        "has_card": True,
        "go_by": None,
        "waived": False,
    }
    code, lines = run(capsys, "go", "--id", "T1", "--by", "hook")
    assert lines == ["T1\tgo"]
    assert TaskStore().get(task_id="T1").go_by.startswith("hook ")


def test_start_with_title_creates_and_binds_a_working_task(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, lines = run(capsys, "start", "--session", "s9", "Quick", "fix", "--size", "tiny")
    assert (code, lines) == (0, ["T1"])
    task = TaskStore().get(task_id="T1")
    assert (task.step, task.size, task.source) == ("working", "tiny", "session")
    assert SessionTasks().current(session_id="s9") == "T1"


def test_start_needs_exactly_one_of_id_or_title(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["task", "start", "--session", "s"]) != 0


def test_card_from_stdin(capsys: pytest.CaptureFixture[str], monkeypatch) -> None:
    run(capsys, "add", "x")
    monkeypatch.setattr("sys.stdin", io.StringIO("the card\n"))
    _, lines = run(capsys, "card", "--id", "T1", "--stdin", "--size", "small")
    assert lines == ["T1\tsaved"]
    assert TaskStore().get(task_id="T1").card == "the card"


def test_step_ask_answer_feedback(capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, "add", "x")
    run(capsys, "step", "--id", "T1", "--step", "working", "--result", "half", "--pr", "u/1")
    _, lines = run(capsys, "ask", "--id", "T1", "--question", "Which env?")
    assert lines == ["T1\t1"]
    assert TaskStore().get(task_id="T1").step == "needs_you"
    _, lines = run(capsys, "answer", "--id", "T1", "--n", "1", "--text", "prod")
    assert lines == ["T1\tworking"]
    assert main(["task", "answer", "--id", "T1", "--n", "1", "--text", "again"]) == 5
    run(capsys, "feedback", "--id", "T1", "--line", "Done means", "--text", "too vague")
    task = TaskStore().get(task_id="T1")
    assert task.section(name="Result so far") == "half"
    assert task.pr == "u/1"
    assert task.questions() == ((True, "Which env? — answer: prod"),)
    assert task.section(name="Feedback").endswith("Done means: too vague")


@pytest.mark.parametrize(
    ("carried_by", "card", "go_by", "expected"),
    [
        ({}, "", "", "working"),
        ({}, "the card", "dashboard 2026-12-10T11:00:00-08:00", "working"),
        ({"run": "background"}, "", "", "saved"),
        ({"prepared_by": "runner"}, "the card", "", "saved"),
        ({"run": "background"}, "the card", "dashboard 2026-12-10T11:00:00-08:00", "go"),
    ],
)
def test_answering_the_last_question_puts_the_task_where_its_carrier_picks_it_up(
    capsys: pytest.CaptureFixture[str],
    carried_by: dict[str, str],
    card: str,
    go_by: str,
    expected: str,
) -> None:
    run(capsys, "add", "x")
    TaskStore().edit(
        task_id="T1",
        message="setup",
        change=lambda task: task.with_section(name="Card", text=card).with_fields(
            fields={**carried_by, "go_by": go_by}
        ),
    )
    run(capsys, "ask", "--id", "T1", "--question", "First?")
    run(capsys, "ask", "--id", "T1", "--question", "Second?")
    _, lines = run(capsys, "answer", "--id", "T1", "--n", "1", "--text", "yes")
    assert lines == ["T1\tneeds_you"]
    _, lines = run(capsys, "answer", "--id", "T1", "--n", "2", "--text", "no")
    assert lines == [f"T1\t{expected}"]


def test_done_drop_reopen(capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, "add", "x")
    assert run(capsys, "done", "--id", "T1")[1] == ["T1\tdone"]
    assert run(capsys, "reopen", "--id", "T1")[1] == ["T1\tsaved"]
    assert run(capsys, "drop", "--id", "T1")[1] == ["T1\tdropped"]


def test_keep_and_discard_only_apply_to_suggestions(capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, "add", "s1", "--source", "sweep", "--step", "suggested")
    run(capsys, "add", "s2", "--source", "sweep", "--step", "suggested")
    assert run(capsys, "keep", "--id", "T1")[1] == ["T1\tsaved"]
    assert run(capsys, "discard", "--id", "T2")[1] == ["T2\tdropped"]
    assert main(["task", "keep", "--id", "T1"]) == EXIT_WRONG_STEP


def test_unknown_task_exits_four(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["task", "done", "--id", "T404"]) == EXIT_UNKNOWN_TASK
    assert "no task" in capsys.readouterr().err


def test_list_and_show(capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, "add", "open", "one")
    run(capsys, "add", "closed")
    run(capsys, "done", "--id", "T2")
    _, lines = run(capsys, "list")
    assert lines == ["T1\tsaved\tunset\tunset\t-\topen one", "T2\tdone\tunset\tunset\t-\tclosed"]
    _, lines = run(capsys, "list", "--open", "--json")
    assert [row["id"] for row in json.loads("\n".join(lines))] == ["T1"]
    _, lines = run(capsys, "show", "--id", "T1")
    assert lines[0] == "---" and "id: T1" in lines


def test_bind_current_waive(capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, "add", "x")
    assert run(capsys, "current", "--session", "s1", "--json")[1] == ["null"]
    assert run(capsys, "current", "--session", "s1")[1] == []
    assert main(["task", "bind", "--session", "s1", "--id", "T9"]) == EXIT_UNKNOWN_TASK
    run(capsys, "bind", "--session", "s1", "--id", "T1")
    assert run(capsys, "current", "--session", "s1")[1] == ["T1\tsaved\tx"]
    run(capsys, "waive", "--session", "s1")
    view = json.loads(run(capsys, "current", "--session", "s1", "--json")[1][0])
    assert view["waived"] is True
    assert TaskStore().get(task_id="T1").waived.startswith("no card ")


# ---- the message thread ----------------------------------------------------------------------


def _count_kicks(*, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    kicks: list[str] = []
    monkeypatch.setattr("spine.taskrun.api.kick", lambda: kicks.append("kick"))
    return kicks


def test_say_adds_a_message_and_kicks_the_runner(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    kicks = _count_kicks(monkeypatch=monkeypatch)
    run(capsys, "add", "widgets")
    assert run(capsys, "say", "--id", "T1", "--text", "use the  backend_api")[1] == ["T1\tsaved"]
    assert kicks == ["kick"]
    assert "you: use the backend_api" in TaskStore().get(task_id="T1").section(name="Messages")
    assert main(["task", "say", "--id", "T404", "--text", "x"]) == EXIT_UNKNOWN_TASK
    assert main(["task", "say", "--id", "T1", "--text", "  "]) == EXIT_BAD_VALUE
    assert kicks == ["kick"], "a refused message must not start the runner"


def test_inbox_prints_unread_and_take_marks_them_read(capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, "add", "widgets")
    assert run(capsys, "inbox", "--id", "T1") == (0, [])
    run(capsys, "say", "--id", "T1", "--text", "first")
    run(capsys, "say", "--id", "T1", "--text", "second")
    code, lines = run(capsys, "inbox", "--id", "T1")
    assert code == 0
    assert [line.split(" ", 1)[1] for line in lines] == ["first", "second"]
    assert run(capsys, "inbox", "--id", "T1")[1] == lines, "without --take nothing is consumed"
    assert run(capsys, "inbox", "--id", "T1", "--take")[1] == lines
    assert run(capsys, "inbox", "--id", "T1", "--take") == (0, [])
    assert TaskStore().get(task_id="T1").field(key="messages_read") == "2"
    assert main(["task", "inbox", "--id", "T404"]) == EXIT_UNKNOWN_TASK


def test_step_hands_over_new_messages_once(capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, "add", "widgets")
    assert run(capsys, "step", "--id", "T1", "--step", "working")[1] == ["T1\tworking"]
    assert "messages_read" not in TaskStore().get(task_id="T1").fields
    run(capsys, "say", "--id", "T1", "--text", "also cover ABC-212")
    run(capsys, "say", "--id", "T1", "--text", "and the docs")
    assert run(capsys, "step", "--id", "T1")[1] == [
        "T1\tworking",
        "New messages for this task:",
        "- also cover ABC-212",
        "- and the docs",
    ]
    assert run(capsys, "step", "--id", "T1")[1] == ["T1\tworking"]
    assert run(capsys, "inbox", "--id", "T1") == (0, [])


def test_step_refuses_needs_you_without_a_question(capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, "add", "x")
    run(capsys, "step", "--id", "T1", "--step", "working")
    code = main(["task", "step", "--id", "T1", "--step", "needs_you", "--missing", "a count"])
    error = capsys.readouterr().err
    assert code == EXIT_BAD_VALUE
    assert "spine task ask --id T1" in error
    task = TaskStore().get(task_id="T1")
    assert task.step == "working", "a refused step must change nothing"
    assert task.section(name="Missing") == ""


def test_step_to_needs_you_is_fine_once_a_question_is_open(
    capsys: pytest.CaptureFixture[str],
) -> None:
    run(capsys, "add", "x")
    run(capsys, "ask", "--id", "T1", "--question", "Which env?")
    run(capsys, "step", "--id", "T1", "--step", "working")
    code, lines = run(capsys, "step", "--id", "T1", "--step", "needs_you")
    assert (code, lines) == (0, ["T1\tneeds_you"])


def test_ask_does_not_repeat_an_open_question(capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, "add", "x")
    run(capsys, "ask", "--id", "T1", "--question", "Which env?")
    _, lines = run(capsys, "ask", "--id", "T1", "--question", "Which   env?")
    assert lines == ["T1\t1"]
    run(capsys, "answer", "--id", "T1", "--n", "1", "--text", "prod")
    _, lines = run(capsys, "ask", "--id", "T1", "--question", "Which env?")
    assert lines == ["T1\t2"], "an answered question may be asked again"


def test_ask_refuses_an_empty_question_and_matches_spacing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    run(capsys, "add", "x")
    assert main(["task", "ask", "--id", "T1", "--question", "   "]) == EXIT_BAD_VALUE
    assert TaskStore().get(task_id="T1").step != "needs_you"
