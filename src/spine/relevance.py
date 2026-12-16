"""Relevance decided by a model: which documents a task needs, which projects a change belongs to.

A shared word is not relevance, so nothing here matches terms. Every failure (no key and no
command-line login, an API error, a refusal, an unreadable answer, a timeout) raises
ModelUnavailableError; callers fall back to offering nothing chosen, never to a keyword guess.
"""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from .classify.cli_client import ANTHROPIC_API_KEY_ENV_VAR, cli_client_or_none, is_auth_failure
from .classify.client import (
    EPHEMERAL_CACHE,
    JSON_SCHEMA_FORMAT,
    REFUSAL_STOP_REASON,
    TEXT_BLOCK_TYPE,
    USER_ROLE,
    ModelUnavailableError,
    first_text_block,
    load_anthropic_client,
)

RELEVANCE_MODEL_ID = "claude-haiku-5-5"
RELEVANCE_EFFORT = "low"
RELEVANCE_MAX_TOKENS = 2000
RELEVANCE_TIMEOUT_SECONDS = 10
RELEVANCE_MAX_RETRIES = 0
KEYS_FIELD = "keys"
CHANGE_BODY_MAX_CHARS = 4000
CHANGE_PATHS_MAX = 200
MAX_ERROR_CHARS = 200
NONE_TEXT = "(none)"

DOCS_SYSTEM_PROMPT = (
    "You choose the documents a coding agent should read before starting a task. "
    + "You get the task and a catalog with one document per line: its key, project, title "
    + "and a one-line brief. Prefer few documents: only those clearly about this task. "
    + "Sharing a topic word with the task is not relevance. When nothing is clearly about "
    + "this task, answer none with an empty list. Answer only with keys from the catalog."
)
CHANGE_SYSTEM_PROMPT = (
    "You decide which projects a merged code change belongs to. You get the change's title, "
    + "description and changed paths, and a list of projects with one per line: its key, "
    + "name, title and a one-line brief. A change belongs to a project only when it does "
    + "that project's work. Sharing a word with a project's title is not belonging. None is "
    + "a valid answer: give an empty list. Answer only with keys from the list."
)


@dataclass(frozen=True, slots=True)
class CatalogEntry:
    """One candidate the model may choose: a document (key = doc id) or a project (key = slug)."""

    key: str
    project_name: str
    title: str
    brief: str


class RelevanceJudge(Protocol):
    """Chooses relevant keys from a catalog; an empty tuple means none is relevant."""

    def relevant_docs(self, *, task: str, catalog: Sequence[CatalogEntry]) -> tuple[str, ...]: ...

    def projects_for_change(
        self, *, title: str, body: str, paths: Sequence[str], projects: Sequence[CatalogEntry]
    ) -> tuple[str, ...]: ...


def keys_schema() -> dict[str, object]:
    """The structured answer: the chosen keys."""
    return {
        "type": "object",
        "properties": {KEYS_FIELD: {"type": "array", "items": {"type": "string"}}},
        "required": [KEYS_FIELD],
        "additionalProperties": False,
    }


def _one_line(*, text: str) -> str:
    return " ".join(text.split())


def render_catalog(*, entries: Sequence[CatalogEntry]) -> str:
    """One line per entry with its key, project, title and brief."""
    return "\n".join(
        f"- key: {_one_line(text=entry.key)} | project: {_one_line(text=entry.project_name)}"
        + f" | title: {_one_line(text=entry.title)} | brief: {_one_line(text=entry.brief)}"
        for entry in entries
    )


def docs_prompt(*, task: str, catalog: Sequence[CatalogEntry]) -> str:
    """The user message asking which catalog documents the task needs."""
    return (
        f"Task:\n{task.strip()}\n\n"
        + f"Catalog:\n{render_catalog(entries=catalog)}\n\n"
        + "Which documents should the agent read before starting this task?"
    )


def change_prompt(
    *, title: str, body: str, paths: Sequence[str], projects: Sequence[CatalogEntry]
) -> str:
    """The user message asking which projects a merged change belongs to."""
    shown_paths = "\n".join(paths[:CHANGE_PATHS_MAX]) or NONE_TEXT
    shown_body = body.strip()[:CHANGE_BODY_MAX_CHARS] or NONE_TEXT
    return (
        f"Change title: {_one_line(text=title)}\n\n"
        + f"Description:\n{shown_body}\n\n"
        + f"Changed paths:\n{shown_paths}\n\n"
        + f"Projects:\n{render_catalog(entries=projects)}\n\n"
        + "Which of these projects does this merged change belong to?"
    )


