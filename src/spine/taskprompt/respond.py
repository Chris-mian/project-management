"""Turn one UserPromptSubmit payload into what `spine-task-prompt.sh` prints.

Two shapes of output: a JSON block decision that stops the prompt (captures), or plain
text that Claude Code adds to the turn's context (everything else).
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from .. import paths as spine_paths
from .. import task as task_module
from ..constants import (
    CLAUDE_CODE_ATTENDED_VALUE,
    CLAUDE_CODE_SESSION_ATTENDED_ENV_VAR,
    SPINE_DISABLED_ENV_VAR,
    SPINE_SESSION_ID_ENV_VAR,
    SPINE_TASK_GATE_ENV_VAR,
    TASK_ASKED_ABOUT_EXCERPT_CHARS,
    TASK_CAPTURE_PUSH_WAIT_SECONDS,
    TASK_CARD_LAYOUTS_FILE_NAME,
    TASK_CARD_RULE_FILE_NAME,
    TASK_CARD_RULE_MAX_LINES,
    TASK_GATE_OFF_VALUE,
    TASK_KINDS,
    TASK_PUSH_PENDING_MESSAGE,
    TASK_PUSHED_MESSAGE,
    TASK_STEP_CARD_READY,
    TASK_UNSET,
)
from ..task import current_task_view
from ..task.model import now_stamp
from ..task.prompts import record_prompt
from ..task.store import SessionTasks, TaskStore
from .reading import PromptReading, read_prompt
from .transcript import last_assistant_reply

# Same order as hooks/spine-session-id.sh: `$SPINE_SESSION_ID`, the payload, then these.
FALLBACK_SESSION_ENV_VARS = ("CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID")
SESSION_PLACEHOLDER = "{session}"
UNKNOWN_SESSION_TEXT = "<session id>"
HOOK_EVENT_NAME = "UserPromptSubmit"
# The hook is registered with an 8 second timeout; a capture that runs longer is abandoned
# with a message instead of being killed with no message at all.
CAPTURE_DEADLINE_SECONDS = 7.0
SEPARATOR = " · "
NO_REPLY_FOUND_TEXT = "(no assistant reply found in the transcript)"
ASKED_WORD_COMMAND = 'spine taskprompt asked-word --add "<word or label>"'
REWRITE_INSTRUCTION = (
    "Chris typed `?`: he did not follow your last reply. Rewrite it in five plain lines: "
    + "the outcome first, no label you made up, no code term he would have to look up. "
    + f"Then record the word or label that lost him: `{ASKED_WORD_COMMAND}`."
)
CONFUSION_INSTRUCTION = (
    "Chris's question says your last reply lost him. Record the word or label that did: "
    + f"`{ASKED_WORD_COMMAND}`."
)


@dataclass(slots=True)
class HookOutput:
    """A block decision, or lines of context (never both)."""

    block: dict[str, object] | None = None
    context_lines: list[str] = field(default_factory=list)

    def render(self) -> str:
        if self.block is not None:
            return json.dumps(self.block, ensure_ascii=False)
        return "\n".join(self.context_lines)


def resolve_session_id(*, payload: dict[str, object]) -> str:
    """The session id, preferring `$SPINE_SESSION_ID`, then the payload, then Claude's env."""
    override = os.environ.get(SPINE_SESSION_ID_ENV_VAR)
    if override:
        return override
    from_payload = payload.get("session_id")
    if isinstance(from_payload, str) and from_payload:
        return from_payload
    return next(
        (os.environ[name] for name in FALLBACK_SESSION_ENV_VARS if os.environ.get(name)), ""
    )


def block_decision(*, reason: str, is_prompt_suppressed: bool) -> dict[str, object]:
    """The JSON that stops the prompt and shows `reason` to Chris only."""
    return {
        "decision": "block",
        "reason": reason,
        "hookSpecificOutput": {
            "hookEventName": HOOK_EVENT_NAME,
            "suppressOriginalPrompt": is_prompt_suppressed,
        },
    }


