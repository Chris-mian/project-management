"""The review page, its routes, the tailnet login gate and the cross-site check."""

from __future__ import annotations

import json
import threading
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pytest

from spine.serve.server import (
    LOGIN_HEADER,
    MUTATING_PATHS,
    REVIEW_MUTATING_PATHS,
    PortInUseError,
    _mutate,
    build_server,
)

LOOPBACK = "127.0.0.1"
OWNER = "owner@example.com"


def _serve(*, required_login: str):
    try:
        server = build_server(host=LOOPBACK, port=0, required_login=required_login)
    except PortInUseError as problem:
        if isinstance(problem.__cause__, PermissionError):
            pytest.skip("this shell may not open a local port")
        raise
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


@pytest.fixture
def gated_server():
    server, thread = _serve(required_login=OWNER)
    yield server
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def _status(*, server, path: str, headers: dict[str, str], fields: dict[str, str] | None = None):
    host, port = server.server_address[:2]
    request = Request(
        f"http://{host}:{port}{path}",
        data=urlencode(fields).encode("utf-8") if fields is not None else None,
        headers=headers,
        method="POST" if fields is not None else "GET",
    )
    try:
        with urlopen(request) as response:
            return response.status, response.read().decode("utf-8")
    except HTTPError as refused:
        return refused.code, refused.read().decode("utf-8")


def test_every_review_route_is_a_post_route_with_a_handler() -> None:
    assert REVIEW_MUTATING_PATHS <= MUTATING_PATHS
    for path in REVIEW_MUTATING_PATHS:
        assert "no handler" not in str(_mutate(path=path, params={}))


def test_a_request_without_the_owner_login_is_refused(gated_server) -> None:
    assert _status(server=gated_server, path="/reviews", headers={})[0] == 403
    assert _status(server=gated_server, path="/", headers={LOGIN_HEADER: "someone@else"})[0] == 403
    refused, _ = _status(
        server=gated_server, path="/api/review/dismiss", headers={}, fields={"id": "1"}
    )
    assert refused == 403


def test_the_owner_gets_the_page_and_the_queue(gated_server) -> None:
    status, page = _status(server=gated_server, path="/reviews", headers={LOGIN_HEADER: OWNER})
    assert status == 200
    assert "PR reviews" in page
    status, body = _status(server=gated_server, path="/api/reviews", headers={LOGIN_HEADER: OWNER})
    assert status == 200
    assert json.loads(body)["reviews"] == []


def test_a_post_from_another_site_is_refused(gated_server) -> None:
    status, _ = _status(
        server=gated_server,
        path="/api/review/post",
        headers={LOGIN_HEADER: OWNER, "Origin": "https://evil.example"},
        fields={"id": "1", "event": "COMMENT"},
    )
    assert status == 403


def test_a_same_site_post_reaches_its_handler(gated_server) -> None:
    host, port = gated_server.server_address[:2]
    status, body = _status(
        server=gated_server,
        path="/api/review/dismiss",
        headers={LOGIN_HEADER: OWNER, "Origin": f"http://{host}:{port}"},
        fields={"id": "999"},
    )
    assert status == 200
    assert "not waiting" in json.loads(body)["error"]


@pytest.fixture
def open_server():
    server, thread = _serve(required_login="")
    yield server
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def test_without_a_login_a_proxied_request_is_refused(open_server) -> None:
    proxied = {"X-Forwarded-For": "100.64.0.9"}
    assert _status(server=open_server, path="/api/reviews", headers=proxied)[0] == 403
    assert _status(server=open_server, path="/api/reviews", headers={})[0] == 200


def test_without_a_login_a_foreign_host_is_refused(open_server) -> None:
    rebound = {"Host": "evil.example:8791"}
    assert _status(server=open_server, path="/api/reviews", headers=rebound)[0] == 403


def test_a_required_login_needs_a_loopback_host() -> None:
    with pytest.raises(ValueError):
        build_server(host="0.0.0.0", port=0, required_login=OWNER)


def test_pages_refuse_to_be_framed(gated_server) -> None:
    host, port = gated_server.server_address[:2]
    request = Request(f"http://{host}:{port}/reviews", headers={LOGIN_HEADER: OWNER})
    with urlopen(request) as response:
        assert response.headers["X-Frame-Options"] == "DENY"
