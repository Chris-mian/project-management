"""The task board: grouping, the terminal layout, `--json`, and the dashboard routes."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pytest

from spine.cli import main
from spine.serve.api import (
    ERROR_FIELD,
    task_add_payload,
    task_go_payload,
    task_say_payload,
    task_state_payload,
    tasks_payload,
    todos_payload,
)
from spine.serve.page import render_page
from spine.serve.server import PortInUseError, build_server
from spine.task.messages import add_message, mark_read
from spine.task.model import Task, new_task, parse_task, render_task
from spine.task.store import TaskStore
from spine.taskboard import build_board, render_board
from spine.taskboard.board import (
    about_line,
    build_row,
    card_part,
    card_questions,
    group_key,
    problem_text,
    status_clause,
)

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone(timedelta(hours=-8)))
LOOPBACK = "127.0.0.1"
EPHEMERAL_PORT = 0
CARD_WITH_CHECKLIST = "Goal: x\nDone means:\n- [x] reads the store\n- [ ] prints the board\n"
CARD_WITH_OTHER_CHECKBOXES = (
    "### Plan\n- [x] read the store\n- [ ] draw the rows\n"
    + "### Done means\n- [ ] prints the board\n"
    + "Need from you:\n- [ ] which machine\n"
)


@pytest.fixture(autouse=True)
def isolated_task_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    tasks_dir = tmp_path / "tasks"
    monkeypatch.setenv("SPINE_HOME", str(tmp_path / "spine-home"))
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tasks_dir))
    monkeypatch.setenv("SPINE_CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    monkeypatch.delenv("SPINE_TASK_PREFIX", raising=False)
    return tasks_dir


def _stamp(*, hours_ago: float) -> str:
    return (NOW - timedelta(hours=hours_ago)).isoformat(timespec="seconds")


def _task(
    *,
    task_id: str,
    step: str,
    hours_ago: float = 1,
    card: str = "",
    feedback: str = "",
    **fields: str,
) -> Task:
    task = new_task(task_id=task_id, title=f"Task {task_id}", request="r", source="t")
    task = task.with_fields(
        fields={"step": step, "updated_at": _stamp(hours_ago=hours_ago), **fields}
    )
    if card:
        task = task.with_section(name="Card", text=card)
    if feedback:
        task = task.with_section(name="Feedback", text=feedback)
    return task


def _stored(*, task_id: str) -> Task:
    task = TaskStore().get(task_id=task_id)
    assert task is not None
    return task


def _ids(*, board, key: str) -> list[str]:
    return [row.task_id for row in board.group(key=key).rows]


# ---- grouping --------------------------------------------------------------------------------


def test_tasks_land_in_the_six_groups_in_order() -> None:
    tasks = [
        _task(task_id="T1", step="needs_you"),
        _task(task_id="T2", step="card_ready"),
        _task(task_id="T3", step="working"),
        _task(task_id="T4", step="go"),
        _task(task_id="T5", step="in_review"),
        _task(task_id="T6", step="suggested"),
        _task(task_id="T7", step="saved"),
        _task(task_id="T8", step="done", hours_ago=30),
        _task(task_id="T9", step="done", hours_ago=24 * 8),
        _task(task_id="T10", step="dropped"),
    ]
    board = build_board(tasks=tasks, now=NOW)
    assert [group.label for group in board.groups] == [
        "Needs you",
        "Working",
        "In review",
        "Did you mean these?",
        "Not started",
        "Done this week",
    ]
    assert _ids(board=board, key="needs_you") == ["T1", "T2"]
    assert _ids(board=board, key="working") == ["T3", "T4"]
    assert _ids(board=board, key="in_review") == ["T5"]
    assert _ids(board=board, key="suggested") == ["T6"]
    assert _ids(board=board, key="not_started") == ["T7"]
    assert _ids(board=board, key="done_this_week") == ["T8"]
    assert board.needs_you_count == 2


def test_a_finished_run_with_an_unpushed_commit_says_so_on_the_row(tmp_path: Path) -> None:
    held = tmp_path / "spine-home" / "taskrun" / "T1" / "held-pull-request.json"
    held.parent.mkdir(parents=True)
    held.write_text(json.dumps({"title": "Move it", "tip": "ecbce5b2f5cb" + "0" * 28}))
    task = _task(task_id="T1", step="needs_you").with_section(
        name="Needs you", text="- [ ] Which table?"
    )
    row = build_board(tasks=[task], now=NOW).group(key="needs_you").rows[0]
    assert row.held_commit == "ecbce5b2f5cb" and row.as_dict()["held_commit"] == "ecbce5b2f5cb"
    assert row.status == "finished, waiting for Push, 1 question inside"
    closed = build_board(tasks=[_task(task_id="T1", step="done")], now=NOW)
    assert closed.group(key="done_this_week").rows[0].held_commit == ""


def test_an_open_question_on_a_working_task_puts_it_under_needs_you() -> None:
    task = _task(task_id="T1", step="working").with_section(
        name="Needs you", text="- [ ] Which table?\n- [x] Which repo? — answer: spine"
    )
    board = build_board(tasks=[task], now=NOW)
    row = board.group(key="needs_you").rows[0]
    assert row.status == "1 open question: Which table?"
    assert row.questions == ("Which table?",)


def test_a_card_ready_task_says_go() -> None:
    board = build_board(tasks=[_task(task_id="T1", step="card_ready")], now=NOW)
    assert board.group(key="needs_you").rows[0].status == "card ready, say go"


def test_a_working_row_counts_done_means_and_shows_the_result() -> None:
    task = _task(task_id="T1", step="working", card=CARD_WITH_CHECKLIST).with_section(
        name="Result so far", text="store reads fine"
    )
    row = build_board(tasks=[task], now=NOW).group(key="working").rows[0]
    assert row.status == "1 of 2 done · store reads fine"
    assert row.missing == "- prints the board"


def test_only_the_done_means_lines_count_as_done_means() -> None:
    task = _task(task_id="T1", step="working", card=CARD_WITH_OTHER_CHECKBOXES)
    row = build_board(tasks=[task], now=NOW).group(key="working").rows[0]
    assert row.status == "0 of 1 done"
    assert row.missing == "- prints the board"


def test_a_written_missing_section_beats_the_unticked_lines() -> None:
    task = _task(task_id="T1", step="working", card=CARD_WITH_CHECKLIST).with_section(
        name="Missing", text="the terminal width"
    )
    row = build_board(tasks=[task], now=NOW).group(key="working").rows[0]
    assert row.missing == "the terminal width"


def test_an_unknown_step_lands_in_not_started() -> None:
    known = _task(task_id="T1", step="saved")
    text = render_task(task=known).replace("step: saved", "step: frobnicated", 1)
    task = parse_task(text=text)
    assert task.step == "frobnicated"
    assert group_key(task=task, now=NOW) == "not_started"
    row = build_board(tasks=[task], now=NOW).group(key="not_started").rows[0]
    assert row.status.startswith("unknown step")


def test_a_saved_task_with_a_card_waits_on_you_until_go() -> None:
    with_card = _task(task_id="T1", step="saved", card="Understood: x")
    without_card = _task(task_id="T2", step="saved")
    assert group_key(task=with_card, now=NOW) == "needs_you"
    assert group_key(task=without_card, now=NOW) == "not_started"
    row = build_board(tasks=[with_card], now=NOW).group(key="needs_you").rows[0]
    assert row.status == "card on file, say go"


def test_silence_past_a_day_marks_active_tasks_stale_only() -> None:
    tasks = [
        _task(task_id="T1", step="working", hours_ago=25),
        _task(task_id="T2", step="working", hours_ago=2),
        _task(task_id="T3", step="saved", hours_ago=24 * 5),
    ]
    board = build_board(tasks=tasks, now=NOW)
    working = {row.task_id: row for row in board.group(key="working").rows}
    assert working["T1"].stale is True
    assert working["T1"].age == "25 h ago"
    assert working["T2"].stale is False
    assert board.group(key="not_started").rows[0].stale is False


def test_machine_comes_from_the_owner_and_a_pr_url_becomes_a_link() -> None:
    task = _task(
        task_id="T1",
        step="in_review",
        owner="devbox:abc-123",
        pr="https://github.com/o/r/pull/7",
    )
    row = build_board(tasks=[task], now=NOW).group(key="in_review").rows[0]
    assert row.machine == "devbox"
    assert row.links == (("pull request", "https://github.com/o/r/pull/7"),)
    assert row.status == "pull request open, waiting on your review"


# ---- metrics ---------------------------------------------------------------------------------


def test_a_row_carries_what_was_typed_and_when_and_where() -> None:
    task = _task(
        task_id="T6",
        step="suggested",
        said_at="2026-12-07T17:12:05-05:00",
        said_in="/home/someone/dev/widgets",
    ).with_section(name="Request", text="make sure old\nitems cannot enter")
    board = build_board(tasks=[task], now=NOW)
    row = board.group(key="suggested").rows[0].as_dict()
    assert row["request"] == "make sure old\nitems cannot enter"
    assert row["said_at"] == "2026-12-07T17:12:05-05:00"
    assert row["said_in"] == "/home/someone/dev/widgets"


def test_a_suggestion_shows_the_sentence_under_its_title_in_the_terminal() -> None:
    suggested = _task(task_id="T6", step="suggested").with_section(
        name="Request", text="make sure old\nitems cannot enter"
    )
    saved = _task(task_id="T7", step="saved")
    lines = render_board(board=build_board(tasks=[suggested, saved], now=NOW), show_all=True)
    assert '       you said: "make sure old items cannot enter"' in lines.splitlines()
    assert lines.count("you said:") == 1


def test_the_page_shows_what_was_typed_under_a_suggestion() -> None:
    page = render_page()
    assert "(t.card?taskFold:taskSection)(taskSaidLabel(t),t.request)" in page
    assert "startsOpen=t.step==='suggested'" in page


def test_feedback_share_counts_accepted_cards_per_kind() -> None:
    tasks = [
        _task(task_id="T1", step="working", card="c", kind="code"),
        _task(task_id="T2", step="done", card="c", kind="code", feedback="- t general: no"),
        _task(task_id="T3", step="saved", card="c", kind="code"),
        _task(task_id="T4", step="card_ready", card="c", kind="data", go_by="hook 2026-12-09"),
        _task(task_id="T5", step="working", kind="data"),
    ]
    board = build_board(tasks=tasks, now=NOW)
    by_kind = {entry.kind: entry.as_dict() for entry in board.feedback_by_kind}
    assert by_kind == {
        "code": {"kind": "code", "accepted": 2, "unchanged": 1, "share": 0.5},
        "data": {"kind": "data", "accepted": 1, "unchanged": 1, "share": 1.0},
    }


def test_tiny_and_waived_tasks_are_counted() -> None:
    tasks = [
        _task(task_id="T1", step="working", size="tiny"),
        _task(task_id="T2", step="done", size="tiny", hours_ago=24 * 30),
        _task(task_id="T3", step="working", waived="no card 2026-12-09T10:00:00-08:00"),
    ]
    board = build_board(tasks=tasks, now=NOW)
    assert (board.tiny_count, board.waived_count, board.total_count) == (2, 1, 3)


# ---- terminal --------------------------------------------------------------------------------


def test_the_terminal_layout_matches_the_product_doc() -> None:
    tasks = [
        _task(task_id="T38", step="needs_you", goal="sharing-v2", ticket="ABC-212"),
        _task(
            task_id="T36", step="working", hours_ago=30, owner="devbox:s1", card=CARD_WITH_CHECKLIST
        ),
        _task(task_id="T40", step="saved"),
    ]
    text = render_board(board=build_board(tasks=tasks, now=NOW))
    lines = text.splitlines()
    assert lines[0] == "NEEDS YOU (1)"
    assert lines[1].startswith("T38    Task T38")
    assert "sharing-v2" in lines[1] and "ABC-212" in lines[1]
    working = next(line for line in lines if line.startswith("T36"))
    assert "no goal yet" in working and "none" in working
    assert working.endswith("1 of 2 done · devbox · updated 30 h ago · STALE")
    assert "DID YOU MEAN THESE? (0)   NOT STARTED (1)   DONE THIS WEEK (0)" in lines
    assert not any(line.startswith("T40") for line in lines)
    assert "Tiny: 0   No card: 0   Tasks on file: 3" in lines


def test_show_all_lists_folded_groups_row_by_row() -> None:
    board = build_board(tasks=[_task(task_id="T40", step="saved")], now=NOW)
    lines = render_board(board=board, show_all=True).splitlines()
    assert any(line.startswith("T40") for line in lines)
    assert "NOT STARTED (1)" in lines
    assert not any("DID YOU MEAN THESE? (0)   NOT STARTED (1)" in line for line in lines)


def test_cli_prints_the_board_and_json_matches_the_api(
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = TaskStore()
    store.add(title="Writer stalls", request="r", source="later")
    store.add(title="Shadow report", request="r", source="sweep", step="suggested")

    assert main(["taskboard"]) == 0
    printed = capsys.readouterr().out
    assert "NEEDS YOU (0)" in printed and "NOT STARTED (1)" in printed

    assert main(["taskboard", "--json", "--all"]) == 0
    emitted = json.loads(capsys.readouterr().out)
    from_api = json.loads(json.dumps(tasks_payload()))
    assert emitted == from_api
    suggested = next(group for group in emitted["groups"] if group["key"] == "suggested")
    assert [task["id"] for task in suggested["tasks"]] == ["T2"]
    assert suggested["tasks"][0]["status"] == "suggested from sweep, keep or discard"


# ---- dashboard payloads ----------------------------------------------------------------------


def test_go_from_the_dashboard_records_the_go_and_moves_the_step() -> None:
    TaskStore().add(title="Big thing", request="r", source="later")
    shown = TaskStore().update(task_id="T1", step="card_ready")
    payload = task_go_payload(task_id="T1", updated_at=shown.updated_at, card_mark=shown.card_mark)
    assert payload == {"ok": True, "task_id": "T1", "step": "go"}
    task = _stored(task_id="T1")
    assert task.go_by.startswith("dashboard ")
    assert "go from dashboard" in task.section(name="Log")


def test_go_is_refused_for_a_card_that_synced_in_under_the_time_shown() -> None:
    store = TaskStore()
    store.add(title="Big thing", request="r", source="later")
    shown = store.set_section(task_id="T1", section="Card", text="Goal: staging")
    path = store.path_for(task_id="T1")
    text = path.read_text(encoding="utf-8").replace("Goal: staging", "Goal: production")
    path.write_text(text, encoding="utf-8")
    assert _stored(task_id="T1").updated_at == shown.updated_at
    for mark in (shown.card_mark, ""):
        payload = task_go_payload(task_id="T1", updated_at=shown.updated_at, card_mark=mark)
        assert payload == {ERROR_FIELD: "T1: the card changed, reload"}
    assert _stored(task_id="T1").go_by == ""


def test_go_is_refused_when_the_card_changed_after_the_page_loaded() -> None:
    TaskStore().add(title="Big thing", request="r", source="later")
    TaskStore().update(task_id="T1", step="card_ready")
    seen = (datetime.now().astimezone() - timedelta(minutes=5)).isoformat(timespec="seconds")
    mark = _stored(task_id="T1").card_mark
    payload = task_go_payload(task_id="T1", updated_at=seen, card_mark=mark)
    assert payload == {ERROR_FIELD: "T1: the card changed, reload"}
    assert ERROR_FIELD in task_go_payload(task_id="T1", updated_at="", card_mark=mark)
    task = _stored(task_id="T1")
    assert (task.step, task.go_by) == ("card_ready", "")


def test_keep_and_discard_only_apply_to_suggestions() -> None:
    store = TaskStore()
    store.add(title="Maybe", request="r", source="sweep", step="suggested")
    store.add(title="Saved", request="r", source="later")
    assert task_state_payload(task_id="T1", action="keep")["step"] == "saved"
    assert ERROR_FIELD in task_state_payload(task_id="T2", action="discard")
    assert _stored(task_id="T2").step == "saved"


def test_done_and_drop_clear_the_owner() -> None:
    store = TaskStore()
    store.add(title="A", request="r", source="later")
    store.add(title="B", request="r", source="later")
    store.update(task_id="T1", step="working", owner="mac:s1")
    store.update(task_id="T2", step="working", owner="mac:s1")
    assert task_state_payload(task_id="T1", action="done")["step"] == "done"
    assert task_state_payload(task_id="T2", action="drop")["step"] == "dropped"
    assert [(_stored(task_id=i).step, _stored(task_id=i).owner) for i in ("T1", "T2")] == [
        ("done", ""),
        ("dropped", ""),
    ]


def test_reopen_moves_a_done_task_back_to_saved() -> None:
    store = TaskStore()
    store.add(title="A", request="r", source="later")
    store.update(task_id="T1", step="done")
    assert task_state_payload(task_id="T1", action="reopen")["step"] == "saved"
    assert "reopened from dashboard" in _stored(task_id="T1").section(name="Log")


def test_bad_requests_are_errors_not_crashes() -> None:
    assert ERROR_FIELD in task_add_payload(title="   ")
    assert ERROR_FIELD in task_go_payload(task_id="T404", updated_at="", card_mark="")
    assert ERROR_FIELD in task_state_payload(task_id="T404", action="done")
    assert ERROR_FIELD in task_state_payload(task_id="T1", action="incinerate")


def test_added_task_is_saved_from_the_dashboard() -> None:
    payload = task_add_payload(title="  Remix download default  ")
    assert payload["ok"] is True
    task = _stored(task_id=str(payload["task_id"]))
    assert (task.title, task.source, task.step) == ("Remix download default", "dashboard", "saved")


def test_the_menu_bar_json_carries_the_needs_you_count() -> None:
    TaskStore().add(title="Q", request="r", source="later")
    TaskStore().update(task_id="T1", step="needs_you")
    payload = todos_payload()
    assert payload["task_needs_you_count"] == 1
    assert (payload["task_board_ok"], payload["task_problem_count"]) == (True, 0)
    assert "attention_count" in payload


def test_a_broken_board_never_breaks_the_todo_view(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken_board(**_kwargs: object) -> None:
        raise RuntimeError("board is on fire")

    monkeypatch.setattr("spine.taskboard.load_board", broken_board)
    payload = todos_payload()
    assert payload["task_needs_you_count"] == 0
    assert payload["task_board_ok"] is False
    assert "attention_count" in payload


def test_an_unreadable_task_file_marks_the_count_as_partial() -> None:
    store = TaskStore()
    store.add(title="Q", request="r", source="later")
    misnamed = store.path_for(task_id="T9")
    misnamed.write_text(store.path_for(task_id="T1").read_text(encoding="utf-8"), encoding="utf-8")
    payload = todos_payload()
    assert (payload["task_board_ok"], payload["task_problem_count"]) == (False, 1)


# ---- HTTP and page ---------------------------------------------------------------------------


@pytest.fixture
def running_server():
    try:
        server = build_server(host=LOOPBACK, port=EPHEMERAL_PORT)
    except PortInUseError as problem:
        if isinstance(problem.__cause__, PermissionError):
            pytest.skip("this shell may not open a local port")
        raise
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def _url(*, server: ThreadingHTTPServer, path: str) -> str:
    host, port = server.server_address[:2]
    return f"http://{host}:{port}{path}"


def _post(*, server: ThreadingHTTPServer, path: str, fields: dict[str, str]) -> dict:
    request = Request(
        _url(server=server, path=path),
        data=urlencode(fields).encode("utf-8"),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urlopen(request) as response:
        return json.loads(response.read().decode("utf-8"))


def test_routes_add_go_and_list_tasks(running_server: ThreadingHTTPServer) -> None:
    added = _post(server=running_server, path="/api/task/add", fields={"title": "Writer"})
    assert added["ok"] is True
    with urlopen(_url(server=running_server, path="/api/tasks")) as response:
        board = json.loads(response.read().decode("utf-8"))
    not_started = next(group for group in board["groups"] if group["key"] == "not_started")
    row = not_started["tasks"][0]
    shown = {
        "id": added["task_id"],
        "updated_at": row["updated_at"],
        "card_mark": row["card_mark"],
    }
    went = _post(server=running_server, path="/api/task/go", fields=shown)
    assert went["step"] == "go"
    with urlopen(_url(server=running_server, path="/api/tasks")) as response:
        board = json.loads(response.read().decode("utf-8"))
    working = next(group for group in board["groups"] if group["key"] == "working")
    assert [task["id"] for task in working["tasks"]] == [added["task_id"]]
    state = _post(
        server=running_server,
        path="/api/task/state",
        fields={"id": added["task_id"], "action": "drop"},
    )
    assert state["step"] == "dropped"


@pytest.mark.parametrize(
    "path",
    ["/api/task/add", "/api/task/go", "/api/task/state", "/api/task/say"],
)
def test_task_writes_over_get_are_refused(running_server: ThreadingHTTPServer, path: str) -> None:
    with pytest.raises(HTTPError) as refused:
        urlopen(_url(server=running_server, path=f"{path}?id=T1&title=x&action=done"))
    assert refused.value.code == 405


def test_the_page_puts_the_tasks_card_above_the_todo_card() -> None:
    page = render_page()
    assert page.index('id="tasks-card"') < page.index('id="todos-card"')
    for needed in ("/api/tasks", "/api/task/add", "/api/task/go", "/api/task/state"):
        assert needed in page
    for label in ("'Go'", "'Keep'", "'Discard'", "'Done'", "'Drop'", "'Push'"):
        assert label in page
    assert "head.append(main)" in page, "the buttons that move a task on sit on its top line"
    assert 'id="taskform"' in page and 'id="todoform"' in page
    assert "updated_at:t.updated_at" in page


# ---- the message thread ----------------------------------------------------------------------


def test_a_row_carries_its_messages_and_unread_count() -> None:
    task = add_message(task=_task(task_id="T1", step="working"), author="you", text="one")
    task = mark_read(task=add_message(task=task, author="worker", text="reply"))
    task = add_message(task=task, author="you", text="two")
    row = build_board(tasks=[task], now=NOW).group(key="working").rows[0]
    assert [(author, text) for _, author, text in row.messages] == [
        ("you", "one"),
        ("worker", "reply"),
        ("you", "two"),
    ]
    assert row.unread_count == 1
    shown = row.as_dict()
    assert [(entry["by"], entry["text"]) for entry in shown["messages"]] == [
        ("you", "one"),
        ("worker", "reply"),
        ("you", "two"),
    ]
    assert shown["messages"][0]["at"] == row.messages[0][0]
    assert shown["unread"] == 1
    quiet = build_board(tasks=[_task(task_id="T2", step="working")], now=NOW)
    assert quiet.group(key="working").rows[0].as_dict()["messages"] == []


def test_say_writes_and_kicks_the_runner(monkeypatch: pytest.MonkeyPatch) -> None:
    kicks: list[str] = []
    monkeypatch.setattr("spine.taskrun.api.kick", lambda: kicks.append("kick"))
    added = task_add_payload(title="Widgets")
    assert added["ok"] is True and kicks == ["kick"]
    payload = task_say_payload(task_id="T1", text="  use the backend_api ")
    assert payload == {"ok": True, "task_id": "T1", "step": "saved"}
    assert "you: use the backend_api" in _stored(task_id="T1").section(name="Messages")
    assert kicks == ["kick"] * 2
    shown = TaskStore().update(task_id="T1", step="card_ready")
    went = task_go_payload(task_id="T1", updated_at=shown.updated_at, card_mark=shown.card_mark)
    assert went["step"] == "go"
    assert kicks == ["kick"] * 3
    refused = [
        task_say_payload(task_id="", text="x"),
        task_say_payload(task_id="T1", text="   "),
        task_say_payload(task_id="T404", text="x"),
        task_add_payload(title=" "),
        task_go_payload(task_id="T1", updated_at="", card_mark=""),
    ]
    assert refused[:2] == [{ERROR_FIELD: "name a task"}, {ERROR_FIELD: "type a message"}]
    assert refused[2] == {ERROR_FIELD: "no task 'T404'"}
    assert all(ERROR_FIELD in payload for payload in refused)
    assert kicks == ["kick"] * 3, "a refused write must not start the runner"


def test_route_say(running_server: ThreadingHTTPServer) -> None:
    _post(server=running_server, path="/api/task/add", fields={"title": "Widgets"})
    said = _post(server=running_server, path="/api/task/say", fields={"id": "T1", "text": "hi"})
    assert said == {"ok": True, "task_id": "T1", "step": "saved"}
    with urlopen(_url(server=running_server, path="/api/tasks")) as response:
        board = json.loads(response.read().decode("utf-8"))
    row = next(group for group in board["groups"] if group["key"] == "not_started")["tasks"][0]
    assert [(entry["by"], entry["text"]) for entry in row["messages"]] == [("you", "hi")]
    assert row["unread"] == 1
    empty = _post(server=running_server, path="/api/task/say", fields={"id": "T1", "text": ""})
    assert empty == {ERROR_FIELD: "type a message"}


def test_the_page_has_the_thread_and_the_reply_box_and_no_prepare_button() -> None:
    page = render_page()
    assert "taskFold('messages ('" in page
    assert "send more to this task: a correction, an answer, extra context" in page
    assert "taskAct('/api/task/say',{id:t.id,text:text})" in page
    assert "if(TASK_CLOSED_STEPS.includes(t.step)&&!(t.decided&&t.decided.closed))return null;" in page
    assert "taskDrafts" in page and "data-reply-for" in page
    assert "Prepare card" not in page and "/api/task/prepare" not in page
    assert "if(t.preparing)return ['Preparing card','work'];" in page


def test_a_row_says_when_its_card_is_being_written() -> None:
    task = _task(task_id="T1", step="saved")
    busy = _task(task_id="T2", step="saved").with_fields(fields={"runner_state": "preparing"})
    queued = _task(task_id="T3", step="saved").with_fields(fields={"runner_state": "queued"})
    rows = build_board(tasks=[task, busy, queued], now=NOW).group(key="not_started").rows
    shown = {row.task_id: row.as_dict()["preparing"] for row in rows}
    assert shown == {"T1": False, "T2": True, "T3": False}


@pytest.mark.parametrize("step", ["saved", "card_ready"])
def test_a_card_written_ahead_of_time_stays_under_not_started(step: str) -> None:
    task = _task(task_id="T1", step=step, card="Goal: x").with_fields(fields={"backlog": "yes"})
    assert group_key(task=task, now=NOW) == "not_started"
    assert group_key(task=task.with_fields(fields={"backlog": ""}), now=NOW) == "needs_you"


@pytest.mark.parametrize(
    ("fields", "step", "expected"),
    [
        ({"runner_state": "preparing"}, "saved", "card being prepared in the background"),
        ({"runner_state": "queued"}, "saved", "waiting for a free background slot"),
        ({"runner_state": "working"}, "working", "working in the background"),
        ({"run": "background"}, "go", "go given, waiting for the runner to pick it up"),
        ({"run": "background"}, "needs_you", "needs you, but no question asked"),
        ({}, "go", "go given, waiting for a session to pick it up"),
        ({}, "in_review", "result ready: Done to accept, or reply to send it back"),
        ({"runner_state": "working"}, "done", "done"),
    ],
)
def test_status_says_what_the_background_runner_is_doing(
    fields: dict[str, str], step: str, expected: str
) -> None:
    task = new_task(
        task_id="T1", title="Widgets", request="Widgets", source="t", step=step
    ).with_fields(fields=fields)
    assert status_clause(task=task) == expected


def test_a_reply_to_a_background_task_shows_it_was_received() -> None:
    from spine.task.messages import AUTHOR_YOU, add_message

    task = new_task(
        task_id="T1", title="Widgets", request="Widgets", source="t", step="needs_you"
    ).with_fields(fields={"run": "background"})
    task = add_message(task=task, author=AUTHOR_YOU, text="Approved V2")
    assert status_clause(task=task) == "message received, starting in the background"
    started = task.with_fields(fields={"runner_state": "working", "messages_read": "1"})
    assert status_clause(task=started) == "working in the background"


def test_a_row_carries_the_files_a_background_run_left(tmp_path: Path) -> None:
    from spine.paths import tasks_dir

    task = TaskStore().add(title="Widgets", request="Widgets", source="t")
    folder = tasks_dir() / "results" / task.task_id
    folder.mkdir(parents=True)
    (folder / "note.md").write_text("the answer", encoding="utf-8")
    (folder / "big.txt").write_text("x" * 30_000, encoding="utf-8")
    (folder / ".tool").mkdir()
    (folder / ".tool" / "bookkeeping").write_text("not a result", encoding="utf-8")
    row = build_board(tasks=[task], now=NOW).as_dict()
    files = next(group for group in row["groups"] if group["tasks"])["tasks"][0]["result_files"]
    assert [(entry["name"], entry["text"]) for entry in files] == [
        ("big.txt", ""),
        ("note.md", "the answer"),
    ]
    assert files[0]["path"].endswith("results/T1/big.txt")


def test_the_checklist_is_read_from_success_criteria_on_new_cards() -> None:
    from spine.taskboard.board import checklist

    card = (
        "Problem: the board is hard to read.\n"
        + "Goal: one view at a time.\n"
        + "How: rebuild the page.\n"
        + "Success criteria:\n"
        + "- [x] the page has a left rail\n"
        + "- [ ] tests pass\n"
        + "Open questions: none.\n"
    )
    assert checklist(card=card) == ((True, "the page has a left rail"), (False, "tests pass"))


def test_needs_you_without_a_question_says_so_and_shows_what_is_missing() -> None:
    task = _task(task_id="T1", step="needs_you").with_section(
        name="Missing", text="prod row count\nthen the re-key command"
    )
    assert status_clause(task=task) == "needs you, but no question asked · prod row count"


@pytest.mark.parametrize(
    ("card", "asked", "expected"),
    [
        (
            "Problem: rows hide.\nGoal: one id spelling for every row.\nHow: x",
            "r",
            "one id spelling for every row.",
        ),
        ("**Goal:** bold goal\n", "r", "bold goal"),
        ("Problem: no goal line", "Fix the widget\nmore words", "Fix the widget"),
        ("", "Just the request", "Just the request"),
    ],
)
def test_about_line_is_the_card_goal_else_the_request(card: str, asked: str, expected: str) -> None:
    task = new_task(task_id="T1", title="t", request=asked, source="t").with_section(
        name="Card", text=card
    )
    assert about_line(task=task) == expected


def test_panel_leads_with_problem_where_it_is_at_and_needs_you() -> None:
    page = render_page()
    first = page.index("[taskSection('problem',t.problem),")
    assert first < page.index("taskWhere(t),", first) < page.index("taskNeeds(t),", first)
    assert page.index("taskNeeds(t),", first) < page.index("taskFold('card',t.card)", first)
    assert "'no question asked'" in page


D65_CARD = (
    "D65 · Alert on download denials · code · download-policy\n\n"
    + "Problem: Only one refusal has an alert.\nNothing alerts on the rest.\n\n"
    + "Goal: Each refusal kind alerts at 2%.\n\n"
    + "How: Add monitors.\n\n"
    + "Success criteria:\n- [ ] Monitors exist.\n\n"
    + "Open questions:\n- Does 2% apply to every monitor? I would use it for all.\n"
    + "- Leave out not-the-owner refusals? I would.\n"
)


def test_board_row_carries_the_card_problem_and_open_questions() -> None:
    task = new_task(task_id="T1", title="t", request="alert me", source="t").with_section(
        name="Card", text=D65_CARD
    )
    row = build_row(task=task, now=NOW).as_dict()
    assert row["problem"] == "Only one refusal has an alert.\nNothing alerts on the rest."
    assert row["card_questions"] == [
        "Does 2% apply to every monitor? I would use it for all.",
        "Leave out not-the-owner refusals? I would.",
    ]


def test_problem_falls_back_to_the_summary_without_a_card() -> None:
    task = new_task(task_id="T1", title="t", request="Fix the widget\nmore", source="t")
    assert problem_text(task=task) == "Fix the widget"
    assert card_questions(card="Problem: x\nGoal: y") == ()


def test_card_part_reads_bold_and_heading_styles() -> None:
    card = "**Problem:** bold one\n### Open questions\n- q1\n**Goal:** g"
    assert card_part(card=card, name="problem") == "bold one"
    assert card_part(card=card, name="open questions") == "- q1"