# ---- capture -------------------------------------------------------------------------------


def _capture_title(*, text: str) -> str:
    return next((line.strip() for line in text.splitlines() if line.strip()), "")


def _save_capture(*, text: str, source: str) -> str:
    """Add the task, waiting for the push; returns the reason line shown to Chris."""
    store = TaskStore()
    task = store.add(
        title=_capture_title(text=text),
        request=text,
        source=source,
        wait_push_seconds=TASK_CAPTURE_PUSH_WAIT_SECONDS,
    )
    is_pushed = store.last_sync is not None and store.last_sync.pushed
    where = TASK_PUSHED_MESSAGE if is_pushed else TASK_PUSH_PENDING_MESSAGE
    return SEPARATOR.join((f"Saved as {task.task_id}", task.title, where))


def _run_with_deadline(*, work: Callable[[], str], deadline_seconds: float) -> str | None:
    """Run `work` in a daemon thread; None if it has not finished by the deadline."""
    outcome: dict[str, str | BaseException] = {}

    def run() -> None:
        try:
            outcome["value"] = work()
        except BaseException as failure:  # noqa: BLE001 - reported to Chris below
            outcome["error"] = failure

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(timeout=deadline_seconds)
    if "error" in outcome:
        raise outcome["error"]  # type: ignore[misc]
    value = outcome.get("value")
    return value if isinstance(value, str) else None


def capture(*, text: str, source: str, started_at: float) -> HookOutput:
    """Save a `later:`/`track:`/`missed:` task and stop the prompt.

    Only a confirmed save hides the typed text. An empty capture, a save error and a save
    still running at the deadline all keep it on screen so Chris can copy it.
    """
    if not text:
        empty = "Nothing saved: write the task after the prefix, e.g. `later: check the writer`."
        return HookOutput(block=block_decision(reason=empty, is_prompt_suppressed=False))
    remaining = CAPTURE_DEADLINE_SECONDS - (time.monotonic() - started_at)
    try:
        saved = _run_with_deadline(
            work=lambda: _save_capture(text=text, source=source),
            deadline_seconds=max(remaining, 0.0),
        )
    except Exception as failure:  # noqa: BLE001 - shown to Chris; the prompt is kept for copying
        failed = f"Not saved ({failure}). Your text is below; copy it and try again."
        return HookOutput(block=block_decision(reason=failed, is_prompt_suppressed=False))
    if saved is None:
        late = (
            "Still saving after several seconds; check `spine task list` for the new task. "
            + "Your text is below in case it did not land."
        )
        return HookOutput(block=block_decision(reason=late, is_prompt_suppressed=False))
    return HookOutput(block=block_decision(reason=saved, is_prompt_suppressed=True))


# ---- actions on the session's task ---------------------------------------------------------


def run_task_verb(*arguments: str) -> int:
    """Run `spine task <arguments>` in this process, discarding what it prints."""
    parser = argparse.ArgumentParser(prog="spine")
    task_module.register_subcommand(parser.add_subparsers(dest="command"))
    sink = io.StringIO()
    with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
        try:
            parsed = parser.parse_args(["task", *arguments])
            return int(parsed.handler(parsed) or 0)
        except SystemExit as exited:
            return int(exited.code or 1) if not isinstance(exited.code, str) else 1


def _bound_task_id(*, session_id: str) -> str | None:
    return SessionTasks().current(session_id=session_id) if session_id else None


def _file_feedback(*, session_id: str, text: str) -> str:
    task_id = _bound_task_id(session_id=session_id)
    if task_id is None:
        return (
            "Chris gave card feedback, but no task is bound to this session. Once the task is "
            + f'started, file it: `spine task feedback --id <id> --text "{text}"`, then fix the card.'
        )
    if run_task_verb("feedback", f"--id={task_id}", f"--text={text}") != 0:
        return f"Chris gave card feedback on {task_id}, but filing it failed. Fix the card anyway."
    return f"Card feedback from Chris is filed on {task_id}. Fix the card to match it."


