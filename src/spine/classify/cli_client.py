"""A model client that goes through the `claude` command line instead of an API key.

The sweep and the card-learning check make one small JSON-returning call at a time. When no
API key is set, or the key is rejected, they fall back to this client, which runs Claude Code
in print mode on the login already on this machine. It mimics the one SDK call those callers
use (`client.messages.create(...)`), so nothing else about them changes.

The call loads no user settings, so none of the session hooks fire, keeps no transcript (the
sweep reads transcripts and must never read its own prompts), and gets no tools.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from tempfile import gettempdir

from .client import TEXT_BLOCK_TYPE, ModelUnavailableError

CLAUDE_BINARY_NAME = "claude"
MODEL_CLI_ENV_VAR = "SPINE_MODEL_CLI"
MODEL_CLI_OFF = "off"
ANTHROPIC_API_KEY_ENV_VAR = "ANTHROPIC_API_KEY"
CLI_CALL_TIMEOUT_SECONDS = 240
CLI_EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")
# Exception class names the Anthropic SDK raises for a key that is wrong or not allowed, or for
# a credentials profile whose credentials file is missing.
AUTH_FAILURE_NAMES = ("AuthenticationError", "PermissionDeniedError", "CredentialsError")
STRUCTURED_OUTPUT_FIELD = "structured_output"
RESULT_FIELD = "result"
IS_ERROR_FIELD = "is_error"
STOP_REASON_FIELD = "stop_reason"
MAX_ERROR_CHARS = 300


@dataclass(frozen=True, slots=True)
class CliTextBlock:
    """One text block, shaped like the SDK's."""

    text: str
    type: str = TEXT_BLOCK_TYPE


@dataclass(frozen=True, slots=True)
class CliResponse:
    """The parts of an SDK response the callers read."""

    content: tuple[CliTextBlock, ...]
    stop_reason: str | None


def _system_text(*, system: object) -> str:
    if isinstance(system, str):
        return system
    if isinstance(system, (list, tuple)):
        return "\n\n".join(
            str(block.get("text", "")) for block in system if isinstance(block, dict)
        )
    return ""


def _user_text(*, messages: object) -> str:
    if not isinstance(messages, (list, tuple)):
        return ""
    parts = []
    for message in messages:
        content = message.get("content", "") if isinstance(message, dict) else ""
        parts.append(content if isinstance(content, str) else json.dumps(content))
    return "\n\n".join(parts)


def _command(*, binary: str, request: dict[str, object]) -> list[str]:
    command = [
        binary,
        "-p",
        "--setting-sources",
        "project",
        "--strict-mcp-config",
        "--tools",
        "",
        "--no-session-persistence",
        "--output-format",
        "json",
        "--model",
        str(request.get("model", "")),
        "--system-prompt",
        _system_text(system=request.get("system")),
    ]
    output_config = request.get("output_config")
    if isinstance(output_config, dict):
        schema = (output_config.get("format") or {}).get("schema")
        if schema:
            command += ["--json-schema", json.dumps(schema)]
        effort = output_config.get("effort")
        if effort in CLI_EFFORT_LEVELS:
            command += ["--effort", str(effort)]
    return command


def _environment_without_the_api_key() -> dict[str, str]:
    """With the missing or rejected key set, the command line would try it before the login."""
    return {
        name: value for name, value in os.environ.items() if name != ANTHROPIC_API_KEY_ENV_VAR
    }


class _CliMessages:
    def __init__(self, *, binary: str, timeout_seconds: float) -> None:
        self._binary = binary
        self._timeout_seconds = timeout_seconds

    def create(self, **request: object) -> CliResponse:
        """One print-mode call. Raises ModelUnavailableError when it cannot be made."""
        try:
            finished = subprocess.run(
                _command(binary=self._binary, request=request),
                input=_user_text(messages=request.get("messages")),
                capture_output=True,
                text=True,
                timeout=self._timeout_seconds,
                env=_environment_without_the_api_key(),
                # A folder with no .claude settings, so no project hooks load either.
                cwd=gettempdir(),
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as failure:
            raise ModelUnavailableError(
                f"claude command line call failed: {type(failure).__name__}: {failure}"
            ) from failure
        return _parse_cli_output(stdout=finished.stdout, stderr=finished.stderr)


def _parse_cli_output(*, stdout: str, stderr: str) -> CliResponse:
    try:
        decoded = json.loads(stdout)
    except json.JSONDecodeError as cause:
        detail = (stderr or stdout).strip()[:MAX_ERROR_CHARS]
        raise ModelUnavailableError(f"claude command line returned no json: {detail}") from cause
    if not isinstance(decoded, dict):
        raise ModelUnavailableError("claude command line returned an unexpected shape")
    if decoded.get(IS_ERROR_FIELD):
        detail = str(decoded.get(RESULT_FIELD, ""))[:MAX_ERROR_CHARS]
        raise ModelUnavailableError(f"claude command line reported an error: {detail}")
    structured = decoded.get(STRUCTURED_OUTPUT_FIELD)
    text = json.dumps(structured) if structured is not None else str(decoded.get(RESULT_FIELD, ""))
    stop_reason = decoded.get(STOP_REASON_FIELD)
    return CliResponse(
        content=(CliTextBlock(text=text),),
        stop_reason=str(stop_reason) if stop_reason is not None else None,
    )


class ClaudeCliClient:
    """Stands in for `anthropic.Anthropic()` for callers that only use `messages.create`."""

    def __init__(self, *, binary: str, timeout_seconds: float = CLI_CALL_TIMEOUT_SECONDS) -> None:
        self.messages = _CliMessages(binary=binary, timeout_seconds=timeout_seconds)


def cli_client_or_none(
    *, timeout_seconds: float = CLI_CALL_TIMEOUT_SECONDS
) -> ClaudeCliClient | None:
    """The command line client, or None when it is switched off or `claude` is not installed.

    Each call it makes is stopped after `timeout_seconds`.
    """
    if os.environ.get(MODEL_CLI_ENV_VAR, "").strip().lower() == MODEL_CLI_OFF:
        return None
    binary = shutil.which(CLAUDE_BINARY_NAME)
    if binary is None:
        fallback = Path.home() / ".local" / "bin" / CLAUDE_BINARY_NAME
        binary = str(fallback) if fallback.exists() else None
    return ClaudeCliClient(binary=binary, timeout_seconds=timeout_seconds) if binary else None


def is_auth_failure(*, failure: BaseException) -> bool:
    """True when the API turned the key down, as opposed to any other failed call."""
    return type(failure).__name__ in AUTH_FAILURE_NAMES
