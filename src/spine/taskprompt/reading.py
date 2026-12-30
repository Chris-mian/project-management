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
# A paste that carries an id closes with the same id, which text inside it cannot guess. Both
# tags are matched exactly as they are written around a paste; a variant spelling is plain text.
PASTE_ID = r' id="(?P<paste_id>[^"<>]*)">'
PASTE_OPENER_PATTERN = re.compile("<" + re.escape(TASK_PROMPT_PASTE_TAG) + PASTE_ID, TAG_FLAGS)
PASTE_CLOSER_PATTERN = re.compile("</" + re.escape(TASK_PROMPT_PASTE_TAG) + PASTE_ID, TAG_FLAGS)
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


def is_machine_turn(*, text: str) -> bool:
    """Whether a program wrote this turn: a peer session's message, a notice, an event.

    One such tag anywhere outside a paste is enough: a closing tag quoted inside a peer's message
    cannot be told from the real one, so no part of the turn is read.
    """
    return MACHINE_TURN_PATTERN.search(text) is not None


def _paste_ends(*, text: str) -> dict[str, list[int]]:
    """Where each paste id's closing tags end, in the order they appear."""
    ends: dict[str, list[int]] = {}
    for closer in PASTE_CLOSER_PATTERN.finditer(text):
        ends.setdefault(closer.group("paste_id"), []).append(closer.end())
    return ends


def _block_end(*, text: str, tag: str, after: int) -> int | None:
    """Where the block's last closing tag ends, or None when the block never closes."""
    closers = list(EMBEDDED_CLOSER_PATTERNS[tag].finditer(text, after))
    if not closers:
        return None
    bracket = text.find(">", closers[-1].end())
    return None if bracket < 0 else bracket + 1


def _first_end_after(*, closes: list[int], cursors: dict[str, int], paste_id: str, after: int) -> int | None:
    """Where the first closing tag of `paste_id` past `after` ends, or None.

    `cursors` remembers how far each id's closing tags were read, so the tags are walked once.
    """
    index = cursors.get(paste_id, 0)
    while index < len(closes) and closes[index] <= after:
        index += 1
    cursors[paste_id] = index
    return closes[index] if index < len(closes) else None


def _without_pastes(*, text: str) -> str:
    """`text` with each paste that opens and closes with the same id marked out.

    An opening tag whose id never closes is left in place for `_without_named_blocks`.
    """
    ends = _paste_ends(text=text)
    cursors: dict[str, int] = {}
    kept: list[str] = []
    position = 0
    for opener in PASTE_OPENER_PATTERN.finditer(text):
        if opener.start() < position:
            continue
        paste_id = opener.group("paste_id")
        end = _first_end_after(
            closes=ends.get(paste_id, []), cursors=cursors, paste_id=paste_id, after=opener.end()
        )
        if end is None:
            continue
        kept += [text[position : opener.start()], TASK_PROMPT_BLOCK_MARK]
        position = end
    return "".join([*kept, text[position:]])


def _without_named_blocks(*, text: str) -> str:
    """`text` with each remaining paste or reminder marked out.

    Such a block runs from its first opening tag to the last closing tag of that name, so a
    closing tag quoted inside it does not end it early. With no closing tag it runs to the end.
    Words typed between two such blocks are lost with them: the text alone cannot tell two
    blocks from one block that quotes a closing tag. A paste whose opening tag carries an id
    here was cut short, since its own closing tag is missing, so it runs to the end as well.
    """
    while (opener := EMBEDDED_OPENER_PATTERN.search(text)) is not None:
        cut_short = PASTE_OPENER_PATTERN.match(text, opener.start()) is not None
        tag = opener.group("tag").lower()
        end = None if cut_short else _block_end(text=text, tag=tag, after=opener.end())
        tail = "" if end is None else text[end:]
        text = text[: opener.start()] + TASK_PROMPT_BLOCK_MARK + tail
    return text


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
    unpasted = _without_pastes(text=prompt)
    if is_machine_turn(text=unpasted):
        return PromptReading()
    for prefix, source in TASK_PROMPT_CAPTURE_PREFIXES.items():
        text = _after_prefix(prompt=prompt, prefix=prefix)
        if text is not None:
            return PromptReading(capture_source=source, capture_text=text)
    flat = _flat_lower(text=_without_named_blocks(text=unpasted))
    confusion = next((phrase for phrase in TASK_PROMPT_CONFUSION_PHRASES if phrase in flat), None)
    return PromptReading(
        feedback_text=_after_prefix(prompt=prompt, prefix=TASK_PROMPT_FEEDBACK_PREFIX),
        asks_rewrite=prompt.strip() == TASK_PROMPT_REWRITE_TRIGGER,
        confusion_phrase=confusion,
        is_go=_is_go(flat=flat),
        waives=TASK_PROMPT_WAIVE_PHRASE in flat,
    )
