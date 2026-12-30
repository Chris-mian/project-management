"""One model call that turns a milestone's facts into the lead's plan."""

from __future__ import annotations

import json

from ..classify.client import (
    ADAPTIVE_THINKING,
    JSON_SCHEMA_FORMAT,
    TEXT_BLOCK_TYPE,
    USER_ROLE,
    ModelUnavailableError,
    first_text_block,
    load_anthropic_client,
)
from ..constants import (
    LEAD_EFFORT,
    LEAD_MANIFEST_VERSION,
    LEAD_MAX_TOKENS,
    LEAD_MODEL_ID,
)
from .facts import MilestoneFacts
from .manifest import USABLE_KINDS, USABLE_SIZES, ManifestError, manifest_from_dict
from .model import SECTIONS, LeadPlan
from .prompt import LEAD_SYSTEM, lead_prompt

SUMMARY_FIELD = "summary"
TASKS_FIELD = "tasks"
TEXT_SCHEMA = {"type": "string"}


class PlanResponseError(ValueError):
    """The model's answer is not a usable plan."""


def _object_schema(*, properties: dict[str, object]) -> dict[str, object]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def _task_schema() -> dict[str, object]:
    return _object_schema(
        properties={
            "key": TEXT_SCHEMA,
            "title": TEXT_SCHEMA,
            "kind": {"type": "string", "enum": list(USABLE_KINDS)},
            "size": {"type": "string", "enum": list(USABLE_SIZES)},
            "order": {"type": "integer"},
            "depends_on": {"type": "array", "items": TEXT_SCHEMA},
            "ticket": TEXT_SCHEMA,
            "card": TEXT_SCHEMA,
        }
    )


def plan_schema() -> dict[str, object]:
    """Structured output shape for one plan."""
    sections = {
        name: {
            "type": "array",
            "items": _object_schema(properties={column: TEXT_SCHEMA for column in columns}),
        }
        for name, _, columns in SECTIONS
    }
    return _object_schema(
        properties={
            SUMMARY_FIELD: TEXT_SCHEMA,
            **sections,
            TASKS_FIELD: {"type": "array", "items": _task_schema()},
        }
    )


def check_shape(*, value: object, schema: dict[str, object], where: str) -> None:
    """Refuse an object whose keys are not exactly the schema's, at every level of the plan."""
    if schema.get("type") == "array":
        for index, item in enumerate(value if isinstance(value, list) else ()):
            check_shape(value=item, schema=schema["items"], where=f"{where}[{index}]")
        return
    if schema.get("type") != "object":
        return
    if not isinstance(value, dict):
        raise PlanResponseError(f"{where} must be an object")
    expected = set(schema["properties"])
    if set(value) != expected:
        missing = sorted(expected - set(value))
        extra = sorted(set(value) - expected)
        raise PlanResponseError(f"{where} keys differ: missing {missing}, unexpected {extra}")
    for key, inner in schema["properties"].items():
        check_shape(value=value[key], schema=inner, where=f"{where}.{key}")


def _encodable(*, text: str, where: str) -> str:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError as cause:
        raise PlanResponseError(f"{where} holds text that cannot be written") from cause
    return text


def _cell(*, entry: object, name: str, column: str) -> str:
    value = entry.get(column) if isinstance(entry, dict) else None
    if not isinstance(value, str):
        raise PlanResponseError(f"{name}.{column} must be text in every entry")
    return " ".join(_encodable(text=value, where=f"{name}.{column}").split())


def _section_rows(*, decoded: dict[str, object], name: str, columns: tuple[str, ...]):
    """Every entry of one section with some text in it; a wholly blank entry is left out."""
    entries = decoded.get(name)
    if not isinstance(entries, list):
        raise PlanResponseError(f"{name} must be a list")
    rows = (
        tuple(_cell(entry=entry, name=name, column=column) for column in columns)
        for entry in entries
    )
    return tuple(row for row in rows if any(row))


def _summary(*, decoded: dict[str, object]) -> str:
    summary = decoded.get(SUMMARY_FIELD)
    if not isinstance(summary, str):
        raise PlanResponseError("summary must be text")
    return _encodable(text=summary, where="summary").strip()


def parse_plan(*, payload: str, facts: MilestoneFacts) -> LeadPlan:
    """The plan from the model's JSON, with its manifest checked."""
    try:
        decoded = json.loads(payload)
    except (ValueError, RecursionError) as cause:
        raise PlanResponseError(f"the plan is not JSON: {cause}") from cause
    check_shape(value=decoded, schema=plan_schema(), where="plan")
    try:
        manifest = manifest_from_dict(
            payload={
                "version": LEAD_MANIFEST_VERSION,
                "project": facts.project_slug,
                "milestone": facts.key,
                "tasks": decoded.get(TASKS_FIELD),
            }
        )
    except ManifestError as cause:
        raise PlanResponseError(f"the plan's tasks do not form a manifest: {cause}") from cause
    return LeadPlan(
        project=facts.project_slug,
        milestone=facts.key,
        milestone_title=facts.title,
        summary=_summary(decoded=decoded),
        sections=tuple(
            (name, _section_rows(decoded=decoded, name=name, columns=columns))
            for name, _, columns in SECTIONS
        ),
        manifest=manifest,
    )


class AnthropicLead:
    """Plans a milestone with one model request, never retried; the client is injectable."""

    def __init__(self, *, client: object | None = None) -> None:
        self._client = client

    def _ensure_client(self) -> object:
        if self._client is None:
            client = load_anthropic_client()
            with_options = getattr(client, "with_options", None)
            self._client = with_options(max_retries=0) if callable(with_options) else client
        return self._client

    def plan(self, *, facts: MilestoneFacts) -> LeadPlan:
        """The plan for the milestone these facts describe."""
        try:
            response = self._ensure_client().messages.create(
                model=LEAD_MODEL_ID,
                max_tokens=LEAD_MAX_TOKENS,
                thinking=ADAPTIVE_THINKING,
                output_config={
                    "effort": LEAD_EFFORT,
                    "format": {"type": JSON_SCHEMA_FORMAT, "schema": plan_schema()},
                },
                system=[{"type": TEXT_BLOCK_TYPE, "text": LEAD_SYSTEM}],
                messages=[{"role": USER_ROLE, "content": lead_prompt(facts=facts)}],
            )
        except ModelUnavailableError:
            raise
        except Exception as cause:
            raise ModelUnavailableError(f"lead plan call failed: {cause}") from cause
        return parse_plan(payload=first_text_block(response=response), facts=facts)
