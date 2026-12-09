"""The card gate (`spine guard card`) and its PreToolUse hook."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from spine.cli import main
from spine.constants import (
    CLAUDE_CODE_ENTRYPOINT_ENV_VAR,
    CLAUDE_CODE_SESSION_ATTENDED_ENV_VAR,
    SPINE_CLAUDE_CONFIG_DIR_ENV_VAR,
    SPINE_DISABLED_ENV_VAR,
    SPINE_HOME_ENV_VAR,
    SPINE_SESSION_ID_ENV_VAR,
    SPINE_TASK_GATE_ENV_VAR,
    SPINE_TASK_ID_ENV_VAR,
    SPINE_TASKS_DIR_ENV_VAR,
    TASK_GATE_REFUSE_EXIT_CODE,
)
from spine.guard import card as card_module
from spine.guard.card import check_card
from spine.guard.checks import GuardVerdict
from spine.paths import registry_path, task_gate_since_path
from spine.task.model import Task
from spine.task.store import SessionTasks, TaskStore

REPO_ROOT = Path(__file__).resolve().parent.parent
GATE_HOOK = REPO_ROOT / "hooks" / "spine-task-gate.sh"
SESSION = "session-gate"
CARD_TEXT = "Understood   fix the resolver\nDone means\n- [ ] tests pass"
EDITED_FILE = "/Users/someone/dev/repo/src/app.py"
CLEARED_ENV_VARS = (
    CLAUDE_CODE_ENTRYPOINT_ENV_VAR,
    CLAUDE_CODE_SESSION_ATTENDED_ENV_VAR,
    SPINE_DISABLED_ENV_VAR,
    SPINE_SESSION_ID_ENV_VAR,
    SPINE_TASK_GATE_ENV_VAR,
    SPINE_TASK_ID_ENV_VAR,
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDE_SESSION_ID",
)


@pytest.fixture(autouse=True)
def isolated_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in CLEARED_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(SPINE_HOME_ENV_VAR, str(tmp_path / "home"))
    monkeypatch.setenv(SPINE_TASKS_DIR_ENV_VAR, str(tmp_path / "tasks"))
    monkeypatch.setenv(SPINE_CLAUDE_CONFIG_DIR_ENV_VAR, str(tmp_path / "claude-config"))


@pytest.fixture
def attended(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(CLAUDE_CODE_ENTRYPOINT_ENV_VAR, "cli")
    monkeypatch.setenv(CLAUDE_CODE_SESSION_ATTENDED_ENV_VAR, "1")


@pytest.fixture
def gate_installed() -> None:
    """The gate went live an hour ago."""
    since_file = task_gate_since_path()
    since_file.parent.mkdir(parents=True, exist_ok=True)
    since_file.write_text(f"{time.time() - 3600}\n", encoding="utf-8")


def _header_line(*, started: datetime) -> str:
    return json.dumps({"type": "user", "timestamp": started.isoformat()}) + "\n"


@pytest.fixture
def transcript(tmp_path: Path) -> Path:
    """A transcript whose first timestamp is now, so the session is newer than the gate."""
    path = tmp_path / "transcript.jsonl"
    path.write_text(_header_line(started=datetime.now().astimezone()), encoding="utf-8")
    return path


def _append(*, transcript: Path, text: str) -> None:
    with transcript.open("a", encoding="utf-8") as handle:
        handle.write(text)


def _bound_task(
    *, size: str = "small", card: bool = False, go: bool = False, goal: str = ""
) -> Task:
    store = TaskStore()
    task = store.add(title="Fix resolver", request="fix it", source="session", size=size)
    if goal:
        store.update(task_id=task.task_id, goal=goal)
    if card:
        store.set_section(task_id=task.task_id, section="Card", text=CARD_TEXT)
    if go:
        store.update(task_id=task.task_id, go_by="hook 2026-12-09T10:00:00-08:00")
    SessionTasks().bind(session_id=SESSION, task_id=task.task_id)
    return task


def _check(
    *,
    transcript: Path | None,
    tool: str = "Edit",
    path: str = EDITED_FILE,
    agent_type: str | None = None,
) -> GuardVerdict:
    return check_card(
        session_id=SESSION,
        tool=tool,
        path=path,
        agent_type=agent_type,
        transcript=str(transcript) if transcript else None,
    )


def _read_line(*, file_path: str, call_id: str = "toolu_read") -> str:
    block = {"type": "tool_use", "id": call_id, "name": "Read", "input": {"file_path": file_path}}
    return json.dumps({"type": "assistant", "message": {"content": [block]}}) + "\n"


def _failed_result_line(*, call_id: str) -> str:
    block = {"type": "tool_result", "tool_use_id": call_id, "is_error": True, "content": "nope"}
    return json.dumps({"type": "user", "message": {"content": [block]}}) + "\n"


# ---- refusal and warning ------------------------------------------------------------------


@pytest.mark.usefixtures("attended", "gate_installed")
def test_an_attended_session_with_no_task_is_refused_with_start_instructions(
    transcript: Path,
) -> None:
    verdict = _check(transcript=transcript)
    assert verdict.is_allowed is False
    assert "No task is bound" in verdict.message
    assert f"spine task start --session {SESSION}" in verdict.message
    assert "spine task card" in verdict.message


@pytest.mark.usefixtures("gate_installed")
def test_a_session_that_is_not_an_attended_terminal_is_only_warned(transcript: Path) -> None:
    verdict = _check(transcript=transcript)
    assert verdict.is_allowed is True
    assert verdict.message.startswith(card_module.WARNING_PREFIX)
    assert "not an attended terminal session" in verdict.message
    assert "\n" not in verdict.message


@pytest.mark.usefixtures("gate_installed")
def test_a_task_pinned_by_environment_enforces_outside_a_terminal(
    transcript: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = TaskStore().add(title="Worker task", request="r", source="t", size="small")
    monkeypatch.setenv(SPINE_TASK_ID_ENV_VAR, task.task_id)
    verdict = _check(transcript=transcript)
    assert verdict.is_allowed is False
    assert f"{task.task_id} (Worker task) has no card" in verdict.message


@pytest.mark.usefixtures("attended")
def test_without_the_since_file_everyone_is_only_warned(transcript: Path) -> None:
    verdict = _check(transcript=transcript)
    assert verdict.is_allowed is True
    assert "not switched on yet" in verdict.message


@pytest.mark.usefixtures("attended")
def test_a_session_older_than_the_gate_is_only_warned(transcript: Path) -> None:
    since_file = task_gate_since_path()
    since_file.parent.mkdir(parents=True, exist_ok=True)
    since_file.write_text(f"{time.time() + 3600}", encoding="utf-8")
    verdict = _check(transcript=transcript)
    assert verdict.is_allowed is True
    assert "started before the gate" in verdict.message


@pytest.mark.usefixtures("attended", "gate_installed")
def test_an_unknown_session_start_is_only_warned() -> None:
    verdict = _check(transcript=None)
    assert verdict.is_allowed is True
    assert "start time is unknown" in verdict.message


@pytest.mark.usefixtures("attended", "gate_installed")
def test_the_session_start_comes_from_the_first_transcript_timestamp(tmp_path: Path) -> None:
    """The file was created just now, but the session's first line is two hours old."""
    old = tmp_path / "old-session.jsonl"
    old.write_text(
        '{"type": "summary"}\n'
        + _header_line(started=datetime.now().astimezone() - timedelta(hours=2))
        + _header_line(started=datetime.now().astimezone()),
        encoding="utf-8",
    )
    verdict = _check(transcript=old)
    assert verdict.is_allowed is True
    assert "started before the gate" in verdict.message


