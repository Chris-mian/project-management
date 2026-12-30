"""What a prompt asks the task ledger to do, decided from its words alone (no I/O)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..constants import (
    TASK_PROMPT_BLOCK_MARK,
    TASK_PROMPT_CAPTURE_PREFIXES,
    TASK_PROMPT_CONFUSION_PHRASES,
    TASK_PROMPT_EMBEDDED_TAGS,
    TASK_PROMPT_FEEDBACK_PREFIX,
    TASK_PROMPT_GO_PHRASES,
    TASK_PROMPT_MACHINE_TURN_TAGS,
    TASK_PROMPT_PASTE_CLOSER,
    TASK_PROMPT_PASTE_TAG,
    TASK_PROMPT_REWRITE_TRIGGER,
    TASK_PROMPT_WAIVE_PHRASE,
)

# Patterns stop at the tag name and never look for the closing `>`, so a prompt full of
# unfinished tags is still read in one pass.
TAG_END = r"(?![\w-])"
# ASCII only: a look-alike letter in a tag name must not match.
TAG_FLAGS = re.IGNORECASE | re.ASCII
MACHINE_TURN_PATTERN = re.compile(
    "<(?:" + "|".join(re.escape(tag) for tag in TASK_PROMPT_MACHINE_TURN_TAGS) + ")" + TAG_END,
    TAG_FLAGS,
)
EMBEDDED_OPENER_PATTERN = re.compile(
    "<(?P<tag>" + "|".join(re.escape(tag) for tag in TASK_PROMPT_EMBEDDED_TAGS) + ")" + TAG_END,
    TAG_FLAGS,
)
PASTE_OPENER_PATTERN = re.compile(
    "<" + re.escape(TASK_PROMPT_PASTE_TAG) + r'\s+id="(?P<paste_id>[^"<>]*)"\s*>', TAG_FLAGS
)
EMBEDDED_CLOSER_PATTERNS: dict[str, re.Pattern[str]] = {
    tag: re.compile("</" + re.escape(tag) + TAG_END, TAG_FLAGS)
    for tag in TASK_PROMPT_EMBEDDED_TAGS
}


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


def is_machine_turn(*, prompt: str) -> bool:
    """Whether a program wrote this turn: a peer session's message, a notice, an event.

    One such tag anywhere is enough: a closing tag quoted inside a peer's message cannot be told
    from the real one, so no part of the turn is read.
    """
    return MACHINE_TURN_PATTERN.search(prompt) is not None


def _block_end(*, text: str, tag: str, after: int) -> int | None:
    """Where the block's last closing tag ends, or None when the block never closes."""
    closers = list(EMBEDDED_CLOSER_PATTERNS[tag].finditer(text, after))
    if not closers:
        return None
    bracket = text.find(">", closers[-1].end())
    return None if bracket < 0 else bracket + 1


def _without_pastes(*, text: str) -> str:
    """`text` with each paste that carries an id, up to the closing tag with that id, marked out.

    A paste whose closing tag is missing runs to the end.
    """
    kept: list[str] = []
    position = 0
    while (opener := PASTE_OPENER_PATTERN.search(text, position)) is not None:
        kept += [text[position : opener.start()], TASK_PROMPT_BLOCK_MARK]
        closer = TASK_PROMPT_PASTE_CLOSER.format(paste_id=opener.group("paste_id"))
        closed_at = text.find(closer, opener.end())
        if closed_at < 0:
            return "".join(kept)
        position = closed_at + len(closer)
    return "".join([*kept, text[position:]])


def _without_named_blocks(*, text: str) -> str:
    """`text` with each block that carries no id marked out.

    Such a block runs from its first opening tag to the last closing tag of that name, so a
    closing tag quoted inside it does not end it early. With no closing tag it runs to the end.
    """
    while (opener := EMBEDDED_OPENER_PATTERN.search(text)) is not None:
        end = _block_end(text=text, tag=opener.group("tag").lower(), after=opener.end())
        tail = "" if end is None else text[end:]
        text = text[: opener.start()] + TASK_PROMPT_BLOCK_MARK + tail
    return text


def typed_text(*, prompt: str) -> str:
    """The prompt with each paste or reminder replaced by a mark that matches no phrase.

    Pastes with an id go first: their ends are certain, so a closing tag quoted inside one
    cannot end a block that started before it.
    """
    return _without_named_blocks(text=_without_pastes(text=prompt))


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
    """Decide what the prompt asks for. Prefixes and phrases ignore case.

    A turn a program wrote asks for nothing. A capture or card feedback keeps a paste that
    follows its prefix; a go, a waiver and a confusion phrase are never read from inside one.
    """
    if is_machine_turn(prompt=prompt):
        return PromptReading()
    for prefix, source in TASK_PROMPT_CAPTURE_PREFIXES.items():
        text = _after_prefix(prompt=prompt, prefix=prefix)
        if text is not None:
            return PromptReading(capture_source=source, capture_text=text)
    flat = _flat_lower(text=typed_text(prompt=prompt))
    confusion = next((phrase for phrase in TASK_PROMPT_CONFUSION_PHRASES if phrase in flat), None)
    return PromptReading(
        feedback_text=_after_prefix(prompt=prompt, prefix=TASK_PROMPT_FEEDBACK_PREFIX),
        asks_rewrite=prompt.strip() == TASK_PROMPT_REWRITE_TRIGGER,
        confusion_phrase=confusion,
        is_go=_is_go(flat=flat),
        waives=TASK_PROMPT_WAIVE_PHRASE in flat,
    )
