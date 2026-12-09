"""The card gate (`spine guard card`) and its PreToolUse hook."""

from __future__ import annotations

import json
import os
import subprocess
import sys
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
def test_a_closed_task_does_not_cover_new_work(transcript: Path) -> None:
    task = _bound_task(size="tiny")
    TaskStore().update(task_id=task.task_id, step="done")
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


@pytest.mark.usefixtures("attended", "gate_installed")
def test_a_card_that_skipped_a_must_read_does_not_pass(transcript: Path, tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    _write_registry(
        body=_registry_with_must_read(docs_dir=docs, must_read='["README.md", "/abs/policy.md"]')
    )
    _bound_task(size="small", card=True, goal="alpha")
    _append(transcript=transcript, text=_read_line(file_path=str(docs / "README.md")))
    verdict = _check(transcript=transcript)
    assert verdict.is_allowed is False
    assert "/abs/policy.md" in verdict.message
    assert "README.md" not in verdict.message.split("not opened")[1]
    _append(transcript=transcript, text=_read_line(file_path="/abs/policy.md"))
    assert _check(transcript=transcript).message == ""


@pytest.mark.usefixtures("attended", "gate_installed")
def test_a_glob_entry_clears_once_a_matching_file_is_read(transcript: Path, tmp_path: Path) -> None:
    docs = tmp_path / "docs"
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
    _write_registry(
        body=_registry_with_must_read(docs_dir=tmp_path, must_read='["/abs/policy.md"]')
    )
    _bound_task(size="small", card=True, goal="alpha")
    _append(transcript=transcript, text=_read_line(file_path="/abs/policy.md", call_id="toolu_1"))
    _append(transcript=transcript, text=_failed_result_line(call_id="toolu_1"))
    assert _check(transcript=transcript).is_allowed is False
    _append(transcript=transcript, text=_read_line(file_path="/abs/policy.md", call_id="toolu_2"))
    assert _check(transcript=transcript).message == ""


@pytest.mark.usefixtures("attended", "gate_installed")
def test_only_the_transcript_tail_is_scanned_for_reads(
    transcript: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_registry(
        body=_registry_with_must_read(docs_dir=tmp_path, must_read='["/abs/policy.md"]')
    )
    _bound_task(size="small", card=True, goal="alpha")
    _append(transcript=transcript, text=_read_line(file_path="/abs/policy.md"))
    _append(transcript=transcript, text=json.dumps({"filler": "x" * 4096}) + "\n")
    monkeypatch.setattr(card_module, "TRANSCRIPT_TAIL_BYTES", 2048)
    assert _check(transcript=transcript).is_allowed is False
    _append(transcript=transcript, text=_read_line(file_path="/abs/policy.md"))
    assert _check(transcript=transcript).message == ""


@pytest.mark.usefixtures("attended", "gate_installed")
def test_a_failing_must_read_helper_requires_nothing(
    transcript: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from spine.context import render

    def broken(**keywords: object) -> None:
        raise RuntimeError("boom")

    _write_registry(
        body=_registry_with_must_read(docs_dir=tmp_path, must_read='["/abs/policy.md"]')
    )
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
def test_the_cli_exits_2_with_the_reason_on_stderr(
    transcript: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    status = main(
        ["guard", "card", "--session", SESSION, "--tool", "Write", "--path", EDITED_FILE,
         "--transcript", str(transcript)]
    )
    assert status == 2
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
    environment = _hook_env(
        tmp_path=tmp_path, spine_body=f'exec "{sys.executable}" -m spine.cli "$@"'
    )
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
    assert "Explore" in args_file.read_text(encoding="utf-8").splitlines()
    subagent_edit = {
        "session_id": SESSION,
        "agent_type": "plan-pressure-tester",
        "tool_name": "Write",
        "tool_input": {"file_path": EDITED_FILE},
    }
    _run_hook(payload=json.dumps(subagent_edit), environment=environment)
    passed = args_file.read_text(encoding="utf-8").splitlines()
    assert passed[passed.index("--agent-type") + 1] == "plan-pressure-tester"
    assert passed[passed.index("--session") + 1] == SESSION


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
    passed = args_file.read_text(encoding="utf-8").splitlines()
    assert passed[passed.index("--tool") + 1] == "NotebookEdit"
    assert passed[passed.index("--path") + 1] == "/Users/someone/dev/repo/nb.ipynb"


@pytest.mark.parametrize("payload", ["", "not json", "[1, 2]", '{"tool_input": {}}'])
def test_the_hook_exits_0_on_bad_input(tmp_path: Path, payload: str) -> None:
    environment = _hook_env(tmp_path=tmp_path, spine_body="exit 2")
    assert _run_hook(payload=payload, environment=environment).returncode == 0


def test_the_hook_exits_0_when_spine_crashes(tmp_path: Path) -> None:
    environment = _hook_env(tmp_path=tmp_path, spine_body="exit 1")
    payload = json.dumps({"session_id": SESSION, "tool_name": "Edit", "tool_input": {}})
    assert _run_hook(payload=payload, environment=environment).returncode == 0
