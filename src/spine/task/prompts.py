"""What Chris typed in each attended session, kept so a go `--by request` can quote him.

The prompt hook (`spine taskprompt handle`) is the only writer. It skips captures (`later:` …),
unattended sessions and text Claude Code adds as a user turn.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .. import paths as spine_paths
from ..constants import TASK_PROMPT_INJECTED_PREFIXES, TASK_SESSION_PROMPTS_KEPT
from .model import now_stamp

PROMPTS_FILE_SUFFIX = ".jsonl"
KEY_AT = "at"
KEY_TEXT = "text"


def flatten(*, text: str) -> str:
    """Lower case with every run of whitespace turned into one space, for quote matching."""
    return " ".join(text.split()).casefold()


def _prompts_file(*, session_id: str) -> Path:
    # Session ids come from outside; hashing keeps any value a plain file name.
    digest = hashlib.sha256(session_id.encode("utf-8")).hexdigest()
    return spine_paths.session_prompts_dir() / f"{digest}{PROMPTS_FILE_SUFFIX}"


def is_injected(*, text: str) -> bool:
    """Whether the text is something Claude Code added as a user turn, not Chris's typing."""
    return text.lstrip().startswith(TASK_PROMPT_INJECTED_PREFIXES)


def _read_entries(*, path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    entries: list[dict[str, str]] = []
    # Split on "\n" only: `splitlines` would also split inside a prompt holding U+2028.
    for line in path.read_text(encoding="utf-8").split("\n"):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and isinstance(entry.get(KEY_TEXT), str):
            entries.append({KEY_AT: str(entry.get(KEY_AT) or ""), KEY_TEXT: entry[KEY_TEXT]})
    return entries


def record_prompt(*, session_id: str, text: str) -> bool:
    """Keep one prompt for the session; False when there is nothing to keep.

    Only the newest TASK_SESSION_PROMPTS_KEPT prompts stay. The file is rewritten through a
    temp file so a reader never sees half of it.
    """
    if not session_id or not text.strip() or is_injected(text=text):
        return False
    path = _prompts_file(session_id=session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    entries = _read_entries(path=path)
    entries.append({KEY_AT: now_stamp(), KEY_TEXT: text})
    kept = entries[-TASK_SESSION_PROMPTS_KEPT:]
    body = "".join(json.dumps(entry, ensure_ascii=False) + "\n" for entry in kept)
    scratch = path.with_suffix(path.suffix + ".tmp")
    scratch.write_text(body, encoding="utf-8")
    scratch.replace(path)
    return True


def recent_prompts(*, session_id: str, limit: int) -> list[str]:
    """The session's last `limit` recorded prompts, oldest first; [] when none were kept."""
    if not session_id or limit <= 0:
        return []
    entries = _read_entries(path=_prompts_file(session_id=session_id))
    return [entry[KEY_TEXT] for entry in entries[-limit:]]


def is_quoted_from(*, quote: str, session_id: str, window: int) -> bool:
    """Whether `quote` appears, case and spacing aside, in one of the last `window` prompts."""
    wanted = flatten(text=quote)
    if not wanted:
        return False
    return any(
        wanted in flatten(text=prompt)
        for prompt in recent_prompts(session_id=session_id, limit=window)
    )