def _record_go(*, session_id: str) -> str | None:
    view = current_task_view(session_id=session_id) if session_id else None
    if view is None or view["step"] != TASK_STEP_CARD_READY:
        return None
    task_id = str(view["id"])
    if run_task_verb("go", f"--id={task_id}", "--by=hook") != 0:
        return f"Chris said go for {task_id}, but recording it failed."
    return f"Chris said go for {task_id}; it is on file. Start the work on the card."


def _waive(*, session_id: str) -> str | None:
    if not session_id or run_task_verb("waive", f"--session={session_id}") != 0:
        return None
    return 'Chris said "no card": the card is waived for this session\'s task.'


def _record_asked_about(*, session_id: str, trigger: str, transcript_path: str) -> None:
    reply = last_assistant_reply(transcript_path=Path(transcript_path)) if transcript_path else ""
    excerpt = " ".join(reply[:TASK_ASKED_ABOUT_EXCERPT_CHARS].split()) or NO_REPLY_FOUND_TEXT
    entry = SEPARATOR.join((now_stamp(), f"`{trigger}`", f"session {session_id or '-'}"))
    append_line(path=spine_paths.asked_about_path(), line=f"- {entry}: {excerpt}")


def append_line(*, path: Path, line: str) -> None:
    """Append one line, adding a newline first if the file does not end with one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    needs_newline = (
        path.is_file() and path.stat().st_size > 0 and not path.read_bytes().endswith(b"\n")
    )
    with path.open("a", encoding="utf-8") as handle:
        handle.write(("\n" if needs_newline else "") + line + "\n")


def _attempt(*, notes: list[str], action: Callable[[], str | None]) -> None:
    """Run one action; a failure costs one line on stderr, never the rest of the hook."""
    try:
        note = action()
    except Exception as failure:  # noqa: BLE001 - hooks never fail the prompt
        print(f"spine taskprompt: {failure}", file=sys.stderr)
        return
    if note:
        notes.append(note)


def apply_actions(*, reading: PromptReading, session_id: str, transcript_path: str) -> list[str]:
    """Do what the prompt asks of the ledger; returns notes for the model."""
    notes: list[str] = []
    if reading.feedback_text:
        text = reading.feedback_text
        _attempt(notes=notes, action=lambda: _file_feedback(session_id=session_id, text=text))
    trigger = reading.asked_about_trigger
    if trigger is not None:
        _attempt(
            notes=notes,
            action=lambda: _record_asked_about(
                session_id=session_id, trigger=trigger, transcript_path=transcript_path
            ),
        )
        notes.append(REWRITE_INSTRUCTION if reading.asks_rewrite else CONFUSION_INSTRUCTION)
    if reading.waives:
        _attempt(notes=notes, action=lambda: _waive(session_id=session_id))
    if reading.is_go:
        _attempt(notes=notes, action=lambda: _record_go(session_id=session_id))
    return notes


# ---- standing context ----------------------------------------------------------------------


def _read_card_file(*, name: str) -> str:
    path = spine_paths.task_cards_dir() / name
    return path.read_text(encoding="utf-8").strip() if path.is_file() else ""


def card_rule(*, session_id: str) -> str:
    """`cards/_rule.md`, capped at the line limit, with the session id filled in."""
    rule = _read_card_file(name=TASK_CARD_RULE_FILE_NAME)
    capped = "\n".join(rule.splitlines()[:TASK_CARD_RULE_MAX_LINES])
    return capped.replace(SESSION_PLACEHOLDER, session_id or UNKNOWN_SESSION_TEXT)


def task_line(*, view: dict[str, object]) -> str:
    """One line describing the session's task, for the model."""
    parts = [
        f"This session's task: {view['id']}",
        str(view["title"]),
        f"step {view['step']}",
        f"size {view['size']}",
        f"kind {view['kind']}",
    ]
    if view.get("goal"):
        parts.append(f"goal {view['goal']}")
    parts.append("card on file" if view.get("has_card") else "no card on file yet")
    if view.get("go_by"):
        parts.append(f"go given ({view['go_by']})")
    if view.get("waived"):
        parts.append("card waived")
    return SEPARATOR.join(parts)


