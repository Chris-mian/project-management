"""This turn's tool calls, read from the tail of a Claude Code transcript.

A transcript is JSONL, one entry per line, and can run to many megabytes. The reader seeks
to the end and walks backwards in chunks until it reaches the user message that opened the
turn, so a Stop hook never loads the whole file.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .limits import (
    STOP_FEEDBACK_PREFIX,
    TRANSCRIPT_TAIL_CHUNK_BYTES,
    TRANSCRIPT_TAIL_MAX_BYTES,
)

ENTRY_TYPE_USER = "user"
ENTRY_TYPE_ASSISTANT = "assistant"
BLOCK_TYPE_TOOL_USE = "tool_use"
BLOCK_TYPE_TOOL_RESULT = "tool_result"
BLOCK_TYPE_TEXT = "text"


@dataclass(frozen=True)
class TurnTail:
    """What the tail of a transcript says about the current turn.

    `started_at` and `turn_id` are None when the user message that opened the turn was not
    found within the byte budget; `tool_calls` is then a lower bound.
    """

    tool_calls: int
    started_at: datetime | None
    turn_id: str | None

    @property
    def found_start(self) -> bool:
        return self.started_at is not None


EMPTY_TURN = TurnTail(tool_calls=0, started_at=None, turn_id=None)


def parse_stamp(*, value: object) -> datetime | None:
    """An ISO timestamp as an aware datetime, or None. A naive one is taken as local time."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        stamp = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return stamp if stamp.tzinfo is not None else stamp.astimezone()


def _content_blocks(*, entry: dict) -> list:
    message = entry.get("message")
    if not isinstance(message, dict):
        return []
    content = message.get("content")
    return content if isinstance(content, list) else []


def _entry_text(*, entry: dict) -> str:
    message = entry.get("message")
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(block.get("text") or "")
            for block in content
            if isinstance(block, dict) and block.get("type") == BLOCK_TYPE_TEXT
        )
    return ""


def opens_turn(*, entry: dict) -> bool:
    """True for a user entry that starts a turn; tool results, injected context and Stop
    feedback continue the turn instead."""
    if entry.get("type") != ENTRY_TYPE_USER:
        return False
    if entry.get("isMeta") or entry.get("isCompactSummary") or "toolUseResult" in entry:
        return False
    if any(
        isinstance(block, dict) and block.get("type") == BLOCK_TYPE_TOOL_RESULT
        for block in _content_blocks(entry=entry)
    ):
        return False
    return not _entry_text(entry=entry).lstrip().startswith(STOP_FEEDBACK_PREFIX)


class _TurnCounter:
    """Fed transcript lines newest first; stops at the line that opened the turn."""

    def __init__(self) -> None:
        self.tool_use_ids: set[str] = set()
        self.anonymous_tool_uses = 0
        self.started_at: datetime | None = None
        self.turn_id: str | None = None

    def feed(self, *, raw: bytes) -> bool:
        """Count one line. Returns True once the turn's opening message has been seen."""
        line = raw.strip()
        if not line:
            return False
        try:
            entry = json.loads(line)
        except ValueError:
            return False
        if not isinstance(entry, dict) or entry.get("isSidechain") is True:
            return False
        if entry.get("type") == ENTRY_TYPE_ASSISTANT:
            self._count_tool_uses(entry=entry)
            return False
        if opens_turn(entry=entry):
            self.started_at = parse_stamp(value=entry.get("timestamp"))
            turn_id = entry.get("uuid") or entry.get("timestamp")
            self.turn_id = str(turn_id) if turn_id else None
            return True
        return False

    def _count_tool_uses(self, *, entry: dict) -> None:
        for block in _content_blocks(entry=entry):
            if not isinstance(block, dict) or block.get("type") != BLOCK_TYPE_TOOL_USE:
                continue
            block_id = block.get("id")
            if isinstance(block_id, str) and block_id:
                self.tool_use_ids.add(block_id)
            else:
                self.anonymous_tool_uses += 1

    def result(self) -> TurnTail:
        return TurnTail(
            tool_calls=len(self.tool_use_ids) + self.anonymous_tool_uses,
            started_at=self.started_at,
            turn_id=self.turn_id,
        )


def read_turn_tail(
    *,
    transcript_path: Path,
    max_bytes: int = TRANSCRIPT_TAIL_MAX_BYTES,
    chunk_bytes: int = TRANSCRIPT_TAIL_CHUNK_BYTES,
) -> TurnTail:
    """Count this turn's tool calls by reading the transcript backwards from its end.

    Reads at most `max_bytes`. A missing or unreadable file is an empty turn.
    """
    counter = _TurnCounter()
    try:
        handle = transcript_path.open("rb")
    except OSError:
        return EMPTY_TURN
    with handle:
        position = handle.seek(0, os.SEEK_END)
        carry = b""
        read_total = 0
        while position > 0 and read_total < max_bytes:
            size = min(chunk_bytes, position, max_bytes - read_total)
            position -= size
            handle.seek(position)
            block = handle.read(size) + carry
            read_total += size
            lines = block.split(b"\n")
            # The first piece may be the end of a line that starts in an earlier chunk.
            carry = lines.pop(0) if position > 0 else b""
            for raw in reversed(lines):
                if counter.feed(raw=raw):
                    return counter.result()
    return counter.result()