@pytest.mark.usefixtures("attended", "gate_installed")
def test_a_transcript_with_no_timestamp_and_no_birth_time_is_only_warned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bare = tmp_path / "bare.jsonl"
    bare.write_text('{"type": "summary"}\n', encoding="utf-8")
    monkeypatch.setattr(card_module, "_birth_time", lambda **_: None)
    verdict = _check(transcript=bare)
    assert verdict.is_allowed is True
    assert "start time is unknown" in verdict.message


@pytest.mark.skipif(
    not hasattr(os.stat("."), "st_birthtime"), reason="this OS records no file birth time"
)
def test_without_a_timestamp_the_birth_time_is_the_session_start(tmp_path: Path) -> None:
    bare = tmp_path / "bare.jsonl"
    bare.write_text('{"type": "summary"}\n', encoding="utf-8")
    started = card_module.session_start_time(transcript=str(bare))
    assert started is not None
    assert abs(started.timestamp() - bare.stat().st_birthtime) < 1


@pytest.mark.usefixtures("attended")
def test_an_iso_since_time_is_understood(transcript: Path) -> None:
    since_file = task_gate_since_path()
    since_file.parent.mkdir(parents=True, exist_ok=True)
    since_file.write_text("2026-01-01T00:00:00-08:00\n", encoding="utf-8")
    assert _check(transcript=transcript).is_allowed is False


# ---- what passes --------------------------------------------------------------------------


@pytest.mark.usefixtures("attended", "gate_installed")
@pytest.mark.parametrize(
    ("setting", "value"), [(SPINE_DISABLED_ENV_VAR, "1"), (SPINE_TASK_GATE_ENV_VAR, "off")]
)
def test_switches_turn_the_gate_off(
    transcript: Path, monkeypatch: pytest.MonkeyPatch, setting: str, value: str
) -> None:
    monkeypatch.setenv(setting, value)
    assert _check(transcript=transcript).message == ""