def _task_blocks(*, session_id: str) -> list[str]:
    """The session's task line and its kind's template; empty without a bound task."""
    view = current_task_view(session_id=session_id) if session_id else None
    if view is None:
        return []
    blocks = [task_line(view=view)]
    kind = str(view["kind"])
    if kind in TASK_KINDS and kind != TASK_UNSET:
        blocks.append(_read_card_file(name=f"{kind}.md"))
    return blocks


def standing_context(*, session_id: str) -> list[str]:
    """Card rule, layouts, the session's task line and its kind's template.

    The task lookup has its own try block: a task that cannot be read costs one stderr line,
    never the rule and layouts.
    """
    blocks = [card_rule(session_id=session_id), _read_card_file(name=TASK_CARD_LAYOUTS_FILE_NAME)]
    try:
        blocks.extend(_task_blocks(session_id=session_id))
    except Exception as failure:  # noqa: BLE001 - hooks never fail the prompt
        print(f"spine taskprompt: {failure}", file=sys.stderr)
    return [block for block in blocks if block]


def is_hook_disabled(*, environ: Mapping[str, str]) -> bool:
    """True when `SPINE_DISABLED` is set or `SPINE_TASK_GATE` is `off`."""
    if environ.get(SPINE_DISABLED_ENV_VAR):
        return True
    return environ.get(SPINE_TASK_GATE_ENV_VAR, "").strip().lower() == TASK_GATE_OFF_VALUE


def is_attended(*, environ: Mapping[str, str]) -> bool:
    """True only in a session a person is attending, so the prompt is someone's typing."""
    return environ.get(CLAUDE_CODE_SESSION_ATTENDED_ENV_VAR) == CLAUDE_CODE_ATTENDED_VALUE


def is_capture_allowed(*, environ: Mapping[str, str]) -> bool:
    """True only in a session a person is attending; other sessions never capture."""
    return is_attended(environ=environ)


def _keep_prompt(*, session_id: str, text: str, environ: Mapping[str, str]) -> None:
    """Keep an attended session's prompt for a later go `--by request`; never fails."""
    if not is_attended(environ=environ):
        return
    try:
        record_prompt(session_id=session_id, text=text)
    except Exception as failure:  # noqa: BLE001 - hooks never fail the prompt
        print(f"spine taskprompt: {failure}", file=sys.stderr)


def handle(
    *,
    payload: dict[str, object],
    session_override: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> HookOutput:
    """Everything the hook does for one prompt.

    `session_override` is the id the hook script resolved with `spine-session-id.sh`; without
    it the id is resolved here in the same order. A capture prefix in an unattended session is
    left alone, so the prompt runs as typed.
    """
    started_at = time.monotonic()
    env = os.environ if environ is None else environ
    if is_hook_disabled(environ=env):
        return HookOutput()
    prompt = payload.get("prompt")
    prompt_text = prompt if isinstance(prompt, str) else ""
    reading = read_prompt(prompt=prompt_text)
    if reading.capture_source is not None and is_capture_allowed(environ=env):
        return capture(
            text=reading.capture_text, source=reading.capture_source, started_at=started_at
        )
    session_id = session_override or resolve_session_id(payload=payload)
    _keep_prompt(session_id=session_id, text=prompt_text, environ=env)
    transcript = payload.get("transcript_path")
    notes = apply_actions(
        reading=reading,
        session_id=session_id,
        transcript_path=transcript if isinstance(transcript, str) else "",
    )
    lines = list(notes)
    try:
        lines.extend(standing_context(session_id=session_id))
    except Exception as failure:  # noqa: BLE001 - hooks never fail the prompt
        print(f"spine taskprompt: {failure}", file=sys.stderr)
    return HookOutput(context_lines=lines)
