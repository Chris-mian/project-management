"""The daily message: its three parts, the notes behind each line, and what gets closed."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from spine.classify.client import ModelUnavailableError
from spine.constants import (
    NOTIFY_FINISHED_QUESTION,
    NOTIFY_NO_RECORD,
    NOTIFY_STOPPED_QUESTION,
    TASK_SECTION_MISSING,
    TASK_SECTION_NEEDS_YOU,
    TASK_SECTION_RESULT,
)
from spine.model import Doc, DocKind, Project, ReadWhen
from spine.notify import notify_pass
from spine.notify.fill import FillReport, fill_notes
from spine.notify.message import daily_message
from spine.notify.notes import Note, all_notes, is_asking, load_notes, notes_path, save_notes
from spine.notify.places import Atlas, progress_bar
from spine.notify.run import is_digest_near, run_notify
from spine.notify.select import Selection, select
from spine.notify.state import NotifyState, load_state
from spine.notify.writer import ModelNoteWriter, PlanChoice, parse_note
from spine.plan import plan_in
from spine.task.model import Task, new_task
from spine.task.store import TaskStore
from spine.taskboard import build_board
from spine.tasksweep.transcripts import SessionTail, session_tail

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone(timedelta(hours=-5)))
GO_BY = "cli 2026-12-01T09:00:00-05:00"
SLUG = "relay"
PROJECT = Project(slug=SLUG, name="Relay", docs_dir=Path("."))
PLAN_LINES = (
    "# Relay",
    "## Milestone 1 — One switch (agreed)",
    "- [x] Draw the switch",
    "- [ ] Build the switch",
    "- [ ] Test the switch",
    "- [ ] Ship the switch",
    "## Milestone 2 — Old routes",
    "- [x] Move route A",
)
SESSION = "abc-1"
FINISHED_SENTENCE = "All three pages of T1 are live and nothing is left."
FAILED = "exit 1: no route to the chat service"
SETTLED_QUESTION = "Ship the switch today, " + "with every route moved over, " * 7 + "or wait?"


@pytest.fixture(autouse=True)
def isolated_task_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SPINE_HOME", str(tmp_path / "spine-home"))
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tmp_path / "tasks"))
    monkeypatch.setenv("SPINE_CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    monkeypatch.setenv("SPINE_CLAUDE_PROJECTS_DIR", str(tmp_path / "transcripts"))
    monkeypatch.delenv("SPINE_TASK_PREFIX", raising=False)


def _plan():
    return plan_in(
        doc=Doc(
            doc_id=f"{SLUG}:README",
            path=Path("README.md"),
            kind=DocKind.ROLLOUT,
            read_when=ReadWhen.IN_AREA,
            title="README.md",
            body="\n".join(PLAN_LINES),
            project_slug=SLUG,
        )
    )


def _task(*, task_id: str, step: str, hours_ago: float = 1, **fields: str) -> Task:
    stamp = (NOW - timedelta(hours=hours_ago)).isoformat()
    task = new_task(task_id=task_id, title=f"title {task_id}", request="r", source="t")
    return task.with_fields(fields={"step": step, "updated_at": stamp, "goal": SLUG, **fields})


def _atlas(*, tasks: list[Task]) -> Atlas:
    return Atlas(projects=[PROJECT], plans={SLUG: _plan()}, tasks=tasks)


def _selection(*, tasks: list[Task]):
    board = build_board(tasks=tasks, now=NOW)
    return select(rows=[row for group in board.groups for row in group.rows], now=NOW)


def _message(*, tasks: list[Task], notes: dict[str, Note] | None = None, problem_count: int = 0) -> str:
    return daily_message(
        selection=_selection(tasks=tasks),
        tasks={task.task_id: task for task in tasks},
        notes=notes or {},
        atlas=_atlas(tasks=tasks),
        problem_count=problem_count,
    )


# ---- the message ----------------------------------------------------------------------------


def test_a_line_shows_its_project_milestone_bar_and_plain_words() -> None:
    tasks = [
        _task(task_id="T1", step="needs_you", milestone="milestone-1"),
        _task(task_id="T2", step="working", milestone="milestone-1"),
        _task(task_id="T3", step="done"),
    ]
    notes = {
        "T1": Note(where="Half built.", state="needs_answer", question="Blue?", suggestion="Yes"),
        "T2": Note(where="Being tested."),
        "T3": Note(where="People can switch."),
    }
    assert _message(tasks=tasks, notes=notes).splitlines() == [
        "NEEDS YOUR DECISION (1)",
        "",
        "Relay · Milestone 1: One switch",
        "▓▓░░░░░░░░ 1 of 4",
        "• Half built. (T1)",
        "   → Blue? Suggested: Yes",
        "",
        "MOVING, NOTHING TO DO (1)",
        "",
        "Relay · Milestone 1: One switch",
        "▓▓░░░░░░░░ 1 of 4",
        "• Being tested. (T2)",
        "",
        "CLOSED (1)",
        "",
        "Relay · no milestone",
        "• People can switch. (T3)",
        "",
        "Closed by mistake? Reopen it on the board.",
    ]


def test_a_task_that_only_started_says_no_progress_and_never_that_it_started() -> None:
    task = _task(task_id="T1", step="working", hours_ago=30, go_by=GO_BY).with_log_entry(
        event="started by session 1234"
    ).with_fields(fields={"updated_at": (NOW - timedelta(hours=30)).isoformat()})
    text = _message(tasks=[task])
    assert NOTIFY_NO_RECORD in text and NOTIFY_STOPPED_QUESTION[0] in text
    assert "started by" not in text


def test_no_task_is_in_two_parts_and_every_one_that_needs_an_answer_asks_a_question() -> None:
    tasks = [
        _task(task_id="T1", step="working", hours_ago=30, go_by=GO_BY),
        _task(task_id="T2", step="card_ready").with_section(name="Card", text="Goal: x"),
        _task(task_id="T3", step="in_review"),
        _task(task_id="T4", step="working"),
    ]
    text = _message(tasks=tasks)
    assert all(text.count(f"({task.task_id})") == 1 for task in tasks)
    assert text.count("   → ") == text.split("MOVING")[0].count("• ")


def test_a_question_on_the_task_is_asked_with_its_recommendation() -> None:
    line = "- [ ] Which store? ¦ id: b1a2b3c4d ¦ rec: SQLite ¦ options: SQLite | files"
    task = _task(task_id="T1", step="needs_you").with_section(name=TASK_SECTION_NEEDS_YOU, text=line)
    assert "→ Which store? Suggested: SQLite" in _message(tasks=[task])


def test_work_whose_note_asks_a_question_is_a_decision_not_moving(tmp_path: Path) -> None:
    task = _task(task_id="T1", step="working")
    stamp = datetime.now().astimezone().isoformat()
    store = _store(tasks=[task.with_fields(fields={"updated_at": stamp})])
    asks = Note(
        where="Half built.", state="needs_answer", question="Use the new store?", task_updated_at=stamp
    )
    save_notes(path=notes_path(machine="box"), notes={"T1": asks})
    (text,) = notify_pass(is_dry_run=True)
    assert text.startswith("NEEDS YOUR DECISION (1)") and "→ Use the new store?" in text
    assert "MOVING" not in text and store.get(task_id="T1") is not None


def test_a_question_already_answered_on_the_task_is_not_asked_again() -> None:
    line = "- [x] Ship today? ¦ id: b1a2b3c4d — answer: yes"
    task = _task(task_id="T1", step="working", hours_ago=30, go_by=GO_BY).with_section(
        name=TASK_SECTION_NEEDS_YOU, text=line
    )
    note = Note(where="Built.", state="needs_answer", question="Ship today?")
    text = _message(tasks=[task], notes={"T1": note})
    assert "Ship today" not in text and NOTIFY_STOPPED_QUESTION[0] in text


def test_a_stopped_task_that_looks_finished_asks_to_be_closed() -> None:
    task = _task(task_id="T1", step="working", hours_ago=30, go_by=GO_BY)
    text = _message(tasks=[task], notes={"T1": Note(where="Live.", state="finished")})
    question, suggestion = NOTIFY_FINISHED_QUESTION
    assert f"→ {question} Suggested: {suggestion}" in text


def test_a_guessed_place_says_so_and_an_unknown_one_is_no_project() -> None:
    unfiled = _task(task_id="T1", step="working", goal="")
    note = Note(where="Going.", project=SLUG, milestone="milestone-1")
    assert "probably Relay · Milestone 1: One switch" in _message(tasks=[unfiled], notes={"T1": note})
    filed = _task(task_id="T1", step="working")
    assert "Relay · probably Milestone 1: One switch" in _message(tasks=[filed], notes={"T1": note})
    assert "no project" in _message(tasks=[unfiled])


def test_each_part_is_capped_and_says_how_many_more() -> None:
    tasks = [_task(task_id=f"T{n}", step="needs_you") for n in range(1, 9)]
    text = _message(tasks=tasks)
    assert "NEEDS YOUR DECISION (8)" in text and "3 more on the board." in text
    assert text.count("• ") == 5


def test_unread_task_files_are_counted_and_a_quiet_day_says_nothing() -> None:
    assert _message(tasks=[]) == ""
    assert _message(tasks=[], problem_count=1).startswith("1 task files could not be read")


def test_an_old_finish_edited_today_is_not_closed_today() -> None:
    old = _task(task_id="T2", step="done").with_section(
        name="Log", text=f"- {(NOW - timedelta(days=3)).isoformat()} done"
    )
    assert _message(tasks=[old]) == ""


def test_the_bar_is_full_only_when_all_is_done() -> None:
    assert progress_bar(done=19, total=20) == "▓▓▓▓▓▓▓▓▓░ 19 of 20"
    assert progress_bar(done=2, total=2) == "▓▓▓▓▓▓▓▓▓▓ 2 of 2"
    assert progress_bar(done=0, total=0) == ""


def test_a_finished_milestone_is_not_offered_as_a_guess() -> None:
    (choice,) = _atlas(tasks=[]).choices()
    assert [key for key, _ in choice.milestones] == ["milestone-1"]
    task = _task(task_id="T1", step="working")
    note = Note(where="Going.", project=SLUG, milestone="milestone-2")
    assert "Relay · no milestone" in _message(tasks=[task], notes={"T1": note})


# ---- the note writer --------------------------------------------------------------------------

CHOICES = (PlanChoice(slug=SLUG, name="Relay", milestones=(("milestone-1", "One switch"),)),)
TAIL = SessionTail(messages=(f"Done. {FINISHED_SENTENCE}",), said_at=NOW, is_last_word=True)


def _payload(**fields: str) -> str:
    names = ("left", "evidence", "question", "repeats", "suggestion", "project", "milestone")
    answer = dict.fromkeys(names, "")
    return json.dumps({**answer, "where": "Pages are live.", "state": "unfinished", **fields})


def test_finished_needs_the_sessions_own_words_said_last() -> None:
    payload = _payload(state="finished", evidence=FINISHED_SENTENCE)
    assert parse_note(payload=payload, tail=TAIL, choices=CHOICES).state == "finished"
    invented = _payload(state="finished", evidence="Everything was delivered.")
    assert parse_note(payload=invented, tail=TAIL, choices=CHOICES).state == "unfinished"
    empty = _payload(state="finished")
    assert parse_note(payload=empty, tail=TAIL, choices=CHOICES).state == "unfinished"
    resumed = replace(TAIL, is_last_word=False)
    assert parse_note(payload=payload, tail=resumed, choices=CHOICES).state == "unfinished"
    assert parse_note(payload=payload, tail=None, choices=CHOICES).state == "unfinished"
    leftover = _payload(state="finished", evidence=FINISHED_SENTENCE, left="the audit log")
    assert parse_note(payload=leftover, tail=TAIL, choices=CHOICES).state == "unfinished"


@pytest.mark.parametrize(
    ("messages", "evidence", "state"),
    [
        (("The exporter is live, but audit logging is missing.",), "The exporter is live", "unfinished"),
        (("The exporter is live.", "It broke again."), "The exporter is live.", "unfinished"),
        (("Summary:\n- **The exporter is live**\n",), "The exporter is live.", "finished"),
        (("Export `T_12` is _live_.",), "Export T_12 is live.", "finished"),
        (("Export `T_12` is live.",), "Export T12 is live.", "unfinished"),
        (("x" * 4000 + " is live. Bye.",), "x" * 4000 + " is live.", "unfinished"),
    ],
    ids=["half a sentence", "an earlier message", "a whole line", "markup", "another name", "a cut sentence"],
)
def test_the_proof_is_a_whole_sentence_of_the_last_message(
    messages: tuple[str, ...], evidence: str, state: str
) -> None:
    tail = replace(TAIL, messages=messages)
    payload = _payload(state="finished", evidence=evidence)
    assert parse_note(payload=payload, tail=tail, choices=CHOICES).state == state


@pytest.mark.parametrize(
    ("repeats", "is_asked"),
    [
        ("", True),
        ("none", True),
        (SETTLED_QUESTION, False),
        (f"- [x] {SETTLED_QUESTION} — answer: yes", False),
    ],
)
def test_only_a_question_settled_on_the_task_is_left_out(repeats: str, is_asked: bool) -> None:
    payload = _payload(state="needs_answer", question="Should it go out now?", repeats=repeats)
    note = parse_note(payload=payload, tail=None, choices=CHOICES)
    task = _task(task_id="T1", step="working")
    assert is_asking(note=note, task=task)
    settled = task.with_section(
        name=TASK_SECTION_NEEDS_YOU, text=f"- [x] {SETTLED_QUESTION} ¦ id: b1a2b3c4d — answer: yes"
    )
    assert is_asking(note=note, task=settled) == is_asked


def test_a_place_that_was_not_offered_is_dropped() -> None:
    note = parse_note(payload=_payload(project="other", milestone="milestone-1"), tail=None, choices=CHOICES)
    assert (note.project, note.milestone) == ("", "")
    note = parse_note(payload=_payload(project=SLUG, milestone="m9"), tail=None, choices=CHOICES)
    assert (note.project, note.milestone) == (SLUG, "")


def test_an_unusable_answer_is_a_model_failure() -> None:
    for payload in ("not json", "[]", _payload(where="")):
        with pytest.raises(ModelUnavailableError):
            parse_note(payload=payload, tail=None, choices=CHOICES)


def test_the_writer_sends_the_task_and_the_session_words() -> None:
    seen: list[str] = []

    def create(**request: object) -> object:
        seen.append(request["messages"][0]["content"])
        block = SimpleNamespace(type="text", text=_payload())
        return SimpleNamespace(content=[block], stop_reason="end_turn")

    client = SimpleNamespace(messages=SimpleNamespace(create=create))
    note = ModelNoteWriter(client=client).write(
        task=_task(task_id="T1", step="working"), tail=TAIL, choices=CHOICES
    )
    assert note.where == "Pages are live."
    assert FINISHED_SENTENCE in seen[0] and "title T1" in seen[0]


# ---- the session's last words -----------------------------------------------------------------


def _transcript(
    *,
    tmp_path: Path,
    lines: list[tuple[str, str]],
    folder: str = "-Users-x-dev",
    block: str = "text",
) -> None:
    """A session's file; `block` is the kind of its last entry's content."""
    home = tmp_path / "transcripts" / folder
    home.mkdir(parents=True, exist_ok=True)
    entries = [
        {
            "type": who,
            "timestamp": (NOW - timedelta(hours=40) + timedelta(minutes=n)).isoformat(),
            "entrypoint": "cli",
            "message": {"content": [{"type": "text", "text": text}]},
        }
        for n, (who, text) in enumerate(lines)
    ]
    entries[-1]["message"]["content"][0]["type"] = block
    (home / f"{SESSION}.jsonl").write_text("\n".join(json.dumps(entry) for entry in entries))


def test_the_tail_is_the_agents_last_messages_and_who_spoke_last(tmp_path: Path) -> None:
    _transcript(tmp_path=tmp_path, lines=[("assistant", "a"), ("assistant", "b"), ("assistant", "c")])
    tail = session_tail(session_id=SESSION)
    assert tail is not None and tail.messages == ("b", "c") and tail.is_last_word
    _transcript(tmp_path=tmp_path, lines=[("assistant", "a"), ("user", "one more thing")])
    tail = session_tail(session_id=SESSION)
    assert tail is not None and not tail.is_last_word
    _transcript(tmp_path=tmp_path, lines=[("assistant", "a"), ("assistant", "ls")], block="tool_use")
    tail = session_tail(session_id=SESSION)
    assert tail is not None and tail.messages == ("a",) and not tail.is_last_word


@pytest.mark.parametrize(
    ("record", "text"),
    [
        ("subagents/agent-1.jsonl", "PRIVILEGED & CONFIDENTIAL"),
        ("tool-results/memo.txt", "Title\nATTORNEY-CLIENT\nPRIVILEGED\nmemo"),
        ("tool-results/memo.pdf", "%PDF"),
    ],
)
def test_a_stamp_in_what_the_session_read_keeps_it_unread(
    tmp_path: Path, record: str, text: str
) -> None:
    lines = [("user", "Title\nATTORNEY-CLIENT\nPRIVILEGED\nmemo"), ("assistant", "ok")]
    _transcript(tmp_path=tmp_path, lines=lines[::-1], block="tool_result")
    assert session_tail(session_id=SESSION) is None
    _transcript(tmp_path=tmp_path, lines=[("assistant", "ok")])
    assert session_tail(session_id=SESSION) is not None
    beside = tmp_path / "transcripts" / "-Users-x-dev" / SESSION / record
    beside.parent.mkdir(parents=True)
    beside.write_text("nothing special")
    assert (session_tail(session_id=SESSION) is None) == (beside.suffix == ".pdf")
    beside.write_text(text)
    assert session_tail(session_id=SESSION) is None


@pytest.mark.parametrize("separators", [(",", ":"), (", ", ": "), (" , ", " : ")])
def test_a_document_in_the_transcript_keeps_it_unread_however_it_is_spaced(
    tmp_path: Path, separators: tuple[str, str]
) -> None:
    _transcript(tmp_path=tmp_path, lines=[("user", "memo"), ("assistant", "It says yes.")])
    path = tmp_path / "transcripts" / "-Users-x-dev" / f"{SESSION}.jsonl"
    first, last = (json.loads(line) for line in path.read_text().splitlines())
    assert session_tail(session_id=SESSION) is not None
    first["message"]["content"].append({"type": "document", "source": {"data": "JVBERi0="}})
    path.write_text("\n".join(json.dumps(entry, separators=separators) for entry in (first, last)))
    assert session_tail(session_id=SESSION) is None


@pytest.mark.parametrize(
    ("record", "is_read"),
    [
        ('{"type": "document", "count": 0}', True),
        ('{"a": 1}\n{"type": "document", "count": 0}\n', True),
        ('{\n  "type":\n  "document",\n  "source": {"data": "x"}\n}', False),
        ('{"a": 1}\n{"b": [{"source": {"data": "x"}, "type": "document"}]}\n', False),
        ('{"type": "document", "cut', False),
    ],
)
def test_data_labelled_a_document_is_read_and_a_document_or_a_cut_record_is_not(
    tmp_path: Path, record: str, is_read: bool
) -> None:
    _transcript(tmp_path=tmp_path, lines=[("assistant", "ok")])
    beside = tmp_path / "transcripts" / "-Users-x-dev" / SESSION / "tool-results" / "out.txt"
    beside.parent.mkdir(parents=True)
    beside.write_text(record)
    assert (session_tail(session_id=SESSION) is not None) == is_read


def test_a_folder_that_cannot_be_listed_keeps_the_session_unread(tmp_path: Path) -> None:
    _transcript(tmp_path=tmp_path, lines=[("assistant", "ok")])
    beside = tmp_path / "transcripts" / "-Users-x-dev" / SESSION / "tool-results"
    beside.mkdir(parents=True)
    beside.chmod(0)
    try:
        assert session_tail(session_id=SESSION) is None
    finally:
        beside.chmod(0o755)


def test_a_cut_line_or_a_tool_call_after_the_words_means_they_are_not_the_last(
    tmp_path: Path,
) -> None:
    _transcript(tmp_path=tmp_path, lines=[("assistant", "a")])
    path = tmp_path / "transcripts" / "-Users-x-dev" / f"{SESSION}.jsonl"
    whole = path.read_text()
    path.write_text(whole + "\n")
    tail = session_tail(session_id=SESSION)
    assert tail is not None and tail.is_last_word
    path.write_text(whole + '\n{"type": "user", "mess')
    tail = session_tail(session_id=SESSION)
    assert tail is not None and not tail.is_last_word
    entry = json.loads(whole)
    entry["message"]["content"].append({"type": "tool_use", "name": "Bash"})
    path.write_text(json.dumps(entry))
    tail = session_tail(session_id=SESSION)
    assert tail is not None and not tail.is_last_word


def test_a_session_that_cannot_be_read_to_its_end_has_no_tail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from spine.tasksweep import transcripts

    _transcript(tmp_path=tmp_path, lines=[("assistant", "a"), ("assistant", "b")])

    def broken(*, path: Path):
        yield path.read_text().splitlines()[0]
        raise OSError("disk went away")

    monkeypatch.setattr(transcripts, "_unstamped_lines", broken)
    assert session_tail(session_id=SESSION) is None


def test_a_stamped_or_excluded_session_is_never_read(tmp_path: Path) -> None:
    _transcript(
        tmp_path=tmp_path, lines=[("user", "PRIVILEGED & CONFIDENTIAL memo"), ("assistant", "ok")]
    )
    assert session_tail(session_id=SESSION) is None
    (tmp_path / "transcripts" / "-Users-x-dev" / f"{SESSION}.jsonl").unlink()
    _transcript(tmp_path=tmp_path, lines=[("assistant", "a")], folder="-private-tmp-x")
    assert session_tail(session_id=SESSION) is None
    assert session_tail(session_id="../x") is None and session_tail(session_id="") is None


# ---- filling and closing ----------------------------------------------------------------------


class FakeWriter:
    def __init__(self, note: Note | None = None) -> None:
        self.note = note
        self.asked: list[tuple[str, bool]] = []

    def write(self, *, task: Task, tail: SessionTail | None, choices: object) -> Note:
        self.asked.append((task.task_id, tail is not None))
        if self.note is None:
            raise ModelUnavailableError("offline")
        return self.note


def _store(*, tasks: list[Task]) -> TaskStore:
    from spine.paths import tasks_dir
    from spine.task.model import render_task

    tasks_dir().mkdir(parents=True, exist_ok=True)
    for task in tasks:
        (tasks_dir() / f"{task.task_id}.md").write_text(render_task(task=task))
    return TaskStore()


def _fill(
    *,
    store: TaskStore,
    writer: FakeWriter,
    is_sender: bool = True,
    is_near: bool = True,
    selection: Selection | None = None,
) -> FillReport:
    return fill_notes(
        store=store,
        selection=selection or _selection(tasks=list(store.all())),
        machine="box",
        is_sender=is_sender,
        is_message_near=is_near,
        choices=CHOICES,
        writer=writer,
        now=NOW,
    )


def _stopped(**fields: str) -> Task:
    return _task(
        task_id="T1", step="working", hours_ago=30, go_by=GO_BY, owner=f"box:{SESSION}", **fields
    )


FINISHED = Note(where="Pages are live.", state="finished", evidence=FINISHED_SENTENCE)


def test_a_stopped_task_its_session_finished_is_closed_with_what_it_delivered(tmp_path: Path) -> None:
    _transcript(tmp_path=tmp_path, lines=[("assistant", FINISHED_SENTENCE)])
    store = _store(tasks=[_stopped()])
    closed = _fill(store=store, writer=FakeWriter(note=FINISHED)).closed
    task = store.get(task_id="T1")
    assert closed == ("T1",) and task is not None and task.step == "done"
    assert task.section(name=TASK_SECTION_RESULT).strip() == "Pages are live."
    held = all_notes(updated_at={"T1": task.updated_at})
    assert held["T1"].where == "Pages are live."


@pytest.mark.parametrize(
    "task",
    [
        _stopped(pr="123"),
        _stopped().with_section(
            name=TASK_SECTION_NEEDS_YOU, text="- [ ] Which? ¦ id: b1a2b3c4d ¦ required"
        ),
        _task(task_id="T1", step="working", hours_ago=2, owner=f"box:{SESSION}"),
        _stopped().with_section(name=TASK_SECTION_MISSING, text="Audit logs."),
    ],
    ids=["open pull request", "required question", "still moving", "missing work"],
)
def test_a_task_with_something_open_is_not_closed(tmp_path: Path, task: Task) -> None:
    _transcript(tmp_path=tmp_path, lines=[("assistant", FINISHED_SENTENCE)])
    store = _store(tasks=[task])
    closed = _fill(store=store, writer=FakeWriter(note=FINISHED)).closed
    kept = store.get(task_id="T1")
    assert closed == () and kept is not None and kept.step == "working"


@pytest.mark.parametrize(
    "evidence",
    [
        "The wiki is done.",
        "T12 is done.",
        "T_1 is done.",
        "T2 is done.",
        "T1 needs an audit. T2 is done.",
        "",
    ],
)
def test_a_finish_whose_words_do_not_name_the_task_does_not_close_it(
    tmp_path: Path, evidence: str
) -> None:
    said = f"The wiki is done. T12 is done. `T_1` is done. T1 needs an audit. T2 is done. {FINISHED_SENTENCE}"
    _transcript(tmp_path=tmp_path, lines=[("assistant", said)])
    store = _store(tasks=[_stopped()])
    writer = FakeWriter(note=replace(FINISHED, evidence=evidence))
    assert _fill(store=store, writer=writer).closed == ()
    assert load_notes(path=notes_path(machine="box"))["T1"].state == "finished"


def test_a_task_that_changed_while_its_note_was_written_is_not_closed(tmp_path: Path) -> None:
    _transcript(tmp_path=tmp_path, lines=[("assistant", FINISHED_SENTENCE)])
    store = _store(tasks=[_stopped()])

    class EditingWriter(FakeWriter):
        def write(self, *, task: Task, tail: SessionTail | None, choices: object) -> Note:
            store.update(task_id="T1", priority="high")
            return super().write(task=task, tail=tail, choices=choices)

    closed = _fill(store=store, writer=EditingWriter(note=FINISHED)).closed
    kept = store.get(task_id="T1")
    assert closed == () and kept is not None and kept.step == "working"


def test_a_pull_request_recorded_after_the_board_was_read_keeps_the_task_open(tmp_path: Path) -> None:
    _transcript(tmp_path=tmp_path, lines=[("assistant", FINISHED_SENTENCE)])
    store = _store(tasks=[_stopped()])
    selection = _selection(tasks=list(store.all()))
    store.update(task_id="T1", pr="123")
    closed = _fill(store=store, writer=FakeWriter(note=FINISHED), selection=selection).closed
    kept = store.get(task_id="T1")
    assert closed == () and kept is not None and kept.step == "working"


@pytest.mark.parametrize("after", [[("user", "one more thing")], None], ids=["resumed", "unreadable"])
def test_a_finish_on_file_does_not_close_once_its_session_moved_or_is_gone(
    tmp_path: Path, after: list[tuple[str, str]] | None
) -> None:
    said = [("assistant", FINISHED_SENTENCE)]
    _transcript(tmp_path=tmp_path, lines=said)
    task = _stopped()
    tail = session_tail(session_id=SESSION)
    assert tail is not None
    on_file = replace(
        FINISHED, task_updated_at=task.updated_at, session_said_at=tail.said_at.isoformat()
    )
    save_notes(path=notes_path(machine="box"), notes={"T1": on_file})
    if after is None:
        (tmp_path / "transcripts" / "-Users-x-dev" / f"{SESSION}.jsonl").unlink()
    else:
        _transcript(tmp_path=tmp_path, lines=[*said, *after])
    store = _store(tasks=[task])
    assert _fill(store=store, writer=FakeWriter()).closed == ()
    assert load_notes(path=notes_path(machine="box")) == {}


def test_a_session_someone_is_in_or_that_owns_two_tasks_closes_neither(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from spine.notify import close

    _transcript(tmp_path=tmp_path, lines=[("assistant", FINISHED_SENTENCE)])
    other = _task(task_id="T2", step="working", hours_ago=30, go_by=GO_BY, owner=f"box:{SESSION}")
    store = _store(tasks=[_stopped(), other])
    assert _fill(store=store, writer=FakeWriter(note=FINISHED)).closed == ()
    store.update(task_id="T2", owner="")
    monkeypatch.setattr(close, "known_live_sessions", lambda *, now: frozenset({SESSION}))
    assert _fill(store=store, writer=FakeWriter(note=FINISHED)).closed == ()

    def unknown(*, now: datetime) -> frozenset[str]:
        raise OSError("session store is locked")

    monkeypatch.setattr(close, "known_live_sessions", unknown)
    report = _fill(store=store, writer=FakeWriter(note=FINISHED))
    assert report.closed == () and "session store is locked" in report.problems[0]
    monkeypatch.setattr(close, "known_live_sessions", lambda *, now: frozenset())
    assert _fill(store=store, writer=FakeWriter(note=FINISHED)).closed == ("T1",)


def test_a_task_that_cannot_be_edited_is_reported_and_the_rest_go_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from spine.task.model import TaskParseError

    _transcript(tmp_path=tmp_path, lines=[("assistant", FINISHED_SENTENCE)])
    store = _store(tasks=[_stopped()])

    def broken(**_: object) -> Task:
        raise TaskParseError(source="T1.md", line_number=None, problem="no front matter")

    monkeypatch.setattr(store, "edit", broken)
    report = _fill(store=store, writer=FakeWriter(note=FINISHED))
    assert report.closed == () and report.problems[0].startswith("T1 not closed: ")
    assert report.is_written


def test_a_note_is_written_once_until_the_task_or_its_session_moves(tmp_path: Path) -> None:
    _transcript(tmp_path=tmp_path, lines=[("assistant", "half way")])
    store, writer = _store(tasks=[_stopped()]), FakeWriter(note=Note(where="Half way."))
    _fill(store=store, writer=writer)
    _fill(store=store, writer=writer)
    assert writer.asked == [("T1", True)]
    _transcript(tmp_path=tmp_path, lines=[("assistant", "half way"), ("assistant", "further")])
    _fill(store=store, writer=writer)
    assert len(writer.asked) == 2


def test_a_note_whose_session_moved_is_gone_even_when_the_next_one_fails(tmp_path: Path) -> None:
    _transcript(tmp_path=tmp_path, lines=[("assistant", "Which store?")])
    store = _store(tasks=[_stopped()])
    asks = Note(where="Half way.", state="needs_answer", question="Which store?")
    _fill(store=store, writer=FakeWriter(note=asks))
    assert "T1" in load_notes(path=notes_path(machine="box"))
    _transcript(tmp_path=tmp_path, lines=[("assistant", "Which store?"), ("assistant", "Using files.")])
    _fill(store=store, writer=FakeWriter())
    assert load_notes(path=notes_path(machine="box")) == {}


def test_a_note_that_holds_is_kept_past_the_number_shown() -> None:
    tasks = [_task(task_id=f"T{n}", step="working") for n in range(1, 8)]
    held = {
        task.task_id: Note(where="Half.", task_updated_at=task.updated_at) for task in tasks
    }
    save_notes(path=notes_path(machine="box"), notes=held)
    writer = FakeWriter(note=Note(where="New."))
    _fill(store=_store(tasks=tasks), writer=writer)
    assert writer.asked == [] and load_notes(path=notes_path(machine="box")) == held


def test_a_note_past_the_number_shown_is_gone_once_its_session_moved(tmp_path: Path) -> None:
    _transcript(tmp_path=tmp_path, lines=[("assistant", "half way")])
    tasks = [_task(task_id=f"T{n}", step="working", hours_ago=n) for n in range(1, 7)]
    tasks[-1] = tasks[-1].with_fields(
        fields={"owner": f"box:{SESSION}", "updated_at": tasks[-1].updated_at}
    )
    tail = session_tail(session_id=SESSION)
    assert tail is not None
    old = Note(
        where="Old.", task_updated_at=tasks[-1].updated_at, session_said_at=tail.said_at.isoformat()
    )
    store, path = _store(tasks=tasks), notes_path(machine="box")
    save_notes(path=path, notes={"T6": old})
    _fill(store=store, writer=FakeWriter())
    assert load_notes(path=path) == {"T6": old}
    _transcript(tmp_path=tmp_path, lines=[("assistant", "half way"), ("assistant", "further")])
    writer = FakeWriter()
    _fill(store=store, writer=writer)
    assert load_notes(path=path) == {} and "T6" not in [task_id for task_id, _ in writer.asked]


def test_only_the_sender_describes_another_machines_task_and_only_without_a_note() -> None:
    task = _task(task_id="T1", step="working", hours_ago=30, go_by=GO_BY, owner="laptop:s9")
    store = _store(tasks=[task])
    other = FakeWriter(note=Note(where="Going."))
    _fill(store=store, writer=other, is_sender=False)
    assert other.asked == []
    known = Note(where="Known.", task_updated_at=task.updated_at, session_said_at="x")
    save_notes(path=notes_path(machine="laptop"), notes={"T1": known})
    _fill(store=store, writer=other)
    assert other.asked == []
    notes_path(machine="laptop").unlink()
    _fill(store=store, writer=other)
    assert other.asked == [("T1", False)]


def test_until_the_message_is_near_only_stopped_tasks_are_read() -> None:
    store = _store(tasks=[_stopped(), _task(task_id="T2", step="working")])
    writer = FakeWriter(note=Note(where="Going."))
    _fill(store=store, writer=writer, is_near=False)
    assert [task_id for task_id, _ in writer.asked] == ["T1"]


def test_a_model_failure_leaves_no_note_and_changes_nothing() -> None:
    store = _store(tasks=[_stopped()])
    assert _fill(store=store, writer=FakeWriter()) == FillReport()
    assert load_notes(path=notes_path(machine="box")) == {}


def test_a_note_for_an_older_state_of_the_task_does_not_hold() -> None:
    save_notes(path=notes_path(machine="box"), notes={"T1": Note(where="Old.", task_updated_at="a")})
    assert all_notes(updated_at={"T1": "b"}) == {}
    assert all_notes(updated_at={"T1": "a"})["T1"].where == "Old."


# ---- sending ----------------------------------------------------------------------------------


class FakeSender:
    def __init__(self, failure: str | None = None) -> None:
        self.sent: list[str] = []
        self.failure = failure

    def __call__(self, text: str) -> str | None:
        self.sent.append(text)
        return self.failure


def _send(*, state: Path, sender: FakeSender, text: str = "hello", now: datetime = NOW, hour: int = 9):
    return run_notify(
        compose=lambda: text, now=now, sender=sender, state_path=state, digest_hour=hour
    )


def test_one_message_a_day_from_its_hour(tmp_path: Path) -> None:
    state, sender = tmp_path / "_notify.json", FakeSender()
    _send(state=state, sender=sender, hour=13)
    assert sender.sent == []
    _send(state=state, sender=sender)
    _send(state=state, sender=sender, now=NOW + timedelta(hours=3))
    assert sender.sent == ["hello"]
    _send(state=state, sender=sender, now=NOW + timedelta(days=1))
    assert len(sender.sent) == 2


def test_a_failed_send_is_recorded_and_tried_again_next_pass(tmp_path: Path) -> None:
    state = tmp_path / "_notify.json"
    assert _send(state=state, sender=FakeSender(failure=FAILED)).failure == FAILED
    assert load_state(path=state).status()["last_error"] == FAILED
    retry = FakeSender()
    _send(state=state, sender=retry)
    assert retry.sent == ["hello"]
    assert "last_error" not in load_state(path=state).status()


def test_a_day_with_nothing_to_say_sends_nothing_and_is_settled(tmp_path: Path) -> None:
    state, sender = tmp_path / "_notify.json", FakeSender()
    _send(state=state, sender=sender, text="")
    assert sender.sent == [] and load_state(path=state).digest_day == NOW.date().isoformat()


def test_state_written_before_the_daily_message_still_reads(tmp_path: Path) -> None:
    state = tmp_path / "_notify.json"
    state.write_text(json.dumps({"reported": {"T1": "x"}, "digest_day": "2026-12-08"}))
    assert load_state(path=state).digest_day == "2026-12-08"


def test_the_message_is_near_from_two_hours_before_until_it_is_sent() -> None:
    assert is_digest_near(now=NOW, hour=14, state=NotifyState())
    assert not is_digest_near(now=NOW, hour=15, state=NotifyState())
    assert not is_digest_near(now=NOW, hour=9, state=NotifyState(digest_day="2026-12-09"))


@pytest.mark.parametrize(
    "settings",
    [
        {"enabled_on": ["some-other-machine"], "notify_command": ["true"]},
        {
            "enabled_on": ["box"],
            "notify_command": ["true"],
            "machines": {"laptop": {"enabled_on": ["laptop"]}},
        },
    ],
)
def test_a_machine_that_is_not_the_sender_does_not_send(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings: dict
) -> None:
    from spine.task import store

    monkeypatch.setattr(store, "machine_name", lambda: "laptop")
    config_dir = tmp_path / "claude-config"
    config_dir.mkdir()
    (config_dir / "task-runner.json").write_text(json.dumps(settings))
    assert notify_pass(is_dry_run=False) == [
        "notify off on this machine (not the first machine in the shared enabled_on)"
    ]


def test_a_broken_notes_pass_still_sends_the_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from spine import notify
    from spine.task import store

    monkeypatch.setattr(store, "machine_name", lambda: "box")
    config_dir = tmp_path / "claude-config"
    config_dir.mkdir()
    settings = {"enabled_on": ["box"], "notify_command": ["true"], "digest_hour": 0}
    (config_dir / "task-runner.json").write_text(json.dumps(settings))
    _store(tasks=[_task(task_id="T1", step="needs_you")])

    def broken(**_: object) -> FillReport:
        raise RuntimeError("no disk")

    monkeypatch.setattr(notify, "refresh_notes", broken)
    problem, message = notify_pass(is_dry_run=False)
    assert problem == "notes failed: no disk" and "(T1)" in message


def test_a_dry_run_prints_the_message_and_writes_nothing(tmp_path: Path) -> None:
    _store(tasks=[_task(task_id="T1", step="needs_you", hours_ago=1)])
    (text,) = notify_pass(is_dry_run=True)
    assert "(T1)" in text
    assert sorted(path.name for path in (tmp_path / "tasks").iterdir()) == ["T1.md"]
