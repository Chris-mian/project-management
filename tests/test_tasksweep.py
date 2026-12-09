"""`spine tasksweep`: transcript filtering, the model call through a fake client, memory, CLI."""

from __future__ import annotations

import json
import os
import plistlib
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from spine.classify.client import ModelUnavailableError
from spine.cli import main
from spine.task import store as store_module
from spine.task.store import TaskStore
from spine.tasksweep import run_sweep
from spine.tasksweep.finder import WantFinder, matching_span
from spine.tasksweep.memory import SweptMemory
from spine.tasksweep.sweep import Sweeper
from spine.tasksweep.transcripts import (
    clean_typed_text,
    has_privilege_stamp,
    is_excluded_folder,
    parse_duration,
    read_session,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
PLIST_PATH = REPO_ROOT / "launchd" / "com.chrisliu.spine-task-sweep.plist.template"
WANT = "We should also add retries to the uploader at some point."
MAIN_REQUEST = "Fix the flaky login test."


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SPINE_HOME", str(tmp_path / "spine-home"))
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tmp_path / "tasks"))
    monkeypatch.setenv("SPINE_CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    monkeypatch.setenv("SPINE_CLAUDE_PROJECTS_DIR", str(tmp_path / "projects"))
    monkeypatch.delenv("SPINE_TASK_PREFIX", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    def refuse_to_reach_the_api() -> None:
        raise ModelUnavailableError("the sweep model is offline in tests")

    monkeypatch.setattr("spine.tasksweep.finder.load_anthropic_client", refuse_to_reach_the_api)
    return tmp_path / "projects"


class FakeClient:
    """Stands in for anthropic.Anthropic; answers with every message containing a target."""

    def __init__(self, *, targets: tuple[str, ...] = (WANT,), stop_reason: str = "end_turn"):
        self.targets = targets
        self.stop_reason = stop_reason
        self.calls: list[dict[str, object]] = []
        self.failure: Exception | None = None
        self.messages = SimpleNamespace(create=self.create)

    def payloads(self) -> list[dict[str, Any]]:
        return [json.loads(call["messages"][0]["content"]) for call in self.calls]  # type: ignore[index]

    def sent_texts(self) -> list[str]:
        return [entry["text"] for payload in self.payloads() for entry in payload["messages"]]

    def create(self, **request: object) -> SimpleNamespace:
        self.calls.append(request)
        if self.failure is not None:
            raise self.failure
        payload = json.loads(request["messages"][0]["content"])  # type: ignore[index]
        wants = [
            {"message_id": entry["id"], "sentence": target, "title": "Add uploader retries"}
            for entry in payload["messages"]
            for target in self.targets
            if target in entry["text"]
        ]
        block = SimpleNamespace(type="text", text=json.dumps({"wants": wants}))
        return SimpleNamespace(stop_reason=self.stop_reason, content=[block])


def stamp(*, minutes_ago: int) -> str:
    return (datetime.now(UTC) - timedelta(minutes=minutes_ago)).isoformat().replace("+00:00", "Z")


def typed(text: str, *, minutes_ago: int = 5, uuid: str | None = None, **extra: object) -> dict:
    line: dict[str, object] = {
        "type": "user",
        "uuid": uuid or f"u-{abs(hash((text, minutes_ago)))}",
        "sessionId": "sess-1",
        "timestamp": stamp(minutes_ago=minutes_ago),
        "cwd": "/Users/chrisliu/dev/glockenspiel",
        "entrypoint": "cli",
        "origin": {"kind": "human"},
        "promptSource": "typed",
        "message": {"role": "user", "content": text},
    }
    line.update(extra)
    return line


def write_transcript(
    root: Path, folder: str, lines: list[dict], *, session: str = "sess-1", sub: str = ""
) -> Path:
    directory = root / folder / sub if sub else root / folder
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{session}.jsonl"
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    return path


def standard_session() -> list[dict]:
    return [
        typed(MAIN_REQUEST, minutes_ago=30, uuid="u-main"),
        typed(f"Looks good. {WANT}", minutes_ago=10, uuid="u-want"),
    ]


def sweep(*, client: FakeClient, since: str = "1h", dry_run: bool = False) -> int:
    return run_sweep(since=since, is_dry_run=dry_run, client=client)


# ---- parsing and filters -----------------------------------------------------------------


def test_parse_duration_accepts_minutes_hours_days_weeks() -> None:
    assert parse_duration(text="90m") == timedelta(minutes=90)
    assert parse_duration(text="1h") == timedelta(hours=1)
    assert parse_duration(text="7d") == timedelta(days=7)
    assert parse_duration(text="2w") == timedelta(weeks=2)
    with pytest.raises(ValueError):
        parse_duration(text="soon")


@pytest.mark.parametrize(
    "name",
    [
        "-Users-chrisliu-personal-romp",
        "-private-tmp",
        "-private-var-folders-5p-T-romp-tests-x",
        "-Users-chrisliu--local-state-romp-judge-scratch",
        "-private-tmp-claude-502-s-1-scratchpad",
    ],
)
def test_personal_scratch_and_temp_folders_are_excluded(name: str) -> None:
    assert is_excluded_folder(name=name)


def test_work_folders_are_not_excluded() -> None:
    assert not is_excluded_folder(name="-Users-chrisliu-dev-glockenspiel")
    assert not is_excluded_folder(name="-Users-chrisliu")


@pytest.mark.parametrize(
    "text",
    [
        "ATTORNEY-CLIENT PRIVILEGED draft below",
        "see the A/C PRIV memo",
        "PRIV: notes from counsel",
        "ACP - do not forward",
        "attorney work product",
        "PRIVILEGED & CONFIDENTIAL",
        "PRIVILEGED  &  CONFIDENTIAL with odd spacing",
    ],
)
def test_privilege_stamps_are_detected(text: str) -> None:
    assert has_privilege_stamp(text=text)


def test_words_that_only_contain_a_stamp_are_not_stamps() -> None:
    assert not has_privilege_stamp(text="private clips need a privacy review; acpi is unrelated")


def test_clean_text_strips_spliced_blocks_and_skips_captures() -> None:
    raw = "fix it\n<system-reminder>hook said things</system-reminder>"
    assert clean_typed_text(raw=raw, has_origin=True) == "fix it"
    assert clean_typed_text(raw="later: write the doc", has_origin=True) is None
    pasted = 'look at this\n<pasted_content id="5c03">\nlog lines\n</pasted_content id="5c03">\n'
    assert clean_typed_text(raw=pasted, has_origin=True) == "look at this"
    assert (
        clean_typed_text(raw="<pasted_content id='1'>x</pasted_content>", has_origin=True) is None
    )


def test_read_session_keeps_only_what_chris_typed(isolated_env: Path) -> None:
    lines = [
        typed(MAIN_REQUEST, minutes_ago=30),
        typed("tool output", toolUseResult={"stdout": "x"}),
        typed("[block]", message={"role": "user", "content": [{"type": "tool_result"}]}),
        typed("<system-reminder>ctx</system-reminder>", isMeta=True, origin=None),
        typed("<task-notification>done</task-notification>", origin={"kind": "task-notification"}),
        typed("Summary of the earlier conversation", isCompactSummary=True, origin=None),
        typed("Stop hook feedback: blocked", origin=None, promptSource=None),
        typed("subagent prompt", isSidechain=True),
        typed(f"PRIV memo. {WANT}"),
        typed(f"{WANT}\n<pasted_content id='1'>ATTORNEY WORK PRODUCT</pasted_content>"),
        typed("too old to sweep", minutes_ago=600),
        typed("Also, remember the dashboard copy."),
    ]
    path = write_transcript(isolated_env, "-Users-chrisliu-dev-glockenspiel", lines)
    session = read_session(path=path, since=datetime.now(UTC) - timedelta(hours=1))
    assert session is not None
    assert session.main_request == MAIN_REQUEST
    assert [message.text for message in session.messages] == [
        MAIN_REQUEST,
        "Also, remember the dashboard copy.",
    ]


def test_headless_sessions_are_skipped(isolated_env: Path) -> None:
    lines = [typed(WANT, entrypoint="sdk-cli")]
    path = write_transcript(isolated_env, "-Users-chrisliu-dev", lines)
    assert read_session(path=path, since=datetime.now(UTC) - timedelta(hours=1)) is None


def test_legacy_lines_without_origin_count_only_in_interactive_sessions(isolated_env: Path) -> None:
    lines = [
        typed(MAIN_REQUEST, origin=None, promptSource=None),
        typed("<command-name>/model</command-name>", origin=None, promptSource=None),
    ]
    path = write_transcript(isolated_env, "-Users-chrisliu-dev", lines)
    session = read_session(path=path, since=datetime.now(UTC) - timedelta(hours=1))
    assert session is not None
    assert [message.text for message in session.messages] == [MAIN_REQUEST]
    for entrypoint in ("vscode", ""):
        other = [typed(MAIN_REQUEST, origin=None, promptSource=None, entrypoint=entrypoint)]
        path = write_transcript(isolated_env, "-Users-chrisliu-dev", other, session="sess-ide")
        assert read_session(path=path, since=datetime.now(UTC) - timedelta(hours=1)) is None


def test_meta_lines_are_skipped_even_when_they_look_typed(isolated_env: Path) -> None:
    lines = [
        typed(MAIN_REQUEST, minutes_ago=30),
        typed("Base directory for this skill: /x. Do the thing.", isMeta=True, origin=None),
    ]
    path = write_transcript(isolated_env, "-Users-chrisliu-dev", lines)
    session = read_session(path=path, since=datetime.now(UTC) - timedelta(hours=1))
    assert session is not None
    assert [message.text for message in session.messages] == [MAIN_REQUEST]


def test_main_request_is_the_first_typed_message_even_outside_the_window(
    isolated_env: Path,
) -> None:
    lines = [
        typed("The real first request.", minutes_ago=180),
        typed("A recent message.", minutes_ago=10),
    ]
    path = write_transcript(isolated_env, "-Users-chrisliu-dev", lines)
    session = read_session(path=path, since=datetime.now(UTC) - timedelta(hours=1))
    assert session is not None
    assert session.main_request == "The real first request."
    assert [message.text for message in session.messages] == ["A recent message."]


# ---- the run -----------------------------------------------------------------------------


def test_run_adds_suggested_tasks_with_sentence_session_and_time(isolated_env: Path) -> None:
    write_transcript(isolated_env, "-Users-chrisliu-dev-glockenspiel", standard_session())
    client = FakeClient()
    assert sweep(client=client) == 0
    tasks = TaskStore().all()
    assert len(tasks) == 1
    task = tasks[0]
    assert task.step == "suggested"
    assert task.source == "sweep"
    assert task.request == WANT
    assert task.title == "Add uploader retries"
    assert task.field(key="session") == "sess-1"
    assert task.field(key="said_at")
    assert task.field(key="said_in") == "/Users/chrisliu/dev/glockenspiel"
    assert "created from sweep" in task.section(name="Log")
    payload = client.payloads()[0]
    assert payload["main_request"] == MAIN_REQUEST


def test_second_run_sends_nothing_and_suggests_nothing(isolated_env: Path) -> None:
    write_transcript(isolated_env, "-Users-chrisliu-dev-glockenspiel", standard_session())
    first = FakeClient()
    sweep(client=first)
    second = FakeClient()
    sweep(client=second)
    assert second.calls == []
    assert len(TaskStore().all()) == 1


def test_same_sentence_in_a_new_message_is_suggested_once(isolated_env: Path) -> None:
    write_transcript(isolated_env, "-Users-chrisliu-dev-glockenspiel", standard_session())
    sweep(client=FakeClient())
    write_transcript(
        isolated_env,
        "-Users-chrisliu-dev",
        [typed("Other work.", uuid="u-o"), typed(WANT.upper(), uuid="u-again")],
        session="sess-2",
    )
    sweep(client=FakeClient(targets=(WANT.upper(),)))
    assert len(TaskStore().all()) == 1


def test_existing_tasks_are_sent_and_matching_requests_are_not_added(isolated_env: Path) -> None:
    TaskStore().add(title="Uploader retries", request=WANT, source="later")
    write_transcript(isolated_env, "-Users-chrisliu-dev-glockenspiel", standard_session())
    client = FakeClient()
    sweep(client=client)
    assert client.payloads()[0]["existing_tasks"] == ["Uploader retries"]
    assert len(TaskStore().all()) == 1


def test_sentence_not_in_the_message_is_dropped(isolated_env: Path) -> None:
    write_transcript(isolated_env, "-Users-chrisliu-dev-glockenspiel", standard_session())
    client = FakeClient()
    original = client.create

    def invent(**request: object) -> SimpleNamespace:
        response = original(**request)
        wants = json.loads(response.content[0].text)["wants"]
        for want in wants:
            want["sentence"] = "Rewrite the whole app in Rust."
        response.content[0].text = json.dumps(
            {"wants": wants + [{"message_id": "m99", "sentence": WANT, "title": "x"}]}
        )
        return response

    client.messages = SimpleNamespace(create=invent)
    sweep(client=client)
    assert TaskStore().all() == ()


def test_excluded_folders_and_subagents_are_never_sent(isolated_env: Path) -> None:
    secret = "Personal: book the dentist later."
    for folder in ("-Users-chrisliu-personal-notes", "-private-tmp", "-Users-chrisliu-x-scratch"):
        write_transcript(isolated_env, folder, [typed(secret)])
    write_transcript(
        isolated_env,
        "-Users-chrisliu-dev",
        [typed(secret)],
        session="agent-1",
        sub="sess-9/subagents",
    )
    client = FakeClient(targets=(secret,))
    sweep(client=client)
    assert client.calls == []
    assert TaskStore().all() == ()


def test_privileged_message_is_never_sent_or_stored(isolated_env: Path) -> None:
    privileged = f"A/C PRIV - {WANT}"
    write_transcript(
        isolated_env,
        "-Users-chrisliu-dev",
        [typed(MAIN_REQUEST, uuid="u-a"), typed(privileged, uuid="u-b")],
    )
    client = FakeClient()
    sweep(client=client)
    assert all("PRIV" not in text for text in client.sent_texts())
    assert TaskStore().all() == ()
    database = (Path(os.environ["SPINE_HOME"]) / "task_sweep.sqlite3").read_bytes()
    assert b"PRIV" not in database and b"uploader" not in database


def test_dry_run_prints_a_table_and_adds_nothing(
    isolated_env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_transcript(isolated_env, "-Users-chrisliu-dev-glockenspiel", standard_session())
    assert sweep(client=FakeClient(), since="7d", dry_run=True) == 0
    output = capsys.readouterr()
    header, row = output.out.splitlines()
    assert header.split()[:3] == ["WHEN", "SESSION", "TITLE"]
    assert WANT in row and "sess-1" in row
    assert "would add 1 suggestion(s)" in output.err
    assert TaskStore().all() == ()
    later = FakeClient()
    sweep(client=later)
    assert len(later.calls) == 1
    assert len(TaskStore().all()) == 1


def test_api_error_logs_one_line_exits_zero_and_retries_next_time(
    isolated_env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_transcript(isolated_env, "-Users-chrisliu-dev-glockenspiel", standard_session())
    failing = FakeClient()
    failing.failure = RuntimeError("overloaded")
    assert sweep(client=failing) == 0
    err_lines = capsys.readouterr().err.strip().splitlines()
    assert len(err_lines) == 1 and "overloaded" in err_lines[0]
    assert TaskStore().all() == ()
    sweep(client=FakeClient())
    assert len(TaskStore().all()) == 1


def test_refused_batch_is_counted_and_not_retried(
    isolated_env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_transcript(isolated_env, "-Users-chrisliu-dev-glockenspiel", standard_session())
    sweep(client=FakeClient(stop_reason="refusal"))
    assert "1 batch(es) declined" in capsys.readouterr().err
    assert TaskStore().all() == ()
    again = FakeClient()
    sweep(client=again)
    assert again.calls == []


def test_a_sentence_must_match_whole_words_and_the_request_is_chris_text() -> None:
    assert matching_span(sentence="add retries", text="we should readd retries later") is None
    assert matching_span(sentence="add retr", text="we should add retries later") is None
    assert (
        matching_span(sentence="we SHOULD add  retries.", text="ok. We should\nadd retries. Bye")
        == "We should add retries."
    )
    assert matching_span(sentence="add retries!", text="please add retries") == "add retries"


def test_stored_request_is_the_span_chris_typed_not_the_model_text(isolated_env: Path) -> None:
    write_transcript(isolated_env, "-Users-chrisliu-dev-glockenspiel", standard_session())
    client = FakeClient()
    original = client.create

    def lowercase(**request: object) -> SimpleNamespace:
        response = original(**request)
        wants = json.loads(response.content[0].text)["wants"]
        for want in wants:
            want["sentence"] = want["sentence"].lower()
        response.content[0].text = json.dumps({"wants": wants})
        return response

    client.messages = SimpleNamespace(create=lowercase)
    sweep(client=client)
    (task,) = TaskStore().all()
    assert task.request == WANT


def test_each_suggestion_is_one_write_and_one_commit(
    isolated_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    messages: list[str] = []
    real_sync = store_module.sync

    def counting_sync(**kwargs: object) -> object:
        messages.append(str(kwargs["message"]))
        return real_sync(**kwargs)

    monkeypatch.setattr(store_module, "sync", counting_sync)
    write_transcript(isolated_env, "-Users-chrisliu-dev-glockenspiel", standard_session())
    sweep(client=FakeClient())
    assert len(messages) == 1
    (task,) = TaskStore().all()
    assert task.field(key="session") == "sess-1"


def test_privileged_task_titles_are_never_sent(isolated_env: Path) -> None:
    TaskStore().add(title="A/C PRIV review", request="x", source="later")
    TaskStore().add(title="Plain chore", request="y", source="later")
    write_transcript(isolated_env, "-Users-chrisliu-dev-glockenspiel", standard_session())
    client = FakeClient()
    sweep(client=client)
    assert client.payloads()[0]["existing_tasks"] == ["Plain chore"]


def test_a_dropped_suggestion_is_not_suggested_again_from_a_new_message(
    isolated_env: Path,
) -> None:
    write_transcript(isolated_env, "-Users-chrisliu-dev-glockenspiel", standard_session())
    sweep(client=FakeClient())
    (first,) = TaskStore().all()
    TaskStore().update(task_id=first.task_id, step="dropped")
    write_transcript(
        isolated_env,
        "-Users-chrisliu-dev",
        [typed("Other work.", uuid="u-o"), typed(WANT, uuid="u-again")],
        session="sess-2",
    )
    sweep(client=FakeClient())
    assert [task.step for task in TaskStore().all()] == ["dropped"]


def test_the_same_sentence_twice_in_one_run_adds_one_task(
    isolated_env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_transcript(
        isolated_env,
        "-Users-chrisliu-dev-glockenspiel",
        [
            typed(MAIN_REQUEST, minutes_ago=30, uuid="u-main"),
            typed(f"First. {WANT}", minutes_ago=20, uuid="u-1"),
            typed(f"Again. {WANT}", minutes_ago=10, uuid="u-2"),
        ],
    )
    sweep(client=FakeClient(), dry_run=True)
    assert "would add 1 suggestion(s)" in capsys.readouterr().err
    sweep(client=FakeClient())
    assert len(TaskStore().all()) == 1


def test_after_failed_runs_the_next_run_reaches_back_to_the_last_success(
    isolated_env: Path,
) -> None:
    now = datetime.now(UTC)

    def sweeper(*, client: FakeClient) -> Sweeper:
        return Sweeper(finder=WantFinder(client=client), store=TaskStore(), memory=SweptMemory())

    sweeper(client=FakeClient()).run(
        root=isolated_env, since=timedelta(hours=1), now=now - timedelta(hours=3)
    )
    write_transcript(
        isolated_env,
        "-Users-chrisliu-dev-glockenspiel",
        [
            typed(MAIN_REQUEST, minutes_ago=170, uuid="u-main"),
            typed(f"Looks good. {WANT}", minutes_ago=150, uuid="u-want"),
        ],
    )
    failing = FakeClient()
    failing.failure = RuntimeError("overloaded")
    with pytest.raises(ModelUnavailableError):
        sweeper(client=failing).run(
            root=isolated_env, since=timedelta(hours=1), now=now - timedelta(hours=1)
        )
    sweeper(client=FakeClient()).run(root=isolated_env, since=timedelta(hours=1), now=now)
    assert [task.request for task in TaskStore().all()] == [WANT]


# ---- CLI and plist -----------------------------------------------------------------------


def test_cli_without_api_key_logs_one_line_and_exits_zero(
    isolated_env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_transcript(isolated_env, "-Users-chrisliu-dev-glockenspiel", standard_session())
    assert main(["tasksweep", "run", "--since", "1h"]) == 0
    err_lines = capsys.readouterr().err.strip().splitlines()
    assert len(err_lines) == 1 and "ANTHROPIC_API_KEY" in err_lines[0]
    assert TaskStore().all() == ()


def test_cli_dry_run_uses_the_projects_dir_flag(
    isolated_env: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other_root = tmp_path / "elsewhere"
    write_transcript(other_root, "-Users-chrisliu-dev", standard_session())
    client = FakeClient()
    loader: Callable[[], FakeClient] = lambda: client
    monkeypatch.setattr("spine.tasksweep.finder.load_anthropic_client", loader)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    code = main(
        ["tasksweep", "run", "--since", "7d", "--dry-run", "--projects-dir", str(other_root)]
    )
    assert code == 0
    assert WANT in capsys.readouterr().out
    assert TaskStore().all() == ()


def test_cli_rejects_a_bad_duration(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["tasksweep", "run", "--since", "soon"]) == 2


def test_plist_runs_the_sweep_hourly() -> None:
    with PLIST_PATH.open("rb") as handle:
        plist = plistlib.load(handle)
    assert plist["Label"] == "com.chrisliu.spine-task-sweep"
    assert plist["StartInterval"] == 3600
    command = plist["ProgramArguments"][-1]
    assert "tasksweep run --since" in command
    assert "--dry-run" not in command
    assert "$HOME" not in command and "__HOME__/.local/bin/spine" in command


def test_memory_holds_no_message_text(tmp_path: Path) -> None:
    memory = SweptMemory(db_path=tmp_path / "m.sqlite3")
    memory.mark_swept(message_ids=["u-1"], session_id="s")
    memory.mark_suggested(sentence=WANT, session_id="s", task_id="T1")
    assert memory.was_swept(message_id="u-1")
    assert memory.was_suggested(sentence=f"  {WANT.lower()}  ")
    assert b"uploader" not in (tmp_path / "m.sqlite3").read_bytes()
