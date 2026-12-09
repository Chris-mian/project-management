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
    task_state_payload,
    tasks_payload,
    todos_payload,
)
from spine.serve.page import render_page
from spine.serve.server import build_server
from spine.task.model import Task, new_task
from spine.task.store import TaskStore
from spine.taskboard import build_board, render_board

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone(timedelta(hours=-8)))
LOOPBACK = "127.0.0.1"
EPHEMERAL_PORT = 0
CARD_WITH_CHECKLIST = "Goal: x\nDone means:\n- [x] reads the store\n- [ ] prints the board\n"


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
        _task(task_id="T38", step="needs_you", goal="permissions-v2", ticket="COP-212"),
        _task(
            task_id="T36", step="working", hours_ago=30, owner="devbox:s1", card=CARD_WITH_CHECKLIST
        ),
        _task(task_id="T40", step="saved"),
    ]
    text = render_board(board=build_board(tasks=tasks, now=NOW))
    lines = text.splitlines()
    assert lines[0] == "NEEDS YOU (1)"
    assert lines[1].startswith("T38    Task T38")
    assert "permissions-v2" in lines[1] and "COP-212" in lines[1]
    working = next(line for line in lines if line.startswith("T36"))
    assert "no goal yet" in working and "none" in working
    assert working.endswith("1 of 2 done · devbox · updated 30 h ago · STALE")
    assert "DID YOU MEAN THESE? (0)   NOT STARTED (1)   DONE THIS WEEK (0)" in lines
    assert not any(line.startswith("T40") for line in lines)
    assert "Tiny: 0   No card: 0   Tasks on file: 3" in lines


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
    TaskStore().update(task_id="T1", step="card_ready")
    payload = task_go_payload(task_id="T1")
    assert payload == {"ok": True, "task_id": "T1", "step": "go"}
    task = _stored(task_id="T1")
    assert task.go_by.startswith("dashboard ")
    assert "go from dashboard" in task.section(name="Log")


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
    store.update(task_id="T1", step="working", owner="mac:s1")
    assert task_state_payload(task_id="T1", action="done")["step"] == "done"
    task = _stored(task_id="T1")
    assert (task.step, task.owner) == ("done", "")


def test_bad_requests_are_errors_not_crashes() -> None:
    assert ERROR_FIELD in task_add_payload(title="   ")
    assert ERROR_FIELD in task_go_payload(task_id="T404")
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
    assert "attention_count" in payload


# ---- HTTP and page ---------------------------------------------------------------------------


@pytest.fixture
def running_server():
    server = build_server(host=LOOPBACK, port=EPHEMERAL_PORT)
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
    went = _post(server=running_server, path="/api/task/go", fields={"id": added["task_id"]})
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


@pytest.mark.parametrize("path", ["/api/task/add", "/api/task/go", "/api/task/state"])
def test_task_writes_over_get_are_refused(running_server: ThreadingHTTPServer, path: str) -> None:
    with pytest.raises(HTTPError) as refused:
        urlopen(_url(server=running_server, path=f"{path}?id=T1&title=x&action=done"))
    assert refused.value.code == 405


def test_the_page_puts_the_tasks_card_above_the_todo_card() -> None:
    page = render_page()
    assert page.index('id="tasks-card"') < page.index('id="todos-card"')
    for needed in ("/api/tasks", "/api/task/add", "/api/task/go", "/api/task/state"):
        assert needed in page
    for label in ("'Go'", "'Keep'", "'Discard'", "'Done'", "'Drop'"):
        assert label in page
    assert 'id="taskform"' in page and 'id="todoform"' in page