def parse_keys(*, payload: str, allowed: Sequence[str]) -> tuple[str, ...]:
    """The chosen keys in the model's order, without repeats or keys not offered."""
    try:
        chosen = json.loads(payload)[KEYS_FIELD]
    except (json.JSONDecodeError, KeyError, TypeError) as cause:
        raise ModelUnavailableError(
            f"relevance judge returned {payload[:MAX_ERROR_CHARS]!r}"
        ) from cause
    if not isinstance(chosen, list):
        raise ModelUnavailableError(f"relevance judge returned {payload[:MAX_ERROR_CHARS]!r}")
    offered = set(allowed)
    kept: list[str] = []
    for key in chosen:
        if isinstance(key, str) and key in offered and key not in kept:
            kept.append(key)
    if chosen and not kept:
        raise ModelUnavailableError(
            f"relevance judge chose only keys outside the catalog: {payload[:MAX_ERROR_CHARS]!r}"
        )
    return tuple(kept)


def _bounded(*, client: object) -> object:
    """The SDK client with this module's timeout and retry limit, when it takes options."""
    with_options = getattr(client, "with_options", None)
    if with_options is None:
        return client
    return with_options(timeout=RELEVANCE_TIMEOUT_SECONDS, max_retries=RELEVANCE_MAX_RETRIES)


def _command_line_client() -> object | None:
    return cli_client_or_none(timeout_seconds=RELEVANCE_TIMEOUT_SECONDS)


class ModelRelevanceJudge:
    """Asks a fast model, by API key or, failing that, the `claude` login."""

    def __init__(self, *, client: object | None = None) -> None:
        self._client = client

    def relevant_docs(self, *, task: str, catalog: Sequence[CatalogEntry]) -> tuple[str, ...]:
        """Keys of the catalog documents the task needs; () when none is clearly relevant."""
        if not catalog:
            return ()
        return self._choose(
            system_prompt=DOCS_SYSTEM_PROMPT,
            user_prompt=docs_prompt(task=task, catalog=catalog),
            allowed=[entry.key for entry in catalog],
        )

    def projects_for_change(
        self, *, title: str, body: str, paths: Sequence[str], projects: Sequence[CatalogEntry]
    ) -> tuple[str, ...]:
        """Keys of the projects a merged change belongs to; () when it belongs to none."""
        if not projects:
            return ()
        return self._choose(
            system_prompt=CHANGE_SYSTEM_PROMPT,
            user_prompt=change_prompt(title=title, body=body, paths=paths, projects=projects),
            allowed=[entry.key for entry in projects],
        )

    def _ensure_client(self) -> object:
        """The API client when a key is set; otherwise the `claude` command line on its login."""
        if self._client is not None:
            return self._client
        command_line = _command_line_client()
        if not os.environ.get(ANTHROPIC_API_KEY_ENV_VAR):
            if command_line is None:
                raise ModelUnavailableError(f"{ANTHROPIC_API_KEY_ENV_VAR} is not set")
            self._client = command_line
            return self._client
        try:
            self._client = _bounded(client=load_anthropic_client())
        except ModelUnavailableError:
            if command_line is None:
                raise
            self._client = command_line
        except Exception as failure:
            raise ModelUnavailableError(f"cannot create the model client: {failure}") from failure
        return self._client

    def _choose(
        self, *, system_prompt: str, user_prompt: str, allowed: Sequence[str]
    ) -> tuple[str, ...]:
        """One model call; the offered keys it chose. Raises ModelUnavailableError on failure."""
        try:
            response = self._request(system_prompt=system_prompt, user_prompt=user_prompt)
        except ModelUnavailableError:
            raise
        except Exception as failure:
            command_line = _command_line_client() if is_auth_failure(failure=failure) else None
            if command_line is None:
                raise ModelUnavailableError(f"relevance judge failed: {failure}") from failure
            # The key was turned down: use the login for this call and the rest of the run.
            self._client = command_line
            response = self._request(system_prompt=system_prompt, user_prompt=user_prompt)
        if getattr(response, "stop_reason", None) == REFUSAL_STOP_REASON:
            raise ModelUnavailableError("the model declined the relevance check")
        return parse_keys(payload=first_text_block(response=response), allowed=allowed)

    def _request(self, *, system_prompt: str, user_prompt: str) -> object:
        return self._ensure_client().messages.create(  # type: ignore[attr-defined]
            model=RELEVANCE_MODEL_ID,
            max_tokens=RELEVANCE_MAX_TOKENS,
            output_config={
                "effort": RELEVANCE_EFFORT,
                "format": {"type": JSON_SCHEMA_FORMAT, "schema": keys_schema()},
            },
            system=[
                {"type": TEXT_BLOCK_TYPE, "text": system_prompt, "cache_control": EPHEMERAL_CACHE}
            ],
            messages=[{"role": USER_ROLE, "content": user_prompt}],
        )


def default_judge() -> RelevanceJudge:
    """The judge production code uses; tests replace this function."""
    return ModelRelevanceJudge()
