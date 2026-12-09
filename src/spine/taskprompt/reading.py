"""What a prompt asks the task ledger to do, decided from its words alone (no I/O)."""

from __future__ import annotations

from dataclasses import dataclass

from ..constants import (
    TASK_PROMPT_CAPTURE_PREFIXES,
    TASK_PROMPT_CONFUSION_PHRASES,
    TASK_PROMPT_FEEDBACK_PREFIX,
    TASK_PROMPT_GO_PHRASES,
    TASK_PROMPT_REWRITE_TRIGGER,
    TASK_PROMPT_WAIVE_PHRASE,
)


@dataclass(frozen=True, slots=True)
class PromptReading:
    """The ledger actions one prompt carries.

    A capture (`later:`, `track:`, `missed:`) stops the prompt, so when `capture_source` is
    set the other fields are left at their defaults.
    """

    capture_source: str | None = None
    capture_text: str = ""
    feedback_text: str | None = None
    asks_rewrite: bool = False
    confusion_phrase: str | None = None
    is_go: bool = False
    waives: bool = False

    @property
    def asked_about_trigger(self) -> str | None:
        """What to record in the asked-about file, or None when the reply was not questioned."""
        if self.asks_rewrite:
            return TASK_PROMPT_REWRITE_TRIGGER
        return self.confusion_phrase


def _flat_lower(*, text: str) -> str:
    return " ".join(text.lower().split())


def _after_prefix(*, prompt: str, prefix: str) -> str | None:
    """The text after `prefix` (case ignored, leading space allowed), or None."""
    stripped = prompt.lstrip()
    if not stripped.lower().startswith(prefix):
        return None
    return stripped[len(prefix) :].strip()


def _is_go(*, flat: str) -> bool:
    """`go`, `go ahead`, `yes go`, `approved`, alone or followed by more text."""
    for phrase in TASK_PROMPT_GO_PHRASES:
        if flat == phrase:
            return True
        if flat.startswith(phrase) and not flat[len(phrase)].isalnum():
            return True
    return False


def read_prompt(*, prompt: str) -> PromptReading:
    """Decide what the prompt asks for. Prefixes and phrases ignore case."""
    for prefix, source in TASK_PROMPT_CAPTURE_PREFIXES.items():
        text = _after_prefix(prompt=prompt, prefix=prefix)
        if text is not None:
            return PromptReading(capture_source=source, capture_text=text)
    flat = _flat_lower(text=prompt)
    confusion = next((phrase for phrase in TASK_PROMPT_CONFUSION_PHRASES if phrase in flat), None)
    return PromptReading(
        feedback_text=_after_prefix(prompt=prompt, prefix=TASK_PROMPT_FEEDBACK_PREFIX),
        asks_rewrite=prompt.strip() == TASK_PROMPT_REWRITE_TRIGGER,
        confusion_phrase=confusion,
        is_go=_is_go(flat=flat),
        waives=TASK_PROMPT_WAIVE_PHRASE in flat,
    )
