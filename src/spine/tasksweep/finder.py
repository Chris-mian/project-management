"""Asks the model which of Chris's sentences are wants with no task yet.

Uses the classifier's client loading, model and call shape (`spine.classify.client`). The
client is injected so tests use a fake.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass

from ..classify.cli_client import cli_client_or_none, is_auth_failure
from ..classify.client import (
    ADAPTIVE_THINKING,
    EPHEMERAL_CACHE,
    JSON_SCHEMA_FORMAT,
    REFUSAL_STOP_REASON,
    TEXT_BLOCK_TYPE,
    USER_ROLE,
    ClassifierRefusedError,
    ModelUnavailableError,
    first_text_block,
    load_anthropic_client,
)
from ..constants import CLASSIFIER_EFFORT, CLASSIFIER_MAX_TOKENS, CLASSIFIER_MODEL_ID
from .constants import MAX_SENTENCE_CHARS, MAX_TITLE_CHARS
from .memory import TRAILING_PUNCTUATION
from .transcripts import TypedMessage

ANTHROPIC_API_KEY_ENV_VAR = "ANTHROPIC_API_KEY"
WANTS_FIELD = "wants"
MESSAGE_ID_FIELD = "message_id"
SENTENCE_FIELD = "sentence"
TITLE_FIELD = "title"
SHORT_ID_PREFIX = "m"

SYSTEM_PROMPT = (
    "You read messages one person (Chris) typed to a coding assistant during one session.\n"
    + "Find sentences where Chris states something he wants done later that is NOT the "
    + "session's main request and NOT already one of his existing tasks.\n"
    + "Count: 'we should also fix X', 'remind me to Y', 'later I want Z', 'need to look "
    + "into W at some point', a follow-up he names but defers.\n"
    + "Do not count: instructions for the current work, questions, approvals ('go', "
    + "'yes'), complaints with no action, anything the assistant is asked to do now, "
    + "anything that matches an existing task even loosely.\n"
    + "Copy each sentence exactly as Chris typed it, character for character. Give each a "
    + "short imperative title. Return an empty list when there is none; most messages "
    + "have none."
)


@dataclass(frozen=True, slots=True)
class Want:
    """A sentence the model judged to be a deferred want, tied to the message it came from."""

    message: TypedMessage
    sentence: str
    title: str


def wants_schema() -> dict[str, object]:
    """JSON schema for the model's answer."""
    entry = {
        "type": "object",
        "properties": {
            MESSAGE_ID_FIELD: {"type": "string"},
            SENTENCE_FIELD: {"type": "string"},
            TITLE_FIELD: {"type": "string"},
        },
        "required": [MESSAGE_ID_FIELD, SENTENCE_FIELD, TITLE_FIELD],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {WANTS_FIELD: {"type": "array", "items": entry}},
        "required": [WANTS_FIELD],
        "additionalProperties": False,
    }


def build_user_prompt(
    *,
    main_request: str,
    messages: Sequence[TypedMessage],
    existing_titles: Sequence[str],
) -> tuple[str, dict[str, TypedMessage]]:
    """The user turn as JSON, and the short id given to each message."""
    by_short_id = {
        f"{SHORT_ID_PREFIX}{index}": message for index, message in enumerate(messages, 1)
    }
    payload = {
        "main_request": main_request,
        "existing_tasks": list(existing_titles),
        "messages": [
            {"id": short_id, "text": message.text} for short_id, message in by_short_id.items()
        ],
    }
    return json.dumps(payload, ensure_ascii=False), by_short_id


def _span_pattern(*, words: Sequence[str]) -> re.Pattern[str]:
    """The words in order, any whitespace between them, case ignored, not inside a word."""
    body = r"\s+".join(re.escape(word) for word in words)
    start = r"(?<!\w)" if re.match(r"\w", words[0]) else ""
    end = r"(?!\w)" if re.search(r"\w$", words[-1]) else ""
    return re.compile(f"{start}{body}{end}", re.IGNORECASE)


def matching_span(*, sentence: str, text: str) -> str | None:
    """The part of `text` that says `sentence`, word for word, with its spacing collapsed.

    Case and the amount of whitespace may differ; the match may not start or end inside a
    word. End punctuation the model added or dropped is tolerated. None when it is absent.
    """
    candidates = (sentence, sentence.strip(TRAILING_PUNCTUATION))
    for candidate in candidates:
        words = candidate.split()
        if not words:
            continue
        match = _span_pattern(words=words).search(text)
        if match is not None:
            return " ".join(match.group(0).split())
    return None


