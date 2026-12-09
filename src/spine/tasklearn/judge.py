"""Whether a new correction says the same thing as one already filed: a model judgment.

Uses the document classifier's client loader, model and effort. Every failure (no key, no SDK,
an API error, a refusal, an unreadable answer) surfaces as ModelUnavailableError or
ClassifierRefusedError, so the caller files the correction without promoting anything.
"""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from typing import Protocol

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
from .constants import ANTHROPIC_API_KEY_ENV_VAR, JUDGE_NO_MATCH

MATCH_FIELD = "match"
JUDGE_SYSTEM_PROMPT = (
    "You compare corrections a person made to task cards of one kind of task. "
    + "Decide whether the new correction asks for the same thing as one of the earlier "
    + "corrections: the same rule, even when worded differently. Two corrections about the "
    + "same topic that ask for different things are not the same. Answer with the number of "
    + f"the earlier correction that matches, or {JUDGE_NO_MATCH} when none does."
)


class SameCorrectionJudge(Protocol):
    """Picks the earlier correction a new one repeats, if any."""

    def same_as(self, *, kind: str, correction: str, earlier: Sequence[str]) -> int | None:
        """Index into `earlier` of the correction that says the same thing, or None."""
        ...


def match_schema() -> dict[str, object]:
    return {
        "type": "object",
        "properties": {MATCH_FIELD: {"type": "integer"}},
        "required": [MATCH_FIELD],
        "additionalProperties": False,
    }


def judge_prompt(*, kind: str, correction: str, earlier: Sequence[str]) -> str:
    numbered = "\n".join(f"{number}. {text}" for number, text in enumerate(earlier, start=1))
    return (
        f"Kind of task: {kind}\n\n"
        + f"Earlier corrections:\n{numbered}\n\n"
        + f"New correction:\n{correction}\n"
    )


def parse_match(*, payload: str, count: int) -> int | None:
    """The 0-based index the model chose, or None for no match or a number out of range."""
    try:
        decoded = json.loads(payload)
        number = int(decoded[MATCH_FIELD])
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as cause:
        raise ModelUnavailableError(f"same-correction check returned {payload!r}") from cause
    if number == JUDGE_NO_MATCH or not 1 <= number <= count:
        return None
    return number - 1


class ModelCorrectionJudge:
    """Asks the classifier model, by API key or, failing that, the `claude` login."""

    def __init__(self, *, client: object | None = None) -> None:
        self._client = client

    def _ensure_client(self) -> object:
        """The API client when a key is set; otherwise the `claude` command line on its login."""
        if self._client is None:
            command_line = cli_client_or_none()
            if not os.environ.get(ANTHROPIC_API_KEY_ENV_VAR):
                if command_line is None:
                    raise ModelUnavailableError(f"{ANTHROPIC_API_KEY_ENV_VAR} is not set")
                self._client = command_line
                return self._client
            try:
                self._client = load_anthropic_client()
            except ModelUnavailableError:
                if command_line is None:
                    raise
                self._client = command_line
            except Exception as failure:
                raise ModelUnavailableError(f"cannot create the model client: {failure}") from failure
        return self._client

    def same_as(self, *, kind: str, correction: str, earlier: Sequence[str]) -> int | None:
        if not earlier:
            return None
        try:
            response = self._request(kind=kind, correction=correction, earlier=earlier)
        except ModelUnavailableError:
            raise
        except Exception as failure:
            command_line = cli_client_or_none() if is_auth_failure(failure=failure) else None
            if command_line is None:
                raise ModelUnavailableError(f"same-correction check failed: {failure}") from failure
            # The key was turned down: use the login for this call and the rest of the run.
            self._client = command_line
            response = self._request(kind=kind, correction=correction, earlier=earlier)
        if getattr(response, "stop_reason", None) == REFUSAL_STOP_REASON:
            raise ClassifierRefusedError("the model declined the same-correction check")
        return parse_match(payload=first_text_block(response=response), count=len(earlier))

    def _request(self, *, kind: str, correction: str, earlier: Sequence[str]) -> object:
        return self._ensure_client().messages.create(  # type: ignore[attr-defined]
            model=CLASSIFIER_MODEL_ID,
            max_tokens=CLASSIFIER_MAX_TOKENS,
            thinking=ADAPTIVE_THINKING,
            output_config={
                "effort": CLASSIFIER_EFFORT,
                "format": {"type": JSON_SCHEMA_FORMAT, "schema": match_schema()},
            },
            system=[
                {
                    "type": TEXT_BLOCK_TYPE,
                    "text": JUDGE_SYSTEM_PROMPT,
                    "cache_control": EPHEMERAL_CACHE,
                }
            ],
            messages=[
                {
                    "role": USER_ROLE,
                    "content": judge_prompt(
                        kind=kind, correction=correction, earlier=earlier
                    ),
                }
            ],
        )
