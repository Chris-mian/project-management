"""Stdlib HTTP server for the dashboard."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from ..constants import (
    DASHBOARD_HOST,
    DASHBOARD_PICK_BUDGET,
    DASHBOARD_PORT,
    DASHBOARD_PROBE_TIMEOUT_SECONDS,
)
from .api import (
    ERROR_FIELD,
    PROJECTS_FIELD,
    ack_payload,
    collisions_payload,
    decide_payload,
    decisions_payload,
    lead_approve_payload,
    lead_plans_payload,
    pick_payload,
    project_page_payload,
    project_plan_doc_payload,
    projects_payload,
    proposals_payload,
    sessions_payload,
    steer_payload,
    task_add_payload,
    task_answer_payload,
    task_decided_payload,
    task_go_payload,
    task_kick_payload,
    task_milestone_payload,
    task_milestones_payload,
    task_resume_payload,
    task_say_payload,
    task_state_payload,
    task_sync_payload,
    tasks_payload,
    todo_add_payload,
    todo_defer_payload,
    todo_priority_payload,
    todo_state_payload,
    todos_payload,
)
from .page import render_page
from .reviews_api import (
    review_check_payload,
    review_comment_body_payload,
    review_decision_payload,
    review_dismiss_payload,
    review_pause_payload,
    review_post_payload,
    review_retry_payload,
    review_summary_payload,
    reviews_payload,
)
from .reviews_page import render_reviews_page

ROOT_PATH = "/"
PROJECTS_PATH = "/api/projects"
PICK_PATH = "/api/pick"
SESSIONS_PATH = "/api/sessions"
STEER_PATH = "/api/steer"
PROPOSALS_PATH = "/api/proposals"
DECIDE_PATH = "/api/decide"
COLLISIONS_PATH = "/api/collisions"
DECISIONS_PATH = "/api/decisions"
ACK_PATH = "/api/ack"
TODOS_PATH = "/api/todos"
TODO_ADD_PATH = "/api/todo/add"
TODO_STATE_PATH = "/api/todo/state"
TODO_DEFER_PATH = "/api/todo/defer"
TODO_PRIORITY_PATH = "/api/todo/priority"
TASKS_PATH = "/api/tasks"
TASK_ADD_PATH = "/api/task/add"
TASK_GO_PATH = "/api/task/go"
TASK_STATE_PATH = "/api/task/state"
TASK_SAY_PATH = "/api/task/say"
TASK_ANSWER_PATH = "/api/task/answer"
TASK_DECIDED_PATH = "/api/task/decided"
LEAD_APPROVE_PATH = "/api/lead/approve"
TASK_SYNC_PATH = "/api/task/sync"
TASK_KICK_PATH = "/api/task/kick"
TASK_RESUME_PATH = "/api/task/resume"
PROJECT_PAGE_PATH = "/api/project"
LEAD_PLANS_PATH = "/api/lead/plans"
PROJECT_PLAN_DOC_PATH = "/api/project/plan-doc"
TASK_MILESTONES_PATH = "/api/task-milestones"
TASK_MILESTONE_PATH = "/api/task/milestone"
REVIEWS_PAGE_PATH = "/reviews"
REVIEWS_PATH = "/api/reviews"
REVIEW_DECISION_PATH = "/api/review/comment/decision"
REVIEW_COMMENT_BODY_PATH = "/api/review/comment/body"
REVIEW_SUMMARY_PATH = "/api/review/summary"
REVIEW_POST_PATH = "/api/review/post"
REVIEW_DISMISS_PATH = "/api/review/dismiss"
REVIEW_RETRY_PATH = "/api/review/retry"
REVIEW_PAUSE_PATH = "/api/review/pause"
REVIEW_CHECK_PATH = "/api/review/check"
REVIEW_MUTATING_PATHS = frozenset(
    {
        REVIEW_DECISION_PATH,
        REVIEW_COMMENT_BODY_PATH,
        REVIEW_SUMMARY_PATH,
        REVIEW_POST_PATH,
        REVIEW_DISMISS_PATH,
        REVIEW_RETRY_PATH,
        REVIEW_PAUSE_PATH,
        REVIEW_CHECK_PATH,
    }
)
MUTATING_PATHS = frozenset(
    {
        STEER_PATH,
        DECIDE_PATH,
        ACK_PATH,
        TODO_ADD_PATH,
        TODO_STATE_PATH,
        TODO_DEFER_PATH,
        TODO_PRIORITY_PATH,
        TASK_ADD_PATH,
        TASK_GO_PATH,
        TASK_STATE_PATH,
        TASK_SAY_PATH,
        TASK_ANSWER_PATH,
        TASK_DECIDED_PATH,
        LEAD_APPROVE_PATH,
        TASK_SYNC_PATH,
        TASK_KICK_PATH,
        TASK_RESUME_PATH,
        TASK_MILESTONE_PATH,
        PROJECT_PLAN_DOC_PATH,
    }
    | REVIEW_MUTATING_PATHS
)
ID_PARAM = "id"
ACCEPT_PARAM = "accept"
ACCEPT_TRUE = "true"
REVERSE_PARAM = "reverse"
SESSION_PARAM = "session"
ACTION_PARAM = "action"
BODY_PARAM = "body"
PROJECT_PARAM = "project"
TASK_PARAM = "task"
TITLE_PARAM = "title"
DUE_PARAM = "due"
PRIORITY_PARAM = "priority"
UPDATED_AT_PARAM = "updated_at"
CARD_MARK_PARAM = "card_mark"
TEXT_PARAM = "text"
BRIEF_PARAM = "brief"
REVISION_PARAM = "rev"
SLUG_PARAM = "slug"
MILESTONE_PARAM = "milestone"
DIGEST_PARAM = "digest"
PLAN_DOC_PARAM = "plan_doc"
DECISION_PARAM = "decision"
EVENT_PARAM = "event"
PAUSED_PARAM = "paused"
# Set by `tailscale serve` to the tailnet user behind a proxied request.
LOGIN_HEADER = "Tailscale-User-Login"
ORIGIN_HEADER = "Origin"
PROXY_HEADERS = ("X-Forwarded-For", LOGIN_HEADER)
LOCAL_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "::1"})
HOST_HEADER = "Host"

HTTP_OK = 200
HTTP_FORBIDDEN = 403
HTTP_NOT_FOUND = 404
HTTP_METHOD_NOT_ALLOWED = 405
POST_METHOD = "POST"
JSON_CONTENT_TYPE = "application/json; charset=utf-8"
HTML_CONTENT_TYPE = "text/html; charset=utf-8"
RESPONSE_ENCODING = "utf-8"


class PortInUseError(OSError):
    """The port is taken. `is_ours` says whether a dashboard already answers there."""

    def __init__(self, *, host: str, port: int, is_ours: bool) -> None:
        self.host = host
        self.port = port
        self.is_ours = is_ours
        super().__init__(f"cannot bind {host}:{port}")


def is_dashboard_at(*, host: str, port: int) -> bool:
    """Whether a spine dashboard already answers on this address."""
    import json as _json
    from urllib.error import URLError
    from urllib.request import urlopen

    try:
        with urlopen(
            f"http://{host}:{port}{PROJECTS_PATH}", timeout=DASHBOARD_PROBE_TIMEOUT_SECONDS
        ) as response:
            return PROJECTS_FIELD in _json.loads(response.read().decode(RESPONSE_ENCODING))
    except (URLError, ValueError, OSError):
        return False


class DashboardHandler(BaseHTTPRequestHandler):
    """Serves the page, its read-only JSON endpoints, and the two POST routes."""

    def log_message(self, *_args: object) -> None:
        return

    def _send(self, *, status: int, body: str, content_type: str) -> None:
        encoded = body.encode(RESPONSE_ENCODING)
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _send_json(self, *, status: int, payload: dict[str, object]) -> None:
        self._send(status=status, body=json.dumps(payload), content_type=JSON_CONTENT_TYPE)

    def _is_allowed(self) -> bool:
        """With a required login, only that tailnet login. Without one, only a direct local
        request: no proxy headers, and a Host naming this machine (no DNS rebinding)."""
        required = getattr(self.server, "required_login", "")
        if required:
            return self.headers.get(LOGIN_HEADER, "") == required
        is_proxied = any(self.headers.get(name) for name in PROXY_HEADERS)
        hostname = urlparse("//" + self.headers.get(HOST_HEADER, "")).hostname or ""
        return not is_proxied and hostname in LOCAL_HOSTNAMES

    def _is_refused(self) -> bool:
        if self._is_allowed():
            return False
        self._send_json(status=HTTP_FORBIDDEN, payload={ERROR_FIELD: "not allowed"})
        return True

    def _is_cross_site(self) -> bool:
        """Refuse a POST a page from another site sent: its Origin names a different host."""
        origin = self.headers.get(ORIGIN_HEADER, "")
        if not origin or urlparse(origin).netloc == self.headers.get(HOST_HEADER, ""):
            return False
        self._send_json(status=HTTP_FORBIDDEN, payload={ERROR_FIELD: "cross-site request"})
        return True

    def do_GET(self) -> None:
        if self._is_refused():
            return
        parsed = urlparse(self.path)
        if parsed.path == REVIEWS_PAGE_PATH:
            self._send(status=HTTP_OK, body=render_reviews_page(), content_type=HTML_CONTENT_TYPE)
            return
        if parsed.path == REVIEWS_PATH:
            self._send_json(status=HTTP_OK, payload=reviews_payload())
            return
        if parsed.path == ROOT_PATH:
            self._send(status=HTTP_OK, body=render_page(), content_type=HTML_CONTENT_TYPE)
            return
        if parsed.path == PROJECTS_PATH:
            self._send_json(status=HTTP_OK, payload=projects_payload())
            return
        if parsed.path == PICK_PATH:
            query = parse_qs(parsed.query)
            self._send_json(
                status=HTTP_OK,
                payload=pick_payload(
                    project_slug=(query.get(PROJECT_PARAM) or [""])[0],
                    task=(query.get(TASK_PARAM) or [""])[0],
                    budget=DASHBOARD_PICK_BUDGET,
                ),
            )
            return
        if parsed.path == SESSIONS_PATH:
            self._send_json(status=HTTP_OK, payload=sessions_payload())
            return
        if parsed.path == PROPOSALS_PATH:
            self._send_json(status=HTTP_OK, payload=proposals_payload())
            return
        if parsed.path == COLLISIONS_PATH:
            self._send_json(status=HTTP_OK, payload=collisions_payload())
            return
        if parsed.path == DECISIONS_PATH:
            self._send_json(status=HTTP_OK, payload=decisions_payload())
            return
        if parsed.path == TODOS_PATH:
            self._send_json(status=HTTP_OK, payload=todos_payload())
            return
        if parsed.path == TASKS_PATH:
            self._send_json(status=HTTP_OK, payload=tasks_payload())
            return
        if parsed.path == TASK_MILESTONES_PATH:
            self._send_json(status=HTTP_OK, payload=task_milestones_payload())
            return
        if parsed.path == LEAD_PLANS_PATH:
            self._send_json(status=HTTP_OK, payload=lead_plans_payload())
            return
        if parsed.path == PROJECT_PAGE_PATH:
            slug = (parse_qs(parsed.query).get(SLUG_PARAM) or [""])[0]
            self._send_json(status=HTTP_OK, payload=project_page_payload(slug=slug))
            return
        if parsed.path in MUTATING_PATHS:
            self._send_json(
                status=HTTP_METHOD_NOT_ALLOWED,
                payload={ERROR_FIELD: f"{parsed.path} requires {POST_METHOD}"},
            )
            return
        self._send_json(status=HTTP_NOT_FOUND, payload={ERROR_FIELD: f"no route {parsed.path}"})

    def _request_params(self) -> dict[str, list[str]]:
        """Form-encoded body merged over the query string."""
        declared_length = self.headers.get("Content-Length")
        length = int(declared_length) if declared_length and declared_length.isdigit() else 0
        body = self.rfile.read(length).decode(RESPONSE_ENCODING) if length else ""
        return {**parse_qs(urlparse(self.path).query), **parse_qs(body)}

    def do_POST(self) -> None:
        """Only the routes in MUTATING_PATHS change state, so a GET can never mutate."""
        path = urlparse(self.path).path
        if self._is_refused() or self._is_cross_site():
            return
        if path not in MUTATING_PATHS:
            self._send_json(status=HTTP_NOT_FOUND, payload={ERROR_FIELD: f"no route {path}"})
            return
        self._send_json(status=HTTP_OK, payload=_mutate(path=path, params=self._request_params()))


def _first(*, params: dict[str, list[str]], name: str) -> str:
    return (params.get(name) or [""])[0]


def _mutate_review(*, path: str, params: dict[str, list[str]]) -> dict[str, object]:
    """Dispatch one review queue request. Every REVIEW_MUTATING_PATHS entry needs a branch."""
    item_id = _first(params=params, name=ID_PARAM)
    if path == REVIEW_DECISION_PATH:
        return review_decision_payload(
            comment_id=item_id, decision=_first(params=params, name=DECISION_PARAM)
        )
    if path == REVIEW_COMMENT_BODY_PATH:
        return review_comment_body_payload(
            comment_id=item_id, body=_first(params=params, name=BODY_PARAM)
        )
    if path == REVIEW_SUMMARY_PATH:
        return review_summary_payload(
            review_id=item_id, body=_first(params=params, name=BODY_PARAM)
        )
    if path == REVIEW_POST_PATH:
        return review_post_payload(review_id=item_id, event=_first(params=params, name=EVENT_PARAM))
    if path == REVIEW_DISMISS_PATH:
        return review_dismiss_payload(review_id=item_id)
    if path == REVIEW_RETRY_PATH:
        return review_retry_payload(review_id=item_id)
    if path == REVIEW_CHECK_PATH:
        return review_check_payload()
    if path == REVIEW_PAUSE_PATH:
        return review_pause_payload(
            is_paused=_first(params=params, name=PAUSED_PARAM) == ACCEPT_TRUE
        )
    return {ERROR_FIELD: f"no handler for {path}"}


def _mutate(*, path: str, params: dict[str, list[str]]) -> dict[str, object]:
    """Dispatch one state-changing request. Every MUTATING_PATHS entry needs a branch."""
    if path in REVIEW_MUTATING_PATHS:
        return _mutate_review(path=path, params=params)
    if path == ACK_PATH:
        return ack_payload(entry_id=_first(params=params, name=ID_PARAM))
    if path == STEER_PATH:
        return steer_payload(
            session_id=_first(params=params, name=SESSION_PARAM),
            action=_first(params=params, name=ACTION_PARAM),
            body=_first(params=params, name=BODY_PARAM),
        )
    if path == TODO_ADD_PATH:
        return todo_add_payload(
            title=_first(params=params, name=TITLE_PARAM),
            due=_first(params=params, name=DUE_PARAM),
            project_slug=_first(params=params, name=PROJECT_PARAM),
            priority=_first(params=params, name=PRIORITY_PARAM),
        )
    if path == TODO_PRIORITY_PATH:
        return todo_priority_payload(
            todo_id=_first(params=params, name=ID_PARAM),
            priority=_first(params=params, name=PRIORITY_PARAM),
        )
    if path == TODO_STATE_PATH:
        return todo_state_payload(
            todo_id=_first(params=params, name=ID_PARAM),
            action=_first(params=params, name=ACTION_PARAM),
        )
    if path == TODO_DEFER_PATH:
        return todo_defer_payload(
            todo_id=_first(params=params, name=ID_PARAM),
            due=_first(params=params, name=DUE_PARAM),
        )
    if path == TASK_ADD_PATH:
        return task_add_payload(title=_first(params=params, name=TITLE_PARAM))
    if path == TASK_GO_PATH:
        return task_go_payload(
            task_id=_first(params=params, name=ID_PARAM),
            updated_at=_first(params=params, name=UPDATED_AT_PARAM),
            card_mark=_first(params=params, name=CARD_MARK_PARAM),
        )
    if path == TASK_RESUME_PATH:
        return task_resume_payload(
            task_id=_first(params=params, name=ID_PARAM),
            updated_at=_first(params=params, name=UPDATED_AT_PARAM),
        )
    if path == TASK_STATE_PATH:
        return task_state_payload(
            task_id=_first(params=params, name=ID_PARAM),
            action=_first(params=params, name=ACTION_PARAM),
        )
    if path == PROJECT_PLAN_DOC_PATH:
        return project_plan_doc_payload(
            slug=_first(params=params, name=SLUG_PARAM),
            plan_doc=_first(params=params, name=PLAN_DOC_PARAM),
        )
    if path == TASK_MILESTONE_PATH:
        return task_milestone_payload(
            task_id=_first(params=params, name=ID_PARAM),
            milestone=_first(params=params, name=MILESTONE_PARAM),
        )
    if path == TASK_SYNC_PATH:
        return task_sync_payload()
    if path == TASK_KICK_PATH:
        return task_kick_payload()
    if path == TASK_ANSWER_PATH:
        return task_answer_payload(
            task_id=_first(params=params, name=ID_PARAM),
            brief_id=_first(params=params, name=BRIEF_PARAM),
            revision=_first(params=params, name=REVISION_PARAM),
            answer=_first(params=params, name=TEXT_PARAM),
        )
    if path == LEAD_APPROVE_PATH:
        return lead_approve_payload(
            project=_first(params=params, name=PROJECT_PARAM),
            milestone=_first(params=params, name=MILESTONE_PARAM),
            digest=_first(params=params, name=DIGEST_PARAM),
        )
    if path == TASK_DECIDED_PATH:
        return task_decided_payload(
            task_id=_first(params=params, name=ID_PARAM),
            reverse=_first(params=params, name=REVERSE_PARAM) == ACCEPT_TRUE,
        )
    if path == TASK_SAY_PATH:
        return task_say_payload(
            task_id=_first(params=params, name=ID_PARAM),
            text=_first(params=params, name=TEXT_PARAM),
        )
    if path == DECIDE_PATH:
        return decide_payload(
            proposal_id=_first(params=params, name=ID_PARAM),
            accept=_first(params=params, name=ACCEPT_PARAM) == ACCEPT_TRUE,
        )
    return {ERROR_FIELD: f"no handler for {path}"}


def build_server(
    *, host: str = DASHBOARD_HOST, port: int = DASHBOARD_PORT, required_login: str = ""
) -> ThreadingHTTPServer:
    """A server bound and ready, so tests can drive it without blocking. A `required_login`
    refuses every request whose tailnet login header is not that login; it is only safe on
    loopback, behind `tailscale serve`, so any other host is refused."""
    if required_login and host not in LOCAL_HOSTNAMES:
        raise ValueError("--require-login needs a loopback --host, behind tailscale serve")
    try:
        server = ThreadingHTTPServer((host, port), DashboardHandler)
    except OSError as cause:
        raise PortInUseError(
            host=host, port=port, is_ours=is_dashboard_at(host=host, port=port)
        ) from cause
    server.required_login = required_login  # type: ignore[attr-defined]
    return server


def serve_forever(
    *, host: str = DASHBOARD_HOST, port: int = DASHBOARD_PORT, required_login: str = ""
) -> None:
    """Block serving the dashboard until interrupted."""
    server = build_server(host=host, port=port, required_login=required_login)
    bound_host, bound_port = server.server_address[:2]
    print(f"spine dashboard on http://{bound_host}:{bound_port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
