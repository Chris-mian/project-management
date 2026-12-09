"""The last assistant reply, read from the tail of a Claude Code transcript (JSONL)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

# Only the end of the transcript is read; a long session's file runs to many megabytes.
TRANSCRIPT_TAIL_BYTES = 262_144
ENTRY_TYPE_USER = "user"
ENTRY_TYPE_ASSISTANT = "assistant"
BLOCK_TYPE_TEXT = "text"
BLOCK_TYPE_THINKING = "thinking"


@dataclass(frozen=True, slots=True)
class _EntryVerdict:
    """How one transcript entry bears on the last reply."""

    is_skipped: bool = False
    texts: tuple[str, ...] = ()
    is_reply_boundary: bool = False


SKIPPED = _EntryVerdict(is_skipped=True)
BOUNDARY = _EntryVerdict(is_reply_boundary=True)


def _tail_lines(*, path: Path) -> list[str]:
    with path.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        start = max(0, handle.tell() - TRANSCRIPT_TAIL_BYTES)
        handle.seek(start)
        tail_bytes = handle.read()
    lines = tail_bytes.decode("utf-8", errors="replace").splitlines()
    # A tail that starts mid-file starts mid-line; that first piece is not JSON.
    return lines[1:] if start > 0 else lines


def _content_blocks(*, entry: dict) -> list[dict]:
    message = entry.get("message")
    if not isinstance(message, dict):
        return []
    content = message.get("content")
    if isinstance(content, str):
        return [{"type": BLOCK_TYPE_TEXT, "text": content}]
    if isinstance(content, list):
        return [block for block in content if isinstance(block, dict)]
    return []


def _judge(*, line: str) -> _EntryVerdict:
    """Skip non-message lines and thinking; assistant text is reply; anything else ends it."""
    try:
        entry = json.loads(line)
    except ValueError:
        return SKIPPED
    if not isinstance(entry, dict) or entry.get("type") not in (
        ENTRY_TYPE_USER,
        ENTRY_TYPE_ASSISTANT,
    ):
        return SKIPPED
    if entry.get("type") == ENTRY_TYPE_USER:
        return BOUNDARY
    blocks = [
        block for block in _content_blocks(entry=entry) if block.get("type") != BLOCK_TYPE_THINKING
    ]
    if not blocks:
        return SKIPPED
    texts = tuple(
        str(block.get("text") or "") for block in blocks if block.get("type") == BLOCK_TYPE_TEXT
    )
    return _EntryVerdict(texts=texts, is_reply_boundary=len(texts) < len(blocks))


def last_assistant_reply(*, transcript_path: Path) -> str:
    """Text of the last assistant reply (the text after its last tool call), or ""."""
    if not transcript_path.is_file():
        return ""
    collected: list[str] = []
    for line in reversed(_tail_lines(path=transcript_path)):
        verdict = _judge(line=line)
        if verdict.is_skipped:
            continue
        collected.extend(reversed(verdict.texts))
        if verdict.is_reply_boundary and collected:
            break
    return "\n".join(text for text in reversed(collected) if text.strip()).strip()