@pytest.mark.usefixtures("attended", "gate_installed")
@pytest.mark.parametrize(
    "path",
    [
        "/private/tmp/claude-502/s/abc/scratchpad/notes.md",
        "/Users/someone/.claude/projects/-Users-someone/memory/MEMORY.md",
        "/Users/someone/.claude/plans/plan.md",
    ],
)
def test_exempt_paths_pass(transcript: Path, path: str) -> None:
    assert _check(transcript=transcript, path=path).is_allowed is True


@pytest.mark.usefixtures("attended", "gate_installed")
@pytest.mark.parametrize(
    "path",
    ["/tmp/notes.md", "/private/tmp/notes.md", "/var/folders/ab/T/notes.md"],
)
def test_paths_under_a_temp_root_pass(transcript: Path, path: str) -> None:
    assert _check(transcript=transcript, path=path).is_allowed is True


@pytest.mark.usefixtures("attended", "gate_installed")
def test_the_system_temp_dir_passes(transcript: Path) -> None:
    path = str(Path(tempfile.gettempdir()) / "notes.md")
    assert _check(transcript=transcript, path=path).is_allowed is True


@pytest.mark.usefixtures("attended", "gate_installed")
@pytest.mark.parametrize(
    "path", ["/Users/someone/dev/repo/tmp/x.py", "/Users/someone/dev/repo/var/folders/x.py"]
)
def test_a_tmp_directory_inside_a_repo_is_not_exempt(transcript: Path, path: str) -> None:
    assert _check(transcript=transcript, path=path).is_allowed is False


