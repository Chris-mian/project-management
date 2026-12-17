"""Local dashboard over the registered projects."""

from __future__ import annotations

import argparse
import os
import sys

from ..cli import EXIT_OK
from ..constants import DASHBOARD_HOST, DASHBOARD_PORT
from .api import pick_payload, projects_payload, todos_payload
from .page import render_page
from .server import PortInUseError, build_server, is_dashboard_at, serve_forever

__all__ = [
    "PortInUseError",
    "build_server",
    "is_dashboard_at",
    "pick_payload",
    "projects_payload",
    "register_subcommand",
    "render_page",
    "serve_forever",
    "todos_payload",
]


EXIT_PORT_IN_USE = 1
REQUIRED_LOGIN_ENV_VAR = "SPINE_DASHBOARD_LOGIN"


def _handle_serve(args: argparse.Namespace) -> int:
    try:
        serve_forever(
            host=args.host, port=args.port, required_login=getattr(args, "require_login", "")
        )
    except ValueError as refusal:
        print(str(refusal), file=sys.stderr)
        return EXIT_PORT_IN_USE
    except PortInUseError as busy:
        if busy.is_ours:
            print(f"dashboard already running on http://{busy.host}:{busy.port}")
        else:
            print(
                f"port {busy.port} is taken by something else; start elsewhere with --port",
                file=sys.stderr,
            )
        return EXIT_PORT_IN_USE
    return EXIT_OK


def register_subcommand(subparsers: argparse._SubParsersAction) -> None:
    """Attach `spine serve` to the CLI."""
    parser = subparsers.add_parser("serve", help="Run the local project dashboard.")
    parser.add_argument("--host", default=DASHBOARD_HOST, help="Interface to bind.")
    parser.add_argument("--port", type=int, default=DASHBOARD_PORT, help="Port to bind.")
    parser.add_argument(
        "--require-login",
        default=os.environ.get(REQUIRED_LOGIN_ENV_VAR, ""),
        help="Refuse requests whose Tailscale-User-Login header is not this login "
        + f"(default: ${REQUIRED_LOGIN_ENV_VAR}). Use when `tailscale serve` proxies the page.",
    )
    parser.set_defaults(handler=_handle_serve)