def _parse_want(*, entry: object, by_short_id: dict[str, TypedMessage]) -> Want | None:
    if not isinstance(entry, dict):
        return None
    message = by_short_id.get(str(entry.get(MESSAGE_ID_FIELD, "")))
    sentence = " ".join(str(entry.get(SENTENCE_FIELD, "")).split())
    if message is None or not sentence or len(sentence) > MAX_SENTENCE_CHARS:
        return None
    said = matching_span(sentence=sentence, text=message.text)
    if said is None:
        return None
    title = " ".join(str(entry.get(TITLE_FIELD, "")).split())[:MAX_TITLE_CHARS]
    return Want(message=message, sentence=said, title=title or said[:MAX_TITLE_CHARS])


def parse_wants(*, payload: str, by_short_id: dict[str, TypedMessage]) -> tuple[Want, ...]:
    """Wants from the model's JSON. Drops any whose sentence is not in the message it names."""
    try:
        decoded = json.loads(payload)
    except json.JSONDecodeError as cause:
        raise ModelUnavailableError(f"sweep model returned invalid json: {cause}") from cause
    entries = decoded.get(WANTS_FIELD, []) if isinstance(decoded, dict) else []
    parsed = (_parse_want(entry=entry, by_short_id=by_short_id) for entry in entries)
    return tuple(want for want in parsed if want is not None)


class WantFinder:
    """One model call per batch of a session's messages."""

    def __init__(self, *, client: object | None = None) -> None:
        self._client = client

    def _ensure_client(self) -> object:
        """The API client when a key is set; otherwise the `claude` command line on its login."""
        if self._client is None:
            command_line = cli_client_or_none()
            if os.environ.get(ANTHROPIC_API_KEY_ENV_VAR):
                try:
                    self._client = load_anthropic_client()
                except ModelUnavailableError:
                    if command_line is None:
                        raise
                    self._client = command_line
            elif command_line is None:
                raise ModelUnavailableError(f"no {ANTHROPIC_API_KEY_ENV_VAR} set")
            else:
                self._client = command_line
        return self._client

    def _create(self, *, user_prompt: str) -> object:
        try:
            return self._request(user_prompt=user_prompt)
        except ModelUnavailableError:
            raise
        except Exception as failure:
            command_line = cli_client_or_none() if is_auth_failure(failure=failure) else None
            if command_line is None:
                raise ModelUnavailableError(
                    f"sweep model call failed: {type(failure).__name__}: {failure}"
                ) from failure
            # The key was turned down: use the login for this call and the rest of the run.
            self._client = command_line
            return self._request(user_prompt=user_prompt)

    def _request(self, *, user_prompt: str) -> object:
        return self._ensure_client().messages.create(  # type: ignore[attr-defined]
            model=CLASSIFIER_MODEL_ID,
            max_tokens=CLASSIFIER_MAX_TOKENS,
            thinking=ADAPTIVE_THINKING,
            output_config={
                "effort": CLASSIFIER_EFFORT,
                "format": {"type": JSON_SCHEMA_FORMAT, "schema": wants_schema()},
            },
            system=[
                {
                    "type": TEXT_BLOCK_TYPE,
                    "text": SYSTEM_PROMPT,
                    "cache_control": EPHEMERAL_CACHE,
                }
            ],
            messages=[{"role": USER_ROLE, "content": user_prompt}],
        )

    def find(
        self,
        *,
        main_request: str,
        messages: Sequence[TypedMessage],
        existing_titles: Sequence[str],
    ) -> tuple[Want, ...]:
        """Wants among `messages`. Raises ModelUnavailableError or ClassifierRefusedError."""
        if not messages:
            return ()
        user_prompt, by_short_id = build_user_prompt(
            main_request=main_request, messages=messages, existing_titles=existing_titles
        )
        response = self._create(user_prompt=user_prompt)
        if getattr(response, "stop_reason", None) == REFUSAL_STOP_REASON:
            raise ClassifierRefusedError("sweep model declined this batch")
        return parse_wants(payload=first_text_block(response=response), by_short_id=by_short_id)
