"""Dashboard payloads and the HTTP layer."""

from __future__ import annotations

import argparse
import json
import socket
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pytest

from spine.constants import DASHBOARD_PICK_BUDGET, SPINE_HOME_ENV_VAR
from spine.model import Project
from spine.registry import TomlProjectRegistry
from spine.serve.api import ERROR_FIELD, PROJECTS_FIELD, pick_payload, projects_payload
from spine.serve.page import render_page
from spine.serve.server import PortInUseError, build_server

EPHEMERAL_PORT = 0
LOOPBACK = "127.0.0.1"
UNKNOWN_SLUG = "no-such-project"
PREVIEW_SLUG = "relay"
PREVIEW_FIELDS_THE_PAGE_READS = ("chosen", "dropped", "total_lines", "reason")


@pytest.fixture(autouse=True)
def isolated_spine_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(SPINE_HOME_ENV_VAR, str(tmp_path))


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


def _base_url(*, server: ThreadingHTTPServer) -> str:
    host, port = server.server_address[:2]
    return f"http://{host}:{port}"


def _get(*, server: ThreadingHTTPServer, path: str):
    with urlopen(_base_url(server=server) + path) as response:
        return response.status, json.loads(response.read().decode("utf-8"))


def _post(*, server: ThreadingHTTPServer, path: str, fields: dict[str, str]):
    request = Request(
        _base_url(server=server) + path,
        data=urlencode(fields).encode("utf-8"),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urlopen(request) as response:
        return response.status, json.loads(response.read().decode("utf-8"))


def _status_of_get(*, server: ThreadingHTTPServer, path: str) -> int:
    try:
        _get(server=server, path=path)
    except HTTPError as refused:
        return refused.code
    return 200


def test_projects_payload_always_carries_the_projects_key() -> None:
    assert PROJECTS_FIELD in projects_payload()


def test_an_empty_task_is_an_error_not_a_selection() -> None:
    payload = pick_payload(project_slug="anything", task="   ", budget=DASHBOARD_PICK_BUDGET)
    assert ERROR_FIELD in payload


def test_an_unknown_project_is_an_error_not_a_crash() -> None:
    payload = pick_payload(
        project_slug=UNKNOWN_SLUG, task="do a thing", budget=DASHBOARD_PICK_BUDGET
    )
    assert ERROR_FIELD in payload


def test_a_registered_project_previews_the_fields_the_page_reads(tmp_path: Path) -> None:
    """The success path: pick_payload renders, and carries every key runPick draws from."""
    docs_dir = tmp_path / "corpus"
    docs_dir.mkdir()
    (docs_dir / "brief.md").write_text("# Relay\n\nThe relay carries messages.\n")
    TomlProjectRegistry().add_project(
        project=Project(slug=PREVIEW_SLUG, name="Relay", docs_dir=docs_dir)
    )
    payload = pick_payload(
        project_slug=PREVIEW_SLUG, task="carry a message", budget=DASHBOARD_PICK_BUDGET
    )
    assert ERROR_FIELD not in payload
    assert set(PREVIEW_FIELDS_THE_PAGE_READS) <= set(payload)


SVG_NAMESPACE = "http://www.w3.org/2000/svg"


def test_the_page_references_nothing_external() -> None:
    """The SVG namespace is an identifier, never fetched, so it is not a reference."""
    page = render_page().replace(SVG_NAMESPACE, "")
    assert "http://" not in page
    assert "https://" not in page
    assert "<!doctype html>" in render_page().lower()


def test_the_page_loads_no_remote_asset() -> None:
    page = render_page()
    for attribute in ("src=", "<link", "@import", "url("):
        assert attribute not in page


def test_the_page_closes_its_document() -> None:
    assert render_page().rstrip().endswith("</html>")


def test_the_root_route_serves_html(running_server: ThreadingHTTPServer) -> None:
    with urlopen(_base_url(server=running_server) + "/") as response:
        assert response.status == 200
        assert "text/html" in response.headers["Content-Type"]


def test_the_projects_route_answers_json(running_server: ThreadingHTTPServer) -> None:
    status, payload = _get(server=running_server, path="/api/projects")
    assert status == 200
    assert PROJECTS_FIELD in payload


def test_an_unknown_route_is_a_json_404(running_server: ThreadingHTTPServer) -> None:
    try:
        _get(server=running_server, path="/nope")
    except Exception as caught:
        assert getattr(caught, "code", None) == 404
    else:
        raise AssertionError("expected a 404")


def test_pick_with_an_unknown_project_answers_200_with_an_error(
    running_server: ThreadingHTTPServer,
) -> None:
    status, payload = _get(
        server=running_server, path=f"/api/pick?project={UNKNOWN_SLUG}&task=anything"
    )
    assert status == 200
    assert ERROR_FIELD in payload


def test_pick_with_an_empty_task_answers_200_with_an_error(
    running_server: ThreadingHTTPServer,
) -> None:
    status, payload = _get(server=running_server, path="/api/pick?project=alpha&task=")
    assert status == 200
    assert ERROR_FIELD in payload


def test_cli_exposes_the_serve_subcommand() -> None:
    from spine.cli import build_parser

    parsed = build_parser().parse_args(["serve", "--port", "9999"])
    assert parsed.port == 9999


def test_a_second_serve_reports_the_running_dashboard(
    running_server: ThreadingHTTPServer, capsys: pytest.CaptureFixture[str]
) -> None:
    from spine.serve import _handle_serve

    host, port = running_server.server_address[:2]
    args = argparse.Namespace(host=host, port=port)
    assert _handle_serve(args) != 0
    assert "already running" in capsys.readouterr().out


def _bound_socket() -> socket.socket:
    """A socket on a free local port. Where a shell may not open one, the test is skipped."""
    held = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        held.bind((LOOPBACK, EPHEMERAL_PORT))
    except PermissionError:
        held.close()
        pytest.skip("this shell may not open a local port")
    return held


def test_a_port_held_by_something_else_says_so(capsys: pytest.CaptureFixture[str]) -> None:
    from spine.serve import _handle_serve

    blocker = _bound_socket()
    blocker.listen(1)
    try:
        args = argparse.Namespace(host=LOOPBACK, port=blocker.getsockname()[1])
        assert _handle_serve(args) != 0
        assert "taken by something else" in capsys.readouterr().err
    finally:
        blocker.close()


def test_probing_an_unbound_port_is_false() -> None:
    from spine.serve import is_dashboard_at

    free = _bound_socket()
    port = free.getsockname()[1]
    free.close()
    assert is_dashboard_at(host=LOOPBACK, port=port) is False


def test_the_sessions_route_answers_json(running_server: ThreadingHTTPServer) -> None:
    status, payload = _get(server=running_server, path="/api/sessions")
    assert status == 200
    assert "sessions" in payload


def test_steering_an_unnamed_session_is_an_error(running_server: ThreadingHTTPServer) -> None:
    status, payload = _post(
        server=running_server, path="/api/steer", fields={"session": "", "action": "stop"}
    )
    assert status == 200
    assert ERROR_FIELD in payload


def test_an_unknown_steering_action_is_an_error(running_server: ThreadingHTTPServer) -> None:
    status, payload = _post(
        server=running_server, path="/api/steer", fields={"session": "s1", "action": "explode"}
    )
    assert status == 200
    assert ERROR_FIELD in payload


def test_steering_a_session_succeeds(running_server: ThreadingHTTPServer) -> None:
    status, payload = _post(
        server=running_server, path="/api/steer", fields={"session": "s1", "action": "pause"}
    )
    assert status == 200
    assert payload.get("ok") is True


def test_the_proposals_route_answers_json(running_server: ThreadingHTTPServer) -> None:
    status, payload = _get(server=running_server, path="/api/proposals")
    assert status == 200
    assert "proposals" in payload


def test_deciding_an_unnamed_proposal_is_an_error(running_server: ThreadingHTTPServer) -> None:
    status, payload = _post(
        server=running_server, path="/api/decide", fields={"id": "", "accept": "true"}
    )
    assert status == 200
    assert ERROR_FIELD in payload


def test_deciding_an_unknown_proposal_is_an_error(running_server: ThreadingHTTPServer) -> None:
    status, payload = _post(
        server=running_server, path="/api/decide", fields={"id": "nope", "accept": "true"}
    )
    assert status == 200
    assert ERROR_FIELD in payload


def test_steering_over_get_is_refused(running_server: ThreadingHTTPServer) -> None:
    assert _status_of_get(server=running_server, path="/api/steer?session=s1&action=stop") == 405


def test_deciding_over_get_is_refused(running_server: ThreadingHTTPServer) -> None:
    assert _status_of_get(server=running_server, path="/api/decide?id=x&accept=true") == 405


def test_posting_to_an_unknown_route_is_a_404(running_server: ThreadingHTTPServer) -> None:
    try:
        _post(server=running_server, path="/api/nope", fields={})
    except HTTPError as refused:
        assert refused.code == 404
        return
    raise AssertionError("expected a 404")


def test_a_post_reads_its_fields_from_the_body(running_server: ThreadingHTTPServer) -> None:
    status, payload = _post(
        server=running_server, path="/api/steer", fields={"session": "s2", "action": "pause"}
    )
    assert status == 200
    assert payload["message"]["session_id"] == "s2"


def test_the_page_carries_a_pending_decision_badge() -> None:
    page = render_page()
    assert 'id="pending"' in page
    assert 'id="proposals-card"' in page


def test_the_badge_starts_hidden_so_a_quiet_queue_shows_nothing() -> None:
    assert 'id="pending" class="pending" href="#proposals-card" hidden' in render_page()


def test_the_badge_counts_proposals_and_decisions_together() -> None:
    page = render_page()
    assert "refreshPendingTotal" in page
    assert "(p.proposals||[]).length+(d.decisions||[]).length" in page
    assert "decisions waiting on you" in page


def test_the_todos_route_answers_json(running_server: ThreadingHTTPServer) -> None:
    status, payload = _get(server=running_server, path="/api/todos")
    assert status == 200
    assert "groups" in payload


def test_adding_a_todo_over_post_succeeds(running_server: ThreadingHTTPServer) -> None:
    status, payload = _post(
        server=running_server,
        path="/api/todo/add",
        fields={"title": "enterprise RBAC doc", "due": "today", "project": ""},
    )
    assert status == 200
    assert payload.get("ok") is True


def test_adding_a_todo_with_an_unreadable_due_date_is_an_error(
    running_server: ThreadingHTTPServer,
) -> None:
    status, payload = _post(
        server=running_server,
        path="/api/todo/add",
        fields={"title": "x", "due": "whenever-ish", "project": ""},
    )
    assert status == 200
    assert ERROR_FIELD in payload


def test_a_todo_added_over_post_appears_in_the_day_view(
    running_server: ThreadingHTTPServer,
) -> None:
    _post(
        server=running_server,
        path="/api/todo/add",
        fields={"title": "legal review", "due": "today", "project": ""},
    )
    _, payload = _get(server=running_server, path="/api/todos")
    titles = [todo["title"] for group in payload["groups"] for todo in group["todos"]]
    assert "legal review" in titles


def test_completing_a_todo_over_post_succeeds(running_server: ThreadingHTTPServer) -> None:
    _, added = _post(
        server=running_server,
        path="/api/todo/add",
        fields={"title": "ship it", "due": "today", "project": ""},
    )
    status, payload = _post(
        server=running_server,
        path="/api/todo/state",
        fields={"id": added["todo"]["todo_id"], "action": "done"},
    )
    assert status == 200
    assert payload.get("ok") is True


def test_an_unknown_todo_action_is_an_error(running_server: ThreadingHTTPServer) -> None:
    status, payload = _post(
        server=running_server, path="/api/todo/state", fields={"id": "1", "action": "incinerate"}
    )
    assert status == 200
    assert ERROR_FIELD in payload


def test_deferring_an_unknown_todo_is_an_error(running_server: ThreadingHTTPServer) -> None:
    status, payload = _post(
        server=running_server, path="/api/todo/defer", fields={"id": "404", "due": "today"}
    )
    assert status == 200
    assert ERROR_FIELD in payload


def test_setting_a_todo_priority_over_post_succeeds(running_server: ThreadingHTTPServer) -> None:
    _, added = _post(
        server=running_server, path="/api/todo/add", fields={"title": "x", "due": "", "project": ""}
    )
    status, payload = _post(
        server=running_server,
        path="/api/todo/priority",
        fields={"id": added["todo"]["todo_id"], "priority": "P0"},
    )
    assert status == 200
    assert payload["priority"] == "P0"


def test_setting_a_todo_priority_over_get_is_refused(running_server: ThreadingHTTPServer) -> None:
    assert _status_of_get(server=running_server, path="/api/todo/priority?id=1&priority=P0") == 405


def test_the_page_offers_four_todo_views() -> None:
    page = render_page()
    for view in ("all", "project", "date", "priority"):
        assert f'data-view="{view}"' in page
    assert 'id="todo-priority"' in page


def test_adding_a_todo_over_get_is_refused(running_server: ThreadingHTTPServer) -> None:
    assert _status_of_get(server=running_server, path="/api/todo/add?title=x&due=today") == 405


def test_changing_todo_state_over_get_is_refused(running_server: ThreadingHTTPServer) -> None:
    assert _status_of_get(server=running_server, path="/api/todo/state?id=1&action=done") == 405


def test_deferring_over_get_is_refused(running_server: ThreadingHTTPServer) -> None:
    assert _status_of_get(server=running_server, path="/api/todo/defer?id=1&due=today") == 405


def test_every_mutating_path_has_a_dispatch_branch() -> None:
    """A path in MUTATING_PATHS with no branch would silently fall through."""
    from spine.serve.server import MUTATING_PATHS, _mutate

    for path in MUTATING_PATHS:
        payload = _mutate(path=path, params={})
        assert "no handler" not in str(payload.get(ERROR_FIELD, "")), path


def test_the_page_carries_the_day_view() -> None:
    page = render_page()
    assert 'id="todos-card"' in page
    assert 'id="days"' in page
    assert 'id="todoform"' in page


def test_open_questions_carry_no_bare_question_mark_marker() -> None:
    """A lone "?" before prose reads as a failed character, not a bullet."""
    assert "'? '" not in render_page()


def test_the_project_card_leads_with_a_plain_language_headline() -> None:
    page = render_page()
    assert "pheadline" in page
    assert "s.headline" in page


def test_the_project_card_names_what_needs_a_decision() -> None:
    page = render_page()
    assert "needs a decision from you" in page
    assert "function decisionRows(" in page


def test_a_capped_question_count_renders_as_a_floor() -> None:
    """At the upstream cap the number is a minimum, so it must not read as exact."""
    assert "at_question_cap?'+':''" in render_page()


def test_corpus_detail_is_collapsed_behind_a_disclosure() -> None:
    page = render_page()
    assert "function corpusDetails(" in page
    assert "Corpus health" in page


def test_no_loader_empties_its_container_before_fetching() -> None:
    """Emptying then refilling across an await collapses the page and scrolls to top."""
    assert "textContent=''" not in render_page()


def test_content_is_swapped_in_one_operation() -> None:
    page = render_page()
    assert "replaceChildren" in page
    assert "function swapIn(" in page


def test_actions_hold_the_scroll_position() -> None:
    """Accepting a proposal or ticking a todo must not bounce the reader up the page."""
    page = render_page()
    assert "async function keepingScroll(" in page
    assert "window.scrollTo(0,before)" in page
    for handler in ("decide", "steer", "addTodo"):
        assert handler in page
    assert page.count("keepingScroll(") >= 6
