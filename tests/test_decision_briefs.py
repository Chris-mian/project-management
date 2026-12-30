"""Decision briefs: a question kept on one line, answered once from the board or the CLI."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from spine.cli import main
from spine.serve.api import task_answer_payload
from spine.serve.page import render_page
from spine.serve.server import MUTATING_PATHS, TASK_ANSWER_PATH
from spine.task import _apply_ask, _apply_card, _apply_go, answer_brief
from spine.task.decision_briefs import (
    Brief,
    BriefParts,
    answer_message,
    brief_text,
    briefs_of,
    open_briefs,
    parse_brief,
)
from spine.task.merge import merge_task_texts
from spine.task.messages import unread
from spine.task.model import InvalidTaskValueError, Task, parse_task, render_task
from spine.task.store import TaskStore
from spine.taskboard.actions import WrongStepError, apply_go, change_state
from spine.taskboard.board import build_row, waits_on_you
from spine.taskrun.config import parse_config
from spine.taskrun.results import RunOutput, settle_work
from spine.taskrun.tick import _repo_named_in

from .test_start_receipt import _go, _runner, _stored
from .test_taskrun import NOW, FakeLauncher

FULL_PARTS = BriefParts(
    recommendation="SQLite",
    options=("SQLite", "plain files"),
    if_wrong="one migration later",
    blocks="the import step",
    details="Both work offline.",
    required=True,
)


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SPINE_HOME", str(tmp_path / "spine-home"))
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tmp_path / "tasks"))
    monkeypatch.setenv("SPINE_CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    monkeypatch.setenv("SPINE_TASKRUN_KICK", "off")
    monkeypatch.delenv("SPINE_TASK_PREFIX", raising=False)
    return tmp_path


def _card_ready() -> str:
    """A carded task the runner carries, waiting for go."""
    task_id = TaskStore().add(title="Pick a store", request="Pick a store", source="t").task_id
    fields = {"run": "background", "kind": "doc", "step": "card_ready", "session_claim": ""}
    TaskStore().edit(
        task_id=task_id,
        message="card",
        change=lambda task: _apply_card(task=task, card="Goal: pick", updates={}).with_fields(
            fields=fields
        ),
    )
    return task_id


def _ask(*, task_id: str, question: str, parts: BriefParts | None = None) -> Task:
    return TaskStore().edit(
        task_id=task_id,
        message="ask",
        change=lambda task: _apply_ask(task=task, question=question, parts=parts),
    )


def _only_open(*, task_id: str) -> Brief:
    (brief,) = open_briefs(task=_stored(task_id=task_id))
    return brief


# ---- the line --------------------------------------------------------------------------------


def test_a_brief_reads_back_every_part_it_was_written_with() -> None:
    text = brief_text(question="Which store?", parts=FULL_PARTS, brief_id="b0000abcd")
    brief = parse_brief(text=text, answered=False, number=2)
    assert (brief.brief_id, brief.number, brief.question) == ("b0000abcd", 2, "Which store?")
    assert brief.parts == FULL_PARTS
    assert brief.lines() == (
        "Required before go and done: Which store?",
        "Recommended: SQLite",
        "Options: SQLite · plain files",
        "If wrong: one migration later",
        "Blocks: the import step",
        "Details: Both work offline.",
    )


def test_a_brief_is_never_more_than_seven_short_lines() -> None:
    parts = BriefParts(
        recommendation="x" * 500, options=tuple(f"o{n}" for n in range(9)), details="d " * 400
    )
    brief = parse_brief(
        text=brief_text(question="q " * 300, parts=parts, brief_id="b1"), answered=False, number=1
    )
    assert len(brief.lines()) <= 7
    assert all(len(line) <= 200 for line in brief.lines())
    assert len(brief.parts.options) == 5


def test_separators_inside_a_part_cannot_split_the_brief_or_its_answer() -> None:
    text = brief_text(
        question="A ¦ id: bad — answer: no",
        parts=BriefParts(options=("left | right", "up")),
        brief_id="b1",
    )
    brief = parse_brief(text=text, answered=False, number=1)
    assert brief.brief_id == "b1"
    assert brief.parts.options == ("left / right", "up")
    assert " — answer: " not in text
    answered = parse_brief(text=f"{text} — answer: yes", answered=True, number=1)
    assert (answered.answer, answered.revision) == ("yes", brief.revision)


def test_a_line_written_before_briefs_is_a_brief_with_an_id_from_its_text() -> None:
    brief = parse_brief(text="Which env?", answered=False, number=1)
    assert brief.question == "Which env?"
    assert brief.brief_id == "r" + brief.revision
    assert brief.lines() == ("Which env?",)


def test_each_ask_gets_its_own_id_and_an_open_question_is_not_asked_twice() -> None:
    task_id = _card_ready()
    _ask(task_id=task_id, question="Which store?")
    _ask(task_id=task_id, question="Which  store?")
    _ask(task_id=task_id, question="Which env?")
    ids = [brief.brief_id for brief in briefs_of(task=_stored(task_id=task_id))]
    assert len(ids) == 2 and len(set(ids)) == 2
    assert all(brief_id.startswith("b") for brief_id in ids)


# ---- one answer path -------------------------------------------------------------------------


def test_the_board_answers_by_id_and_refuses_a_question_that_changed() -> None:
    task_id = _card_ready()
    _ask(task_id=task_id, question="Which store?", parts=FULL_PARTS)
    brief = _only_open(task_id=task_id)
    stale = task_answer_payload(
        task_id=task_id, brief_id=brief.brief_id, revision="0000000", answer="SQLite"
    )
    assert "changed after the page loaded" in str(stale["error"])
    missing = task_answer_payload(task_id=task_id, brief_id=brief.brief_id, revision="", answer="x")
    assert "error" in missing
    done = task_answer_payload(
        task_id=task_id, brief_id=brief.brief_id, revision=brief.revision, answer="SQLite"
    )
    assert done.get("ok")
    (answered,) = briefs_of(task=_stored(task_id=task_id))
    assert (answered.answered, answered.answer) == (True, "SQLite")
    again = task_answer_payload(
        task_id=task_id, brief_id=brief.brief_id, revision=brief.revision, answer="files"
    )
    assert "no open question" in str(again["error"])


def test_the_cli_answers_by_number_through_the_same_path() -> None:
    task_id = _card_ready()
    _ask(task_id=task_id, question="Which store?")
    assert main(["task", "answer", "--id", task_id, "--n", "1", "--text", "files"]) == 0
    (answered,) = briefs_of(task=_stored(task_id=task_id))
    assert answered.answer == "files"


def test_an_empty_answer_is_refused() -> None:
    task_id = _card_ready()
    _ask(task_id=task_id, question="Which store?")
    brief = _only_open(task_id=task_id)
    with pytest.raises(InvalidTaskValueError):
        answer_brief(
            task=_stored(task_id=task_id),
            brief_id=brief.brief_id,
            revision=brief.revision,
            answer="  \n ",
        )


def test_an_answer_after_go_reaches_the_runner_as_a_message_and_resumes_it(
    tmp_path: Path,
) -> None:
    task_id = _go(title="Tidy")
    _ask(task_id=task_id, question="Which store?")
    brief = _only_open(task_id=task_id)
    task_answer_payload(
        task_id=task_id, brief_id=brief.brief_id, revision=brief.revision, answer="SQLite"
    )
    task = _stored(task_id=task_id)
    assert [message.text for message in unread(task=task)] == ['Answer to "Which store?": SQLite']
    launcher = FakeLauncher()
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert launcher.started


def test_an_answer_before_go_sends_nothing_to_the_runner() -> None:
    task_id = _card_ready()
    _ask(task_id=task_id, question="Which store?")
    assert main(["task", "answer", "--id", task_id, "--n", "1", "--text", "files"]) == 0
    assert not unread(task=_stored(task_id=task_id))


# ---- required ---------------------------------------------------------------------------------


def test_a_required_question_before_go_keeps_the_task_waiting_for_go() -> None:
    task_id = _card_ready()
    task = _ask(task_id=task_id, question="Which store?", parts=FULL_PARTS)
    assert task.step == "card_ready"


def test_a_required_question_blocks_every_go_until_it_is_answered() -> None:
    task_id = _card_ready()
    task = _ask(task_id=task_id, question="Which store?", parts=FULL_PARTS)
    with pytest.raises(InvalidTaskValueError, match="cannot go"):
        _apply_go(task=task, by="cli")
    with pytest.raises(InvalidTaskValueError, match="cannot go"):
        apply_go(
            task=task, by="dashboard", seen_updated_at=task.updated_at, seen_card=task.card_mark
        )
    assert main(["task", "go", "--id", task_id, "--by", "cli"]) != 0
    assert main(["task", "step", "--id", task_id, "--step", "go"]) != 0
    assert not _stored(task_id=task_id).go_by
    assert main(["task", "answer", "--id", task_id, "--n", "1", "--text", "SQLite"]) == 0
    assert main(["task", "go", "--id", task_id, "--by", "cli"]) == 0
    assert _stored(task_id=task_id).step == "go"


def test_a_required_question_blocks_done_from_the_board_and_the_cli() -> None:
    task_id = _go(title="Tidy")
    _ask(task_id=task_id, question="Ship it?", parts=BriefParts(required=True))
    with pytest.raises(InvalidTaskValueError, match="cannot done"):
        change_state(task_id=task_id, action="done")
    assert main(["task", "done", "--id", task_id]) != 0
    assert main(["task", "step", "--id", task_id, "--step", "done"]) != 0
    assert _stored(task_id=task_id).step != "done"
    assert main(["task", "drop", "--id", task_id]) == 0


def test_the_runner_starts_no_work_while_a_required_question_is_open(tmp_path: Path) -> None:
    task_id = _go(title="Tidy")
    # As a merge can leave it: go from one machine, a required question from another.
    TaskStore().edit(
        task_id=task_id,
        message="merged",
        change=lambda task: task.with_line_appended(
            name="Needs you",
            line="- [ ] "
            + brief_text(question="Ship?", parts=BriefParts(required=True), brief_id="b1"),
        ),
    )
    launcher = FakeLauncher()
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert not launcher.started


def test_a_dropped_task_with_a_required_question_is_not_blocked() -> None:
    task_id = _card_ready()
    _ask(task_id=task_id, question="Which?", parts=BriefParts(required=True))
    change_state(task_id=task_id, action="drop")
    assert _stored(task_id=task_id).step == "dropped"
    with pytest.raises(WrongStepError):
        change_state(task_id=task_id, action="keep")


# ---- what a run asks --------------------------------------------------------------------------


def test_a_run_asks_briefs_and_older_runs_still_ask_plain_questions() -> None:
    task_id = _go(title="Tidy")
    item = {
        "question": "Which store?",
        "recommendation": "SQLite",
        "options": ["SQLite", "files"],
        "if_wrong": "a migration",
        "blocks": "import",
        "details": "",
        "required": False,
    }
    output = RunOutput(
        is_ok=True,
        structured={"outcome": "needs_you", "result": "r", "questions": [item, "Old style?"]},
    )
    settle_work(store=TaskStore(), task_id=task_id, output=output)
    briefs = open_briefs(task=_stored(task_id=task_id))
    assert [(b.question, b.parts.recommendation) for b in briefs] == [
        ("Which store?", "SQLite"),
        ("Old style?", ""),
    ]


def test_a_finished_run_with_a_required_question_waits_for_the_answer() -> None:
    task_id = _go(title="Tidy")
    required = {
        "question": "Merge now?",
        "recommendation": "yes",
        "options": [],
        "if_wrong": "",
        "blocks": "",
        "details": "",
        "required": True,
    }
    output = RunOutput(
        is_ok=True, structured={"outcome": "done", "result": "r", "questions": [required]}
    )
    task = settle_work(store=TaskStore(), task_id=task_id, output=output)
    assert task.step == "needs_you"
    assert [b.question for b in open_briefs(task=task)] == ["Merge now?"]


# ---- merge, board and page --------------------------------------------------------------------


def test_two_machines_answering_one_brief_keep_one_answered_line() -> None:
    task_id = _card_ready()
    _ask(task_id=task_id, question="Which store? — answer: maybe", parts=FULL_PARTS)
    base = _stored(task_id=task_id)
    brief = _only_open(task_id=task_id)

    def answered(answer: str) -> str:
        task = answer_brief(
            task=base, brief_id=brief.brief_id, revision=brief.revision, answer=answer
        )
        return render_task(task=task)

    merged = merge_task_texts(
        base=render_task(task=base), ours=answered("SQLite"), theirs=answered("SQLite")
    )
    assert merged is not None
    briefs = briefs_of(task=parse_task(text=merged))
    assert [(b.brief_id, b.answered, b.answer) for b in briefs] == [
        (brief.brief_id, True, "SQLite")
    ]


def test_the_board_row_carries_open_briefs_and_plain_questions() -> None:
    task_id = _card_ready()
    _ask(task_id=task_id, question="Which store?", parts=FULL_PARTS)
    row = build_row(task=_stored(task_id=task_id), now=NOW).as_dict()
    assert row["questions"] == ["Which store?"]
    (brief,) = row["briefs"]
    assert brief["required"] is True and brief["recommendation"] == "SQLite"
    assert brief["lines"][0].endswith("Which store?")


def test_the_page_answers_briefs_by_post_only() -> None:
    assert TASK_ANSWER_PATH in MUTATING_PATHS
    page = render_page()
    assert "function taskBrief(" in page and "'/api/task/answer'" in page
    assert "answer the required question first" in page
    assert "textContent=''" not in page


def test_an_open_question_asked_again_as_required_becomes_required_in_place() -> None:
    task_id = _go(title="Tidy")
    _ask(task_id=task_id, question="Which store?")
    first = _only_open(task_id=task_id)
    _ask(task_id=task_id, question="Which store?", parts=FULL_PARTS)
    again = _only_open(task_id=task_id)
    assert again.brief_id == first.brief_id and again.required
    assert again.revision != first.revision
    assert main(["task", "done", "--id", task_id]) != 0


def test_a_task_with_an_open_required_question_still_waits_on_you() -> None:
    task_id = _go(title="Tidy")
    _ask(task_id=task_id, question="One?")
    _ask(task_id=task_id, question="Two?", parts=BriefParts(required=True))
    first = open_briefs(task=_stored(task_id=task_id))[0]
    task_answer_payload(
        task_id=task_id, brief_id=first.brief_id, revision=first.revision, answer="a"
    )
    task = _stored(task_id=task_id)
    assert unread(task=task)
    assert waits_on_you(task=task, now=NOW)


def test_an_answer_message_quotes_the_whole_question() -> None:
    task_id = _go(title="Tidy")
    question = "Skip invalid import rows " + "x" * 120 + " for daily uploads?"
    _ask(task_id=task_id, question=question)
    assert main(["task", "answer", "--id", task_id, "--n", "1", "--text", "no"]) == 0
    (message,) = unread(task=_stored(task_id=task_id))
    assert message.text == f'Answer to "{question}": no'


def test_a_draft_answer_is_kept_per_question_version() -> None:
    assert "const key=t.id+' '+b.id+' '+b.rev;" in render_page()


@pytest.mark.parametrize(
    ("answer", "named"), [("Stop. Neither is correct.", ""), ("alpha", "alpha")]
)
def test_an_answer_picks_a_repository_by_its_own_words_not_the_question(
    answer: str, named: str
) -> None:
    config = parse_config(
        text=json.dumps({"repos": {name: {"path": f"/{name}"} for name in ("alpha", "beta")}})
    )
    brief = parse_brief(text="Which repository, alpha or beta?", answered=False, number=1)
    message = answer_message(brief=brief, answer=answer)
    assert _repo_named_in(texts=(message,), config=config) == named


def test_a_one_click_option_keeps_a_bare_pipe_as_written() -> None:
    text = brief_text(
        question="Filter?", parts=BriefParts(options=("^(queued|running)$", "all")), brief_id="b1"
    )
    brief = parse_brief(text=text, answered=False, number=1)
    assert brief.parts.options == ("^(queued|running)$", "all")


def test_a_quote_and_colon_in_the_answer_stay_in_the_answer() -> None:
    config = parse_config(
        text=json.dumps({"repos": {name: {"path": f"/{name}"} for name in ("alpha", "beta")}})
    )
    brief = parse_brief(text='Which "repo"?', answered=False, number=1)
    message = answer_message(brief=brief, answer='Use alpha. The "mirror": beta is read-only.')
    assert _repo_named_in(texts=(message,), config=config) == ""


@pytest.mark.parametrize("from_board", [True, False])
def test_a_reopened_task_waits_for_a_new_go_before_an_answer_restarts_it(
    tmp_path: Path, from_board: bool
) -> None:
    task_id = _go(title="Tidy")
    change_state(task_id=task_id, action="done")
    if from_board:
        change_state(task_id=task_id, action="reopen")
    else:
        assert main(["task", "reopen", "--id", task_id]) == 0
    assert not _stored(task_id=task_id).go_by
    _ask(task_id=task_id, question="Which store?", parts=BriefParts(required=True))
    assert main(["task", "answer", "--id", task_id, "--n", "1", "--text", "SQLite"]) == 0
    assert not unread(task=_stored(task_id=task_id))
    launcher = FakeLauncher()
    _runner(launcher=launcher, tmp_path=tmp_path).tick()
    assert not launcher.started


def test_answering_the_last_question_before_go_puts_go_back_on_the_board() -> None:
    task_id = _card_ready()
    _ask(task_id=task_id, question="Weekly breakdown?")
    brief = _only_open(task_id=task_id)
    assert _stored(task_id=task_id).step == "needs_you"
    task_answer_payload(
        task_id=task_id, brief_id=brief.brief_id, revision=brief.revision, answer="yes"
    )
    task = _stored(task_id=task_id)
    assert task.step == "card_ready" and not unread(task=task)
    assert main(["task", "go", "--id", task_id, "--by", "cli"]) == 0
    assert _stored(task_id=task_id).step == "go"
