"""The Stop hook helper: task freshness, missing card, reply check, once per turn."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from spine.cli import main
from spine.constants import (
    SPINE_CLAUDE_CONFIG_DIR_ENV_VAR,
    SPINE_HOME_ENV_VAR,
    SPINE_TASKS_DIR_ENV_VAR,
    TASK_GATE_SINCE_FILE_NAME,
)
from spine.task.store import SessionTasks, TaskStore
from spine.taskstop import decide
from spine.taskstop.reply import load_asked_words, reply_problems
from spine.taskstop.transcript import read_turn_tail

REPO_ROOT = Path(__file__).resolve().parent.parent
HOOK_PATH = REPO_ROOT / "hooks" / "spine-task-stop.sh"
SESSION_ID = "session-stop"
ATTENDED = {"CLAUDE_CODE_SESSION_ATTENDED": "1", "CLAUDE_CODE_ENTRYPOINT": "cli"}
UNATTENDED = {"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"}
CLEAN_REPLY = "Done. The tests pass."
SCRUBBED_ENV_VARS = (
    "SPINE_TASK_ID",
    "SPINE_DISABLED",
    "SPINE_TASK_GATE",
    "SPINE_SESSION_ID",
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDE_SESSION_ID",
    "CLAUDE_CODE_SESSION_ATTENDED",
    "CLAUDE_CODE_ENTRYPOINT",
)


@pytest.fixture(autouse=True)
def isolated_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(SPINE_HOME_ENV_VAR, str(tmp_path / "spine-home"))
    monkeypatch.setenv(SPINE_TASKS_DIR_ENV_VAR, str(tmp_path / "tasks"))
    monkeypatch.setenv(SPINE_CLAUDE_CONFIG_DIR_ENV_VAR, str(tmp_path / "claude-config"))
    for name in SCRUBBED_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    _write_gate_since(moment=datetime.now(UTC) - timedelta(days=1))


def _gate_since_path() -> Path:
    return Path(os.environ[SPINE_HOME_ENV_VAR]) / TASK_GATE_SINCE_FILE_NAME


def _write_gate_since(*, moment: datetime) -> None:
    path = _gate_since_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(moment.isoformat(), encoding="utf-8")


def _stamp(*, moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _user_prompt(*, text: str, moment: datetime, uuid: str) -> dict:
    return {
        "type": "user",
        "isSidechain": False,
        "uuid": uuid,
        "timestamp": _stamp(moment=moment),
        "message": {"role": "user", "content": text},
    }


def _tool_use(*, tool_id: str, moment: datetime, is_sidechain: bool = False) -> dict:
    return {
        "type": "assistant",
        "isSidechain": is_sidechain,
        "timestamp": _stamp(moment=moment),
        "message": {
            "role": "assistant",
            "content": [{"type": "tool_use", "id": tool_id, "name": "Bash", "input": {}}],
        },
    }


def _tool_result(*, tool_id: str, moment: datetime) -> dict:
    return {
        "type": "user",
        "isSidechain": False,
        "timestamp": _stamp(moment=moment),
        "toolUseResult": {"stdout": "ok"},
        "message": {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": tool_id, "content": "ok"}],
        },
    }


def _turn_entries(*, start: datetime, tool_calls: int, prefix: str, uuid: str) -> list[dict]:
    entries = [_user_prompt(text=f"please do {prefix}", moment=start, uuid=uuid)]
    for index in range(tool_calls):
        moment = start + timedelta(seconds=index + 1)
        tool_id = f"{prefix}-tool-{index}"
        entries.append(_tool_use(tool_id=tool_id, moment=moment))
        entries.append(_tool_result(tool_id=tool_id, moment=moment))
    return entries


def _write_transcript(*, path: Path, entries: list[dict], padding: str = "") -> Path:
    lines = [json.dumps(entry) for entry in entries]
    path.write_text(padding + "\n".join(lines) + "\n", encoding="utf-8")
    return path


def _transcript(
    *, tmp_path: Path, tool_calls: int, start: datetime, earlier_calls: int = 0
) -> Path:
    earlier = _turn_entries(
        start=start - timedelta(hours=1), tool_calls=earlier_calls, prefix="old", uuid="turn-old"
    )
    current = _turn_entries(start=start, tool_calls=tool_calls, prefix="now", uuid="turn-now")
    return _write_transcript(path=tmp_path / "transcript.jsonl", entries=earlier + current)


def _payload(*, transcript: Path, reply: str = CLEAN_REPLY, is_active: bool = False) -> dict:
    return {
        "session_id": SESSION_ID,
        "transcript_path": str(transcript),
        "hook_event_name": "Stop",
        "stop_hook_active": is_active,
        "last_assistant_message": reply,
    }


def _bound_task(*, title: str = "Writer stalls") -> str:
    task = TaskStore().add(title=title, request=title, source="t")
    SessionTasks().bind(session_id=SESSION_ID, task_id=task.task_id)
    return task.task_id


def _record_step(*, task_id: str) -> None:
    assert main(["task", "step", "--id", task_id, "--result", "halfway"]) == 0


def _future() -> datetime:
    return datetime.now(UTC) + timedelta(minutes=10)


def _past() -> datetime:
    return datetime.now(UTC) - timedelta(minutes=10)


# ---- (a) task record left untouched -------------------------------------------------------


def test_a_task_left_untouched_by_a_working_turn_asks_for_a_step(tmp_path: Path) -> None:
    task_id = _bound_task()
    transcript = _transcript(tmp_path=tmp_path, tool_calls=3, start=_future())
    reason = decide(payload=_payload(transcript=transcript), environ=ATTENDED)
    assert reason is not None
    assert f"spine task step --id {task_id}" in reason


def test_a_step_recorded_during_the_turn_passes(tmp_path: Path) -> None:
    task_id = _bound_task()
    transcript = _transcript(tmp_path=tmp_path, tool_calls=5, start=_past())
    _record_step(task_id=task_id)
    assert decide(payload=_payload(transcript=transcript), environ=ATTENDED) is None


def test_a_step_recorded_before_the_turn_does_not_count(tmp_path: Path) -> None:
    task_id = _bound_task()
    _record_step(task_id=task_id)
    transcript = _transcript(tmp_path=tmp_path, tool_calls=5, start=_future())
    reason = decide(payload=_payload(transcript=transcript), environ=ATTENDED)
    assert reason is not None and f"spine task step --id {task_id}" in reason


def test_writes_by_hooks_during_the_turn_do_not_count_as_a_step(tmp_path: Path) -> None:
    task_id = _bound_task()
    transcript = _transcript(tmp_path=tmp_path, tool_calls=5, start=_past())
    store = TaskStore()
    store.log(task_id=task_id, event="go from chris")
    store.log(task_id=task_id, event="taskfresh: pull request merged")
    store.update(task_id=task_id, step="working")
    reason = decide(payload=_payload(transcript=transcript), environ=ATTENDED)
    assert reason is not None and f"spine task step --id {task_id}" in reason


@pytest.mark.parametrize(("offset_seconds", "is_blocked"), [(0, False), (-2, True)])
def test_a_step_in_the_same_second_as_the_turn_start_counts(
    tmp_path: Path, offset_seconds: int, is_blocked: bool
) -> None:
    task_id = _bound_task()
    start = _past().replace(microsecond=532_000)
    transcript = _transcript(tmp_path=tmp_path, tool_calls=3, start=start)
    step_moment = start.replace(microsecond=0) + timedelta(seconds=offset_seconds)
    stamp = step_moment.astimezone().isoformat(timespec="seconds")
    TaskStore().append(task_id=task_id, section="Log", line=f"- {stamp} step working")
    reason = decide(payload=_payload(transcript=transcript), environ=ATTENDED)
    assert (reason is not None) is is_blocked


def test_fewer_than_three_tool_calls_does_not_ask_for_a_step(tmp_path: Path) -> None:
    _bound_task()
    transcript = _transcript(tmp_path=tmp_path, tool_calls=2, start=_future())
    assert decide(payload=_payload(transcript=transcript), environ=ATTENDED) is None


def test_the_session_override_picks_the_task(tmp_path: Path) -> None:
    task = TaskStore().add(title="Override task", request="Override task", source="t")
    SessionTasks().bind(session_id="session-override", task_id=task.task_id)
    transcript = _transcript(tmp_path=tmp_path, tool_calls=3, start=_future())
    payload = _payload(transcript=transcript)
    assert decide(payload=payload, environ=ATTENDED) is None
    reason = decide(payload=payload, environ=ATTENDED, session_override="session-override")
    assert reason is not None and f"--id {task.task_id}" in reason


def test_tool_calls_from_an_earlier_turn_are_not_counted(tmp_path: Path) -> None:
    _bound_task()
    transcript = _transcript(tmp_path=tmp_path, tool_calls=1, start=_future(), earlier_calls=20)
    assert decide(payload=_payload(transcript=transcript), environ=ATTENDED) is None


def test_spine_task_id_applies_in_a_session_that_is_not_attended(tmp_path: Path) -> None:
    task = TaskStore().add(title="Worker task", request="Worker task", source="t")
    transcript = _transcript(tmp_path=tmp_path, tool_calls=4, start=_future())
    environ = {**UNATTENDED, "SPINE_TASK_ID": task.task_id}
    reason = decide(payload=_payload(transcript=transcript), environ=environ)
    assert reason is not None and f"--id {task.task_id}" in reason


def test_a_done_task_is_named_and_offers_reopen(tmp_path: Path) -> None:
    task_id = _bound_task()
    TaskStore().update(task_id=task_id, step="done")
    transcript = _transcript(tmp_path=tmp_path, tool_calls=8, start=_future())
    reason = decide(payload=_payload(transcript=transcript), environ=ATTENDED)
    assert reason is not None and "no task on record" not in reason
    assert f"task {task_id} is already done" in reason
    assert f"spine task reopen --id {task_id}" in reason and "spine task start" in reason


# ---- (b) no task on record ----------------------------------------------------------------


def test_eight_tool_calls_with_no_task_asks_for_a_card(tmp_path: Path) -> None:
    transcript = _transcript(tmp_path=tmp_path, tool_calls=8, start=_past())
    reason = decide(payload=_payload(transcript=transcript), environ=ATTENDED)
    assert reason is not None
    assert f"spine task start --session {SESSION_ID}" in reason


def test_seven_tool_calls_with_no_task_passes(tmp_path: Path) -> None:
    transcript = _transcript(tmp_path=tmp_path, tool_calls=7, start=_past())
    assert decide(payload=_payload(transcript=transcript), environ=ATTENDED) is None


def test_a_waived_session_is_not_asked_for_a_card(tmp_path: Path) -> None:
    SessionTasks().waive(session_id=SESSION_ID)
    transcript = _transcript(tmp_path=tmp_path, tool_calls=12, start=_past())
    assert decide(payload=_payload(transcript=transcript), environ=ATTENDED) is None


# ---- who is checked, and how often --------------------------------------------------------


def test_stop_hook_active_skips_everything(tmp_path: Path) -> None:
    transcript = _transcript(tmp_path=tmp_path, tool_calls=12, start=_past())
    payload = _payload(transcript=transcript, is_active=True)
    assert decide(payload=payload, environ=ATTENDED) is None


def test_an_unattended_session_is_left_alone(tmp_path: Path) -> None:
    transcript = _transcript(tmp_path=tmp_path, tool_calls=12, start=_past())
    assert decide(payload=_payload(transcript=transcript), environ=UNATTENDED) is None
    attended_but_sdk = {"CLAUDE_CODE_SESSION_ATTENDED": "1", "CLAUDE_CODE_ENTRYPOINT": "sdk-cli"}
    assert decide(payload=_payload(transcript=transcript), environ=attended_but_sdk) is None
    terminal_but_unattended = {"CLAUDE_CODE_ENTRYPOINT": "cli"}
    assert decide(payload=_payload(transcript=transcript), environ=terminal_but_unattended) is None


def test_spine_disabled_skips_everything(tmp_path: Path) -> None:
    transcript = _transcript(tmp_path=tmp_path, tool_calls=12, start=_past())
    environ = {**ATTENDED, "SPINE_DISABLED": "1"}
    assert decide(payload=_payload(transcript=transcript), environ=environ) is None


def test_the_task_gate_kill_switch_skips_everything(tmp_path: Path) -> None:
    transcript = _transcript(tmp_path=tmp_path, tool_calls=12, start=_past())
    environ = {**ATTENDED, "SPINE_TASK_GATE": " OFF "}
    assert decide(payload=_payload(transcript=transcript), environ=environ) is None


def test_no_gate_since_file_only_warns(tmp_path: Path) -> None:
    _gate_since_path().unlink()
    transcript = _transcript(tmp_path=tmp_path, tool_calls=12, start=_past())
    assert decide(payload=_payload(transcript=transcript), environ=ATTENDED) is None


def test_a_session_started_before_the_gate_only_warns(tmp_path: Path) -> None:
    start = _past()
    transcript = _transcript(tmp_path=tmp_path, tool_calls=12, start=start)
    _write_gate_since(moment=start)
    assert decide(payload=_payload(transcript=transcript), environ=ATTENDED) is None


def test_a_session_with_an_unknown_start_only_warns(tmp_path: Path) -> None:
    payload = _payload(transcript=tmp_path / "missing.jsonl", reply="R1 and R3 are done.")
    assert decide(payload=payload, environ=ATTENDED) is None


def test_spine_task_id_still_needs_a_session_newer_than_the_gate(tmp_path: Path) -> None:
    task = TaskStore().add(title="Worker task", request="Worker task", source="t")
    transcript = _transcript(tmp_path=tmp_path, tool_calls=4, start=_future())
    _gate_since_path().unlink()
    environ = {**UNATTENDED, "SPINE_TASK_ID": task.task_id}
    assert decide(payload=_payload(transcript=transcript), environ=environ) is None


def test_a_turn_is_blocked_at_most_once(tmp_path: Path) -> None:
    transcript = _transcript(tmp_path=tmp_path, tool_calls=12, start=_past())
    payload = _payload(transcript=transcript)
    assert decide(payload=payload, environ=ATTENDED) is not None
    assert decide(payload=payload, environ=ATTENDED) is None


def test_a_later_turn_is_blocked_again(tmp_path: Path) -> None:
    start = _past()
    turn_a = _turn_entries(start=start, tool_calls=12, prefix="a", uuid="turn-a")
    transcript = _write_transcript(path=tmp_path / "t.jsonl", entries=turn_a)
    payload = _payload(transcript=transcript)
    assert decide(payload=payload, environ=ATTENDED) is not None
    turn_b = _turn_entries(
        start=start + timedelta(minutes=1), tool_calls=8, prefix="b", uuid="turn-b"
    )
    _write_transcript(path=transcript, entries=turn_a + turn_b)
    assert decide(payload=payload, environ=ATTENDED) is not None
    assert decide(payload=payload, environ=ATTENDED) is None


def test_the_first_failed_check_wins(tmp_path: Path) -> None:
    _bound_task()
    transcript = _transcript(tmp_path=tmp_path, tool_calls=3, start=_future())
    payload = _payload(transcript=transcript, reply="Plan B broke.")
    reason = decide(payload=payload, environ=ATTENDED)
    assert reason is not None and "spine task step" in reason and "Plan B" not in reason


def test_a_bad_reply_blocks_when_the_work_checks_pass(tmp_path: Path) -> None:
    transcript = _transcript(tmp_path=tmp_path, tool_calls=0, start=_past())
    payload = _payload(transcript=transcript, reply="I went with Plan B, U5 and R7.")
    reason = decide(payload=payload, environ=ATTENDED)
    assert reason is not None and "Plan B, U5, R7" in reason


# ---- transcript tail ------------------------------------------------------------------------


def test_the_tail_reader_finds_the_turn_without_reading_the_whole_file(tmp_path: Path) -> None:
    start = _past()
    padding_line = json.dumps(_user_prompt(text="x" * 500, moment=start, uuid="pad")) + "\n"
    entries = _turn_entries(start=start, tool_calls=6, prefix="now", uuid="turn-now")
    transcript = _write_transcript(
        path=tmp_path / "big.jsonl", entries=entries, padding=padding_line * 4000
    )
    assert transcript.stat().st_size > 2_000_000
    turn = read_turn_tail(transcript_path=transcript, max_bytes=16_384, chunk_bytes=1_000)
    assert turn.tool_calls == 6
    assert turn.turn_id == "turn-now"


def test_the_tail_reader_reports_a_lower_bound_when_the_turn_is_too_long(tmp_path: Path) -> None:
    transcript = _transcript(tmp_path=tmp_path, tool_calls=200, start=_past())
    turn = read_turn_tail(transcript_path=transcript, max_bytes=4_096, chunk_bytes=512)
    assert turn.started_at is None
    assert 0 < turn.tool_calls < 200


def test_sidechain_meta_and_stop_feedback_entries_do_not_end_the_turn(tmp_path: Path) -> None:
    start = _past()
    entries = _turn_entries(start=start, tool_calls=2, prefix="now", uuid="turn-now")
    later = start + timedelta(seconds=30)
    meta = _user_prompt(text="Base directory for this skill", moment=later, uuid="meta")
    meta["isMeta"] = True
    feedback = _user_prompt(text="Stop hook feedback:\nBlocked", moment=later, uuid="feedback")
    sidechain_prompt = _user_prompt(text="subagent prompt", moment=later, uuid="side")
    sidechain_prompt["isSidechain"] = True
    entries += [
        meta,
        feedback,
        sidechain_prompt,
        _tool_use(tool_id="side-1", moment=later, is_sidechain=True),
        _tool_use(tool_id="now-tool-0", moment=later),
        _tool_use(tool_id="after-1", moment=later),
    ]
    transcript = _write_transcript(path=tmp_path / "t.jsonl", entries=entries)
    turn = read_turn_tail(transcript_path=transcript)
    assert turn.turn_id == "turn-now"
    assert turn.tool_calls == 3


def test_a_compact_summary_does_not_end_the_turn(tmp_path: Path) -> None:
    start = _past()
    entries = _turn_entries(start=start, tool_calls=2, prefix="now", uuid="turn-now")
    later = start + timedelta(seconds=30)
    summary = _user_prompt(text="This session is being continued", moment=later, uuid="summary")
    summary["isCompactSummary"] = True
    entries += [summary, _tool_use(tool_id="after-1", moment=later)]
    transcript = _write_transcript(path=tmp_path / "t.jsonl", entries=entries)
    turn = read_turn_tail(transcript_path=transcript)
    assert turn.turn_id == "turn-now"
    assert turn.tool_calls == 3


def test_a_half_written_last_line_and_a_missing_file_are_tolerated(tmp_path: Path) -> None:
    transcript = _transcript(tmp_path=tmp_path, tool_calls=4, start=_past())
    with transcript.open("a", encoding="utf-8") as handle:
        handle.write('{"type": "assistant", "message": {"content": [{"type": "tool_')
    assert read_turn_tail(transcript_path=transcript).tool_calls == 4
    assert read_turn_tail(transcript_path=tmp_path / "missing.jsonl").tool_calls == 0


# ---- (c) reply check ------------------------------------------------------------------------


def _lines(count: int) -> str:
    return "\n".join(f"line {index} of plain prose" for index in range(count))


def test_a_long_reply_without_headers_fails() -> None:
    assert reply_problems(text=_lines(41), asked_words=())
    assert not reply_problems(text=_lines(40), asked_words=())
    assert not reply_problems(text="## Overview\n" + _lines(60), asked_words=())


def test_fenced_code_does_not_count_toward_the_length() -> None:
    reply = _lines(10) + "\n```\n" + _lines(60) + "\n```\n"
    assert not reply_problems(text=reply, asked_words=())


def test_unexplained_labels_fail() -> None:
    problems = reply_problems(text="A4 is done and R2 is next; Plan B stays.", asked_words=())
    assert len(problems) == 1
    assert "A4, R2, Plan B" in problems[0]


@pytest.mark.parametrize(
    "reply",
    [
        "Two ways to fix it:\n1. Retry the write.\n2. Rebuild the index.\nI'd go with option 1.",
        "Choices:\n- 1) Retry the write.\n- 2) Rebuild the index.\nOption 2 is safer.",
        "Moved uploads to Cloudflare R2 and the L2 cache is warm.",
        "This is a P1 for the team and a P2 for us.",
    ],
)
def test_a_numbered_list_explains_its_options_and_common_names_pass(reply: str) -> None:
    assert reply_problems(text=reply, asked_words=()) == ()


def test_an_option_number_missing_from_the_list_still_fails() -> None:
    reply = "Two ways:\n1. Retry the write.\n2. Rebuild the index.\nI'd go with option 3."
    problems = reply_problems(text=reply, asked_words=())
    assert problems and "explains: Option 3." in problems[0]


@pytest.mark.parametrize(
    ("reply", "labels"),
    [
        ("Hides only reach lists under option 2. Option 1 covers removals.", "Option 2, Option 1"),
        ("Q5–Q8 are still open.", "Q5, Q8"),
        ("Check the P7 and P9 lines.", "P7, P9"),
        ("R1 and R3 are done.", "R1, R3"),
        ("We went with option 4.", "Option 4"),
        ("Cloudflare R2 holds it; we went with option 4.", "Option 4"),
    ],
)
def test_labels_seen_in_real_replies_still_fail(reply: str, labels: str) -> None:
    problems = reply_problems(text=reply, asked_words=())
    assert problems and f"explains: {labels}." in problems[0]


@pytest.mark.parametrize(
    "reply",
    [
        "A4: the cache fix. Later, A4 landed.",
        "The cache fix (A4) landed.",
        "A4 - the cache fix landed.",
        "A4 — the cache fix landed.",
        "**A4**: the cache fix landed.",
        "## Plan B\nRetry the job with a smaller batch.",
        "| U5 | the writer change |",
        "T42 and D7 are open, see #123 and P0 through P3.",
        "Run `U5` or see\n```\nR2 here\n```",
        "Buckets live in S3; ship it in Q4.",
        "K8s, sharing-v2, ABC-212 and https://example.com/A4 are fine.",
        "That is the plan I proposed.",
        "It answers the audit's open question Q7.",
        "Product questions Q1–Q8 are waiting on review.",
        "Blocked on a product call (Q5–Q8).",
        "Budget cap per debate (W38 hit $541).",
        "Cloudflare R2 holds the files.",
        "The L2 cache misses more now.",
        "Moved the job to a G5 instance.",
        "Uploads land in the B2 bucket.",
        "Added a C4 diagram for the service.",
        "The bug is at card.py:L42.",
        "See card.py:L42 and the U5 note.",
        "See reply.py:12-L40 and the U5 note.",
        "`R1` and U5 are done.",
        "U5 is done\n```\nR1 R2 R3\n```",
    ],
)
def test_explained_or_exempt_labels_pass(reply: str) -> None:
    assert reply_problems(text=reply, asked_words=()) == ()


def test_asked_about_words_fail_unless_explained(tmp_path: Path) -> None:
    words_file = tmp_path / "asked-about-words.txt"
    words_file.write_text("# words\nbackfill\n- hydrate\n\nproject role\n", encoding="utf-8")
    words = load_asked_words(path=words_file)
    assert words == ("backfill", "hydrate", "project role")
    problems = reply_problems(text="We backfill rows, then the Project  role.", asked_words=words)
    assert problems and "backfill, project role" in problems[0]
    explained = "Backfill (filling in old rows) runs tonight; `hydrate` is a command."
    assert reply_problems(text=explained, asked_words=words) == ()
    assert load_asked_words(path=tmp_path / "missing.txt") == ()


def test_the_asked_about_words_file_feeds_the_hook(tmp_path: Path) -> None:
    config_dir = tmp_path / "claude-config"
    config_dir.mkdir()
    (config_dir / "asked-about-words.txt").write_text("hydrate\n", encoding="utf-8")
    transcript = _transcript(tmp_path=tmp_path, tool_calls=0, start=_past())
    payload = _payload(transcript=transcript, reply="We hydrate the cache first.")
    reason = decide(payload=payload, environ=ATTENDED)
    assert reason is not None and "hydrate" in reason


# ---- CLI and hook ---------------------------------------------------------------------------


def test_cli_prints_the_block_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name, value in ATTENDED.items():
        monkeypatch.setenv(name, value)
    transcript = _transcript(tmp_path=tmp_path, tool_calls=9, start=_past())
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(_payload(transcript=transcript))))
    assert main(["taskstop", "check"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["decision"] == "block" and "spine task start" in printed["reason"]


def test_cli_prints_nothing_for_garbage_input(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name, value in ATTENDED.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(sys, "stdin", io.StringIO("not json"))
    assert main(["taskstop", "check"]) == 0
    assert capsys.readouterr().out == ""


def _run_hook(
    *, tmp_path: Path, payload: dict, extra_env: dict[str, str]
) -> subprocess.CompletedProcess:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = {key: value for key, value in os.environ.items() if key not in SCRUBBED_ENV_VARS}
    env.update({"HOME": str(home), "PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin"})
    env.update(extra_env)
    return subprocess.run(
        ["bash", str(HOOK_PATH)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )


def test_the_hook_script_blocks_and_honours_spine_disabled(tmp_path: Path) -> None:
    transcript = _transcript(tmp_path=tmp_path, tool_calls=9, start=_past())
    payload = _payload(transcript=transcript)
    disabled = _run_hook(
        tmp_path=tmp_path, payload=payload, extra_env={**ATTENDED, "SPINE_DISABLED": "1"}
    )
    assert disabled.returncode == 0 and disabled.stdout == ""
    blocked = _run_hook(tmp_path=tmp_path, payload=payload, extra_env=ATTENDED)
    assert blocked.returncode == 0
    assert json.loads(blocked.stdout)["decision"] == "block"


def test_the_hook_script_honours_the_task_gate_kill_switch(tmp_path: Path) -> None:
    transcript = _transcript(tmp_path=tmp_path, tool_calls=9, start=_past())
    extra_env = {**ATTENDED, "SPINE_TASK_GATE": "off"}
    result = _run_hook(
        tmp_path=tmp_path, payload=_payload(transcript=transcript), extra_env=extra_env
    )
    assert result.returncode == 0 and result.stdout == ""


def test_the_hook_script_passes_a_session_id_that_starts_with_a_dash(tmp_path: Path) -> None:
    session_id = "-dash-session"
    task = TaskStore().add(title="Dash task", request="Dash task", source="t")
    SessionTasks().bind(session_id=session_id, task_id=task.task_id)
    transcript = _transcript(tmp_path=tmp_path, tool_calls=3, start=_future())
    extra_env = {**ATTENDED, "SPINE_SESSION_ID": session_id}
    result = _run_hook(
        tmp_path=tmp_path, payload=_payload(transcript=transcript), extra_env=extra_env
    )
    assert result.returncode == 0
    assert f"--id {task.task_id}" in json.loads(result.stdout)["reason"]


def test_the_hook_script_prints_nothing_when_spine_fails(tmp_path: Path) -> None:
    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir()
    fake_spine = bin_dir / "spine"
    fake_spine.write_text(
        '#!/bin/sh\necho \'{"decision":"block","reason":"half"}\'\nexit 3\n', encoding="utf-8"
    )
    fake_spine.chmod(0o755)
    transcript = _transcript(tmp_path=tmp_path, tool_calls=9, start=_past())
    env = {"HOME": str(tmp_path), "PATH": f"{bin_dir}:/usr/bin:/bin", **ATTENDED}
    result = subprocess.run(
        ["bash", str(HOOK_PATH)],
        input=json.dumps(_payload(transcript=transcript)),
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0 and result.stdout == ""


def test_the_hook_script_passes_the_session_from_its_own_helper(tmp_path: Path) -> None:
    task = TaskStore().add(title="Env task", request="Env task", source="t")
    SessionTasks().bind(session_id="session-from-env", task_id=task.task_id)
    transcript = _transcript(tmp_path=tmp_path, tool_calls=3, start=_future())
    extra_env = {**ATTENDED, "SPINE_SESSION_ID": "session-from-env"}
    result = _run_hook(
        tmp_path=tmp_path, payload=_payload(transcript=transcript), extra_env=extra_env
    )
    assert result.returncode == 0
    assert f"--id {task.task_id}" in json.loads(result.stdout)["reason"]


def test_the_hook_script_exits_zero_without_spine(tmp_path: Path) -> None:
    """Smoke test: with no `spine` on PATH, a payload that would block prints nothing."""
    transcript = _transcript(tmp_path=tmp_path, tool_calls=12, start=_past())
    env = {"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", **ATTENDED}
    result = subprocess.run(
        ["bash", str(HOOK_PATH)],
        input=json.dumps(_payload(transcript=transcript)),
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0 and result.stdout == ""