@pytest.mark.usefixtures("attended", "gate_installed")
def test_the_tasks_dir_is_exempt(transcript: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The path matches no exempt fragment, so only the tasks-dir rule can let it through."""
    task_file = "/Users/someone/dev/docs/tasks/T1.md"
    assert _check(transcript=transcript, path=task_file).is_allowed is False
    monkeypatch.setenv(SPINE_TASKS_DIR_ENV_VAR, "/Users/someone/dev/docs/tasks")
    assert _check(transcript=transcript, path=task_file).is_allowed is True


@pytest.mark.usefixtures("attended", "gate_installed")
def test_exempt_agent_types_pass_and_others_do_not(transcript: Path) -> None:
    assert _check(transcript=transcript, tool="Agent", path="", agent_type="Explore").is_allowed
    refused = _check(transcript=transcript, tool="Agent", path="", agent_type="general-purpose")
    assert refused.is_allowed is False


@pytest.mark.usefixtures("attended", "gate_installed")
def test_tools_outside_the_gate_pass(transcript: Path) -> None:
    assert _check(transcript=transcript, tool="Bash").is_allowed is True


@pytest.mark.usefixtures("attended", "gate_installed")
def test_a_tiny_task_needs_no_card(transcript: Path) -> None:
    _bound_task(size="tiny")
    assert _check(transcript=transcript).message == ""


@pytest.mark.usefixtures("attended", "gate_installed")
def test_a_small_task_passes_once_its_card_is_on_file(transcript: Path) -> None:
    task = _bound_task(size="small")
    assert _check(transcript=transcript).is_allowed is False
    TaskStore().set_section(task_id=task.task_id, section="Card", text=CARD_TEXT)
    assert _check(transcript=transcript).message == ""


@pytest.mark.usefixtures("attended", "gate_installed")
def test_a_go_does_not_stand_in_for_a_small_tasks_card(transcript: Path) -> None:
    _bound_task(size="small", go=True)
    verdict = _check(transcript=transcript)
    assert verdict.is_allowed is False
    assert "has no card on record" in verdict.message


@pytest.mark.usefixtures("attended", "gate_installed")
def test_a_big_task_waits_for_go_even_with_a_card(transcript: Path) -> None:
    task = _bound_task(size="big", card=True)
    verdict = _check(transcript=transcript)
    assert verdict.is_allowed is False
    assert "not said go" in verdict.message
    TaskStore().update(task_id=task.task_id, go_by="dashboard 2026-12-09T10:00:00-08:00")
    assert _check(transcript=transcript).message == ""


@pytest.mark.usefixtures("attended", "gate_installed")
def test_a_waived_session_passes(transcript: Path) -> None:
    _bound_task(size="big")
    SessionTasks().waive(session_id=SESSION)
    assert _check(transcript=transcript).message == ""


@pytest.mark.usefixtures("attended", "gate_installed")
def test_a_waived_task_passes(transcript: Path) -> None:
    task = _bound_task(size="big")
    TaskStore().update(task_id=task.task_id, waived="no card 2026-12-09T10:00:00-08:00")
    assert _check(transcript=transcript).message == ""


@pytest.mark.usefixtures("attended", "gate_installed")
def test_a_done_task_warns_instead_of_refusing(transcript: Path) -> None:
    task = _bound_task(size="small")
    TaskStore().update(task_id=task.task_id, step="done")
    verdict = _check(transcript=transcript)
    assert verdict.is_allowed is True
    assert verdict.message.startswith(card_module.WARNING_PREFIX)
    assert f"spine task reopen --id {task.task_id}" in verdict.message
    assert "start a new task" in verdict.message
    assert "\n" not in verdict.message


@pytest.mark.usefixtures("attended", "gate_installed")
def test_a_done_task_prints_one_warning_line_and_exits_0(
    transcript: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    task = _bound_task(size="small")
    TaskStore().update(task_id=task.task_id, step="done")
    status = main(
        ["guard", "card", f"--session={SESSION}", "--tool=Edit", f"--path={EDITED_FILE}",
         f"--transcript={transcript}"]
    )
    assert status == 0
    error_lines = capsys.readouterr().err.strip().splitlines()
    assert len(error_lines) == 1
    assert f"spine task reopen --id {task.task_id}" in error_lines[0]


@pytest.mark.usefixtures("attended", "gate_installed")
def test_a_dropped_task_does_not_cover_new_work(transcript: Path) -> None:
    task = _bound_task(size="tiny")
    TaskStore().update(task_id=task.task_id, step="dropped")
    verdict = _check(transcript=transcript)
    assert verdict.is_allowed is False
    assert f"spine task reopen --id {task.task_id}" in verdict.message


# ---- must-read ----------------------------------------------------------------------------


def _write_registry(*, body: str) -> None:
    registry_file = registry_path()
    registry_file.parent.mkdir(parents=True, exist_ok=True)
    registry_file.write_text(body, encoding="utf-8")


def _registry_with_must_read(*, docs_dir: Path, must_read: str) -> str:
    return (
        "[projects.alpha]\n"
        + 'name = "Alpha"\n'
        + f'docs_dir = "{docs_dir}"\n'
        + f"must_read = {must_read}\n"
    )


def _existing_file(*, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x\n", encoding="utf-8")
    return path


@pytest.mark.usefixtures("attended", "gate_installed")
def test_a_card_that_skipped_a_must_read_does_not_pass(transcript: Path, tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    _existing_file(path=docs / "README.md")
    policy = _existing_file(path=tmp_path / "abs" / "policy.md")
    _write_registry(
        body=_registry_with_must_read(docs_dir=docs, must_read=f'["README.md", "{policy}"]')
    )
    _bound_task(size="small", card=True, goal="alpha")
    _append(transcript=transcript, text=_read_line(file_path=str(docs / "README.md")))
    verdict = _check(transcript=transcript)
    assert verdict.is_allowed is False
    assert str(policy) in verdict.message
    assert "README.md" not in verdict.message.split("not opened")[1]
    _append(transcript=transcript, text=_read_line(file_path=str(policy)))
    assert _check(transcript=transcript).message == ""


@pytest.mark.usefixtures("attended", "gate_installed")
def test_a_must_read_file_that_does_not_exist_is_skipped(
    transcript: Path, tmp_path: Path
) -> None:
    gone = tmp_path / "docs" / "renamed-away.md"
    _write_registry(body=_registry_with_must_read(docs_dir=tmp_path, must_read=f'["{gone}"]'))
    _bound_task(size="small", card=True, goal="alpha")
    assert _check(transcript=transcript).message == ""


@pytest.mark.usefixtures("attended", "gate_installed")
def test_a_must_read_glob_with_no_match_is_skipped(transcript: Path, tmp_path: Path) -> None:
    (tmp_path / "docs").mkdir()
    pattern = f"{tmp_path}/docs/*.md"
    _write_registry(body=_registry_with_must_read(docs_dir=tmp_path, must_read=f'["{pattern}"]'))
    _bound_task(size="small", card=True, goal="alpha")
    assert _check(transcript=transcript).message == ""


@pytest.mark.usefixtures("attended", "gate_installed")
def test_a_glob_through_a_symlink_matches_the_resolved_read(
    transcript: Path, tmp_path: Path
) -> None:
    real = tmp_path / "real-docs"
    _existing_file(path=real / "policy.md")
    linked = tmp_path / "linked-docs"
    linked.symlink_to(real, target_is_directory=True)
    _write_registry(
        body=_registry_with_must_read(docs_dir=tmp_path, must_read=f'["{linked}/*.md"]')
    )
    _bound_task(size="small", card=True, goal="alpha")
    assert _check(transcript=transcript).is_allowed is False
    _append(transcript=transcript, text=_read_line(file_path=str(linked / "policy.md")))
    assert _check(transcript=transcript).message == ""


@pytest.mark.usefixtures("attended", "gate_installed")
def test_a_glob_entry_clears_once_a_matching_file_is_read(transcript: Path, tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    _existing_file(path=docs / "policy" / "a.md")
    _write_registry(
        body=_registry_with_must_read(docs_dir=docs, must_read=f'["{docs}/policy/*.md"]')
    )
    _bound_task(size="small", card=True, goal="alpha")
    _append(transcript=transcript, text=_read_line(file_path=str(docs / "other" / "a.md")))
    assert _check(transcript=transcript).is_allowed is False
    _append(transcript=transcript, text=_read_line(file_path=str(docs / "policy" / "a.md")))
    assert _check(transcript=transcript).message == ""


@pytest.mark.usefixtures("attended", "gate_installed")
def test_a_directory_entry_clears_once_a_file_inside_it_is_read(
    transcript: Path, tmp_path: Path
) -> None:
    policy = tmp_path / "docs" / "policy"
    policy.mkdir(parents=True)
    _write_registry(
        body=_registry_with_must_read(docs_dir=tmp_path / "docs", must_read=f'["{policy}"]')
    )
    _bound_task(size="small", card=True, goal="alpha")
    _append(transcript=transcript, text=_read_line(file_path=str(policy), call_id="toolu_dir"))
    assert _check(transcript=transcript).is_allowed is False
    _append(transcript=transcript, text=_read_line(file_path=str(policy / "rules.md")))
    assert _check(transcript=transcript).message == ""


@pytest.mark.usefixtures("attended", "gate_installed")
def test_a_read_that_failed_does_not_count(transcript: Path, tmp_path: Path) -> None:
    policy = str(_existing_file(path=tmp_path / "abs" / "policy.md"))
    _write_registry(body=_registry_with_must_read(docs_dir=tmp_path, must_read=f'["{policy}"]'))
    _bound_task(size="small", card=True, goal="alpha")
    _append(transcript=transcript, text=_read_line(file_path=policy, call_id="toolu_1"))
    _append(transcript=transcript, text=_failed_result_line(call_id="toolu_1"))
    assert _check(transcript=transcript).is_allowed is False
    _append(transcript=transcript, text=_read_line(file_path=policy, call_id="toolu_2"))
    assert _check(transcript=transcript).message == ""


def _spy_on_whole_scans(*, monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Records the `whole` flag of every paths_read call."""
    calls: list[bool] = []
    original = card_module.paths_read

    def spy(*, transcript: str | None, whole: bool = False) -> tuple[Path, ...]:
        calls.append(whole)
        return original(transcript=transcript, whole=whole)

    monkeypatch.setattr(card_module, "paths_read", spy)
    return calls


@pytest.mark.usefixtures("attended", "gate_installed")
def test_a_read_older_than_the_tail_still_counts(
    transcript: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy = str(_existing_file(path=tmp_path / "abs" / "policy.md"))
    _write_registry(body=_registry_with_must_read(docs_dir=tmp_path, must_read=f'["{policy}"]'))
    _bound_task(size="small", card=True, goal="alpha")
    _append(transcript=transcript, text=_read_line(file_path=policy))
    _append(transcript=transcript, text=json.dumps({"filler": "x" * 4096}) + "\n")
    monkeypatch.setattr(card_module, "TRANSCRIPT_TAIL_BYTES", 2048)
    calls = _spy_on_whole_scans(monkeypatch=monkeypatch)
    assert _check(transcript=transcript).message == ""
    assert calls == [False, True]


@pytest.mark.usefixtures("attended", "gate_installed")
def test_the_whole_transcript_is_scanned_only_when_the_tail_misses(
    transcript: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy = str(_existing_file(path=tmp_path / "abs" / "policy.md"))
    _write_registry(body=_registry_with_must_read(docs_dir=tmp_path, must_read=f'["{policy}"]'))
    _bound_task(size="small", card=True, goal="alpha")
    _append(transcript=transcript, text=json.dumps({"filler": "x" * 4096}) + "\n")
    _append(transcript=transcript, text=_read_line(file_path=policy))
    monkeypatch.setattr(card_module, "TRANSCRIPT_TAIL_BYTES", 2048)
    calls = _spy_on_whole_scans(monkeypatch=monkeypatch)
    assert _check(transcript=transcript).message == ""
    assert calls == [False]


@pytest.mark.usefixtures("attended", "gate_installed")
def test_a_must_read_never_opened_is_still_refused_after_the_whole_scan(
    transcript: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy = str(_existing_file(path=tmp_path / "abs" / "policy.md"))
    _write_registry(body=_registry_with_must_read(docs_dir=tmp_path, must_read=f'["{policy}"]'))
    _bound_task(size="small", card=True, goal="alpha")
    _append(transcript=transcript, text=json.dumps({"filler": "x" * 4096}) + "\n")
    monkeypatch.setattr(card_module, "TRANSCRIPT_TAIL_BYTES", 2048)
    assert _check(transcript=transcript).is_allowed is False


# ---- subagent transcripts -----------------------------------------------------------------


def _subagent_transcript(*, tmp_path: Path, parent_started: datetime | None) -> Path:
    """A subagent's own transcript started now; the parent's file only if `parent_started`."""
    session_dir = tmp_path / "project" / SESSION
    subagent = session_dir / "subagents" / "agent-abc123.jsonl"
    subagent.parent.mkdir(parents=True)
    subagent.write_text(_header_line(started=datetime.now().astimezone()), encoding="utf-8")
    if parent_started is not None:
        parent = tmp_path / "project" / f"{SESSION}.jsonl"
        parent.write_text(_header_line(started=parent_started), encoding="utf-8")
    return subagent


def test_a_subagent_transcript_maps_to_its_parent(tmp_path: Path) -> None:
    subagent = _subagent_transcript(tmp_path=tmp_path, parent_started=datetime.now())
    parent = tmp_path / "project" / f"{SESSION}.jsonl"
    assert card_module.parent_transcript(transcript=str(subagent)) == str(parent)


def test_a_workflow_agent_transcript_maps_to_its_parent(tmp_path: Path) -> None:
    subagent = _subagent_transcript(tmp_path=tmp_path, parent_started=datetime.now())
    nested = subagent.parent / "workflows" / "wf_example" / "agent-def456.jsonl"
    nested.parent.mkdir(parents=True)
    nested.write_text(subagent.read_text(encoding="utf-8"), encoding="utf-8")
    parent = tmp_path / "project" / f"{SESSION}.jsonl"
    assert card_module.parent_transcript(transcript=str(nested)) == str(parent)


def test_a_subagent_transcript_without_a_parent_is_left_alone(tmp_path: Path) -> None:
    subagent = _subagent_transcript(tmp_path=tmp_path, parent_started=None)
    assert card_module.parent_transcript(transcript=str(subagent)) == str(subagent)


def test_an_ordinary_transcript_is_left_alone(transcript: Path) -> None:
    assert card_module.parent_transcript(transcript=str(transcript)) == str(transcript)


@pytest.mark.usefixtures("attended", "gate_installed")
def test_a_subagent_uses_the_parent_session_start(tmp_path: Path) -> None:
    """The subagent's file is new, but the parent session started before the gate."""
    two_hours_ago = datetime.now().astimezone() - timedelta(hours=2)
    subagent = _subagent_transcript(tmp_path=tmp_path, parent_started=two_hours_ago)
    verdict = _check(transcript=subagent)
    assert verdict.is_allowed is True
    assert "started before the gate" in verdict.message


@pytest.mark.usefixtures("attended", "gate_installed")
def test_a_subagent_counts_the_parent_sessions_reads(tmp_path: Path) -> None:
    policy = str(_existing_file(path=tmp_path / "abs" / "policy.md"))
    _write_registry(body=_registry_with_must_read(docs_dir=tmp_path, must_read=f'["{policy}"]'))
    _bound_task(size="small", card=True, goal="alpha")
    subagent = _subagent_transcript(
        tmp_path=tmp_path, parent_started=datetime.now().astimezone()
    )
    assert _check(transcript=subagent).is_allowed is False
    _append(
        transcript=tmp_path / "project" / f"{SESSION}.jsonl",
        text=_read_line(file_path=policy),
    )
    assert _check(transcript=subagent).message == ""


@pytest.mark.usefixtures("attended", "gate_installed")
def test_a_failing_must_read_helper_requires_nothing(
    transcript: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from spine.context import render

    def broken(**keywords: object) -> None:
        raise RuntimeError("boom")

    policy = str(_existing_file(path=tmp_path / "abs" / "policy.md"))
    _write_registry(body=_registry_with_must_read(docs_dir=tmp_path, must_read=f'["{policy}"]'))
    _bound_task(size="small", card=True, goal="alpha")
    monkeypatch.setattr(render, "must_read_paths", broken)
    assert _check(transcript=transcript).message == ""


@pytest.mark.usefixtures("attended", "gate_installed")
def test_a_registry_without_must_read_requires_nothing(transcript: Path, tmp_path: Path) -> None:
    _write_registry(body=f'[projects.alpha]\nname = "Alpha"\ndocs_dir = "{tmp_path}"\n')
    _bound_task(size="small", card=True, goal="alpha")
    assert _check(transcript=transcript).message == ""


@pytest.mark.usefixtures("attended", "gate_installed")
def test_a_malformed_registry_requires_nothing(transcript: Path) -> None:
    _write_registry(body="this is [not toml")
    _bound_task(size="small", card=True, goal="alpha")
    assert _check(transcript=transcript).message == ""


# ---- CLI and hook -------------------------------------------------------------------------


@pytest.mark.usefixtures("attended", "gate_installed")
def test_the_cli_refuses_with_its_own_exit_code_and_the_reason_on_stderr(
    transcript: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    status = main(
        ["guard", "card", "--session", SESSION, "--tool", "Write", "--path", EDITED_FILE,
         "--transcript", str(transcript)]
    )
    assert status == TASK_GATE_REFUSE_EXIT_CODE
    assert status != 2
    assert "Write refused" in capsys.readouterr().err


@pytest.mark.usefixtures("attended", "gate_installed")
def test_an_internal_error_allows_with_one_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(**keywords: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(card_module, "_problem", broken)
    status = main(["guard", "card", "--session", SESSION, "--tool", "Edit", "--path", EDITED_FILE])
    assert status == 0
    error_lines = capsys.readouterr().err.strip().splitlines()
    assert len(error_lines) == 1
    assert "card gate error" in error_lines[0]


def _hook_env(*, tmp_path: Path, spine_body: str) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    shim = bin_dir / "spine"
    shim.write_text(f"#!/bin/sh\n{spine_body}\n", encoding="utf-8")
    shim.chmod(0o755)
    environment = dict(os.environ)
    environment["PATH"] = f"{bin_dir}{os.pathsep}{environment.get('PATH', '')}"
    return environment


def _passed_flags(*, args_file: Path) -> dict[str, str]:
    """The --name=value arguments the hook passed to spine, by name."""
    flags: dict[str, str] = {}
    for argument in args_file.read_text(encoding="utf-8").splitlines():
        if argument.startswith("--") and "=" in argument:
            name, value = argument.split("=", 1)
            flags[name] = value
    return flags


def _real_spine_env(*, tmp_path: Path) -> dict[str, str]:
    return _hook_env(tmp_path=tmp_path, spine_body=f'exec "{sys.executable}" -m spine.cli "$@"')


def _run_hook(*, payload: str, environment: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(GATE_HOOK)],
        input=payload,
        capture_output=True,
        text=True,
        env=environment,
        timeout=60,
        check=False,
    )


@pytest.mark.usefixtures("attended", "gate_installed")
def test_the_hook_refuses_an_edit_with_no_task(transcript: Path, tmp_path: Path) -> None:
    environment = _real_spine_env(tmp_path=tmp_path)
    payload = json.dumps(
        {
            "session_id": SESSION,
            "tool_name": "Edit",
            "tool_input": {"file_path": EDITED_FILE},
            "transcript_path": str(transcript),
        }
    )
    result = _run_hook(payload=payload, environment=environment)
    assert result.returncode == 2
    assert "Edit refused" in result.stderr


@pytest.mark.usefixtures("attended", "gate_installed")
def test_the_hook_passes_the_agent_type_from_tool_input_then_top_level(
    tmp_path: Path,
) -> None:
    args_file = tmp_path / "args.txt"
    environment = _hook_env(tmp_path=tmp_path, spine_body=f'printf "%s\\n" "$@" > "{args_file}"')
    launch = {"session_id": SESSION, "tool_name": "Agent", "tool_input": {"subagent_type": "Explore"}}
    _run_hook(payload=json.dumps(launch), environment=environment)
    assert _passed_flags(args_file=args_file)["--agent-type"] == "Explore"
    subagent_edit = {
        "session_id": SESSION,
        "agent_type": "plan-pressure-tester",
        "tool_name": "Write",
        "tool_input": {"file_path": EDITED_FILE},
    }
    _run_hook(payload=json.dumps(subagent_edit), environment=environment)
    passed = _passed_flags(args_file=args_file)
    assert passed["--agent-type"] == "plan-pressure-tester"
    assert passed["--session"] == SESSION


@pytest.mark.usefixtures("attended", "gate_installed")
def test_the_hook_passes_a_notebook_path_as_the_path(tmp_path: Path) -> None:
    args_file = tmp_path / "args.txt"
    environment = _hook_env(tmp_path=tmp_path, spine_body=f'printf "%s\\n" "$@" > "{args_file}"')
    edit = {
        "session_id": SESSION,
        "tool_name": "NotebookEdit",
        "tool_input": {"notebook_path": "/Users/someone/dev/repo/nb.ipynb"},
    }
    _run_hook(payload=json.dumps(edit), environment=environment)
    passed = _passed_flags(args_file=args_file)
    assert passed["--tool"] == "NotebookEdit"
    assert passed["--path"] == "/Users/someone/dev/repo/nb.ipynb"


@pytest.mark.parametrize("payload", ["", "not json", "[1, 2]", '{"tool_input": {}}'])
def test_the_hook_exits_0_on_bad_input(tmp_path: Path, payload: str) -> None:
    environment = _hook_env(tmp_path=tmp_path, spine_body="exit 2")
    assert _run_hook(payload=payload, environment=environment).returncode == 0


def test_the_hook_exits_0_when_spine_crashes(tmp_path: Path) -> None:
    environment = _hook_env(tmp_path=tmp_path, spine_body="exit 1")
    payload = json.dumps({"session_id": SESSION, "tool_name": "Edit", "tool_input": {}})
    assert _run_hook(payload=payload, environment=environment).returncode == 0


LEADING_DASH_CASES = (
    pytest.param({"tool_name": "Edit", "tool_input": {"file_path": "-notes.md"}}, {}, id="path"),
    pytest.param(
        {"tool_name": "Agent", "tool_input": {"subagent_type": "--x"}}, {}, id="agent-type"
    ),
    pytest.param(
        {"tool_name": "Edit", "tool_input": {"file_path": EDITED_FILE}},
        {SPINE_SESSION_ID_ENV_VAR: "-abc"},
        id="session",
    ),
    pytest.param({"tool_name": "-Edit", "tool_input": {}}, {}, id="tool"),
)


@pytest.mark.parametrize(("fields", "extra_env"), LEADING_DASH_CASES)
def test_a_leading_dash_value_is_not_read_as_a_flag(
    tmp_path: Path, fields: dict[str, object], extra_env: dict[str, str]
) -> None:
    """An unattended session is only warned, so the real spine must exit 0, not a usage 2."""
    environment = _real_spine_env(tmp_path=tmp_path)
    environment[CLAUDE_CODE_ENTRYPOINT_ENV_VAR] = "sdk-cli"
    environment[CLAUDE_CODE_SESSION_ATTENDED_ENV_VAR] = "0"
    environment.update(extra_env)
    result = _run_hook(payload=json.dumps({"session_id": "s1", **fields}), environment=environment)
    assert result.returncode == 0
    assert "usage:" not in result.stderr


@pytest.mark.usefixtures("attended", "gate_installed")
@pytest.mark.parametrize(("fields", "extra_env"), LEADING_DASH_CASES)
def test_a_leading_dash_value_reaches_the_gate_with_a_covering_task(
    transcript: Path, tmp_path: Path, fields: dict[str, object], extra_env: dict[str, str]
) -> None:
    """An attended session whose task is tiny is allowed; a usage error must not refuse it."""
    session = extra_env.get(SPINE_SESSION_ID_ENV_VAR, SESSION)
    task = TaskStore().add(title="Tiny", request="r", source="session", size="tiny")
    SessionTasks().bind(session_id=session, task_id=task.task_id)
    environment = _real_spine_env(tmp_path=tmp_path)
    environment.update(extra_env)
    payload = {"session_id": SESSION, "transcript_path": str(transcript), **fields}
    result = _run_hook(payload=json.dumps(payload), environment=environment)
    assert result.returncode == 0
    assert "usage:" not in result.stderr


def test_the_hook_passes_a_leading_dash_value_as_name_equals_value(tmp_path: Path) -> None:
    args_file = tmp_path / "args.txt"
    environment = _hook_env(tmp_path=tmp_path, spine_body=f'printf "%s\\n" "$@" > "{args_file}"')
    edit = {"session_id": "-abc", "tool_name": "-Edit", "tool_input": {"file_path": "-notes.md"}}
    _run_hook(payload=json.dumps(edit), environment=environment)
    passed = _passed_flags(args_file=args_file)
    assert passed == {"--tool": "-Edit", "--session": "-abc", "--path": "-notes.md"}


def test_the_hook_exits_0_when_spine_exits_2_for_a_usage_error(tmp_path: Path) -> None:
    environment = _hook_env(
        tmp_path=tmp_path,
        spine_body='echo "usage: spine guard card: error: unrecognized arguments" >&2; exit 2',
    )
    payload = json.dumps(
        {"session_id": SESSION, "tool_name": "Edit", "tool_input": {"file_path": EDITED_FILE}}
    )
    assert _run_hook(payload=payload, environment=environment).returncode == 0


def test_the_hook_refuses_only_on_the_refusal_code_with_a_reason(tmp_path: Path) -> None:
    payload = json.dumps(
        {"session_id": SESSION, "tool_name": "Edit", "tool_input": {"file_path": EDITED_FILE}}
    )
    refusing = _hook_env(
        tmp_path=tmp_path,
        spine_body=f'echo "spine: Edit refused. reason" >&2; exit {TASK_GATE_REFUSE_EXIT_CODE}',
    )
    result = _run_hook(payload=payload, environment=refusing)
    assert result.returncode == 2
    assert "Edit refused. reason" in result.stderr
    silent = _hook_env(tmp_path=tmp_path, spine_body=f"exit {TASK_GATE_REFUSE_EXIT_CODE}")
    assert _run_hook(payload=payload, environment=silent).returncode == 0
