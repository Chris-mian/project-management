"""A go grounded in Chris's own prompt: `spine task go --by request` and the gate after it."""

from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path

import pytest

from spine.cli import main
from spine.constants import TASK_SESSION_PROMPTS_KEPT
from spine.guard.card import check_card
from spine.paths import task_gate_since_path
from spine.task.model import Task, render_task
from spine.task.prompts import recent_prompts, record_prompt
from spine.task.store import SessionTasks, TaskStore
from spine.taskprompt.respond import handle

SESSION = "sess-request"
OTHER_SESSION = "sess-other"
ATTENDED_ENV = {"CLAUDE_CODE_ENTRYPOINT": "cli", "CLAUDE_CODE_SESSION_ATTENDED": "1"}
HEADLESS_ENV = {"CLAUDE_CODE_ENTRYPOINT": "sdk-cli", "CLAUDE_CODE_SESSION_ATTENDED": "0"}
CHRIS_PROMPT = (
    "run pressure test on all my open PRs since this week. and any concerns or fixes "
    + "needed, open agents to fix them."
)
CHRIS_QUOTE = "any concerns or fixes needed, open agents to fix them"
EXIT_BAD_VALUE = 5
CLEARED_ENV_VARS = (
    "SPINE_TASK_PREFIX",
    "SPINE_SESSION_ID",
    "SPINE_TASK_ID",
    "SPINE_DISABLED",
    "SPINE_TASK_GATE",
    "CLAUDE_CODE_ENTRYPOINT",
    "CLAUDE_CODE_SESSION_ATTENDED",
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDE_SESSION_ID",
)


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in CLEARED_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SPINE_HOME", str(tmp_path / "spine-home"))
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tmp_path / "tasks"))
    monkeypatch.setenv("SPINE_CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))


@pytest.fixture
def gate_on(tmp_path: Path) -> Path:
    """The gate went live an hour ago; returns a transcript for a session started now."""
    since_file = task_gate_since_path()
    since_file.parent.mkdir(parents=True, exist_ok=True)
    since_file.write_text(f"{time.time() - 3600}\n", encoding="utf-8")
    transcript = tmp_path / "transcript.jsonl"
    started = datetime.now().astimezone().isoformat()
    transcript.write_text(json.dumps({"type": "user", "timestamp": started}) + "\n")
    return transcript


def chris_types(*, prompt: str, session: str = SESSION, env: dict[str, str] = ATTENDED_ENV) -> str:
    """Run the prompt hook as if Chris typed `prompt` in `session`."""
    payload = {"session_id": session, "prompt": prompt, "hook_event_name": "UserPromptSubmit"}
    return handle(payload=payload, environ=env).render()


def big_task_with_card(*, kind: str = "code", session: str = SESSION) -> str:
    task = TaskStore().add(title="Fix review findings", request="fix them", source="session")
    assert main(["task", "start", "--session", session, "--id", task.task_id, "--size", "big"]) == 0
    TaskStore().set_section(task_id=task.task_id, section="Card", text="Goal: fix the findings")
    TaskStore().update(task_id=task.task_id, kind=kind)
    return task.task_id


def go_by_request(*, task_id: str, quote: str = CHRIS_QUOTE, session: str = SESSION) -> int:
    return main(
        ["task", "go", "--id", task_id, "--by", "request", f"--session={session}", f"--quote={quote}"]
    )


def stored(*, task_id: str) -> Task:
    found = TaskStore().get(task_id=task_id)
    assert found is not None
    return found


def agent_launch(*, transcript: Path) -> tuple[bool, str]:
    verdict = check_card(
        session_id=SESSION,
        tool="Agent",
        agent_type="general-purpose",
        transcript=str(transcript),
        environ={**os.environ, **ATTENDED_ENV},
    )
    return verdict.is_allowed, verdict.message


# ---- the worked example: a direct ask needs no second stop ---------------------------------


def test_a_direct_ask_becomes_the_go_and_the_gate_lets_agents_launch(gate_on: Path) -> None:
    chris_types(prompt=CHRIS_PROMPT)
    task_id = big_task_with_card()
    is_allowed, message = agent_launch(transcript=gate_on)
    assert not is_allowed
    assert "--by request" in message, "the refusal points at the request path"

    assert go_by_request(task_id=task_id) == 0

    task = stored(task_id=task_id)
    assert task.go_by.startswith("request ")
    assert task.step == "go"
    assert f'go from request in session {SESSION}: "{CHRIS_QUOTE}"' in render_task(task=task)
    assert agent_launch(transcript=gate_on) == (True, "")


def test_the_quote_matches_across_case_and_spacing() -> None:
    chris_types(prompt=CHRIS_PROMPT)
    task_id = big_task_with_card()
    assert go_by_request(task_id=task_id, quote="ANY concerns   or fixes\nneeded") == 0


# ---- what still stops -----------------------------------------------------------------------


def test_words_chris_never_typed_are_refused(
    gate_on: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    chris_types(prompt=CHRIS_PROMPT)
    task_id = big_task_with_card()
    assert go_by_request(task_id=task_id, quote="and also rework the whole approach") == EXIT_BAD_VALUE
    assert "not in the latest prompt" in capsys.readouterr().err
    assert stored(task_id=task_id).go_by == ""
    assert agent_launch(transcript=gate_on)[0] is False


def test_a_task_that_sends_or_posts_still_needs_chris_go(
    capsys: pytest.CaptureFixture[str],
) -> None:
    chris_types(prompt="post the summary to the team channel when done")
    task_id = big_task_with_card(kind="message")
    assert go_by_request(task_id=task_id, quote="post the summary to the team channel") == EXIT_BAD_VALUE
    assert "sends or posts" in capsys.readouterr().err
    assert stored(task_id=task_id).go_by == ""


def test_an_open_question_for_chris_still_stops(capsys: pytest.CaptureFixture[str]) -> None:
    chris_types(prompt=CHRIS_PROMPT)
    task_id = big_task_with_card()
    assert main(["task", "ask", "--id", task_id, "--question", "Rework the approach (default)?"]) == 0
    assert go_by_request(task_id=task_id) == EXIT_BAD_VALUE
    assert "open question" in capsys.readouterr().err


def test_a_headless_session_prompt_is_never_chris_words() -> None:
    chris_types(prompt=CHRIS_PROMPT, env=HEADLESS_ENV)
    assert recent_prompts(session_id=SESSION, limit=5) == []
    task_id = big_task_with_card()
    assert go_by_request(task_id=task_id) == EXIT_BAD_VALUE


def test_another_session_prompt_cannot_clear_this_task() -> None:
    chris_types(prompt=CHRIS_PROMPT, session=OTHER_SESSION)
    task_id = big_task_with_card()
    assert go_by_request(task_id=task_id) == EXIT_BAD_VALUE
    assert go_by_request(task_id=task_id, session=OTHER_SESSION) == EXIT_BAD_VALUE, "not its task"


def test_a_newer_prompt_supersedes_the_request() -> None:
    chris_types(prompt=CHRIS_PROMPT)
    chris_types(prompt="actually hold off, I want to rethink the approach first")
    task_id = big_task_with_card()
    assert go_by_request(task_id=task_id) == EXIT_BAD_VALUE


def test_a_task_the_background_runner_carries_is_refused(
    capsys: pytest.CaptureFixture[str],
) -> None:
    chris_types(prompt=CHRIS_PROMPT)
    task_id = big_task_with_card()
    TaskStore().update(task_id=task_id, prepared_by="runner")
    assert go_by_request(task_id=task_id) == EXIT_BAD_VALUE
    assert "background runner" in capsys.readouterr().err
    assert stored(task_id=task_id).go_by == ""


def test_a_task_without_a_card_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    chris_types(prompt=CHRIS_PROMPT)
    task = TaskStore().add(title="No card yet", request="x", source="session")
    main(["task", "start", "--session", SESSION, "--id", task.task_id, "--size", "big"])
    assert go_by_request(task_id=task.task_id) == EXIT_BAD_VALUE
    assert "no card" in capsys.readouterr().err


@pytest.mark.parametrize("quote", ["fix", "fix them"])
def test_a_quote_of_one_or_two_words_is_too_thin(quote: str) -> None:
    chris_types(prompt="fix them")
    task_id = big_task_with_card()
    assert go_by_request(task_id=task_id, quote=quote) == EXIT_BAD_VALUE


def test_request_needs_session_and_quote_and_only_request_takes_them() -> None:
    chris_types(prompt=CHRIS_PROMPT)
    task_id = big_task_with_card()
    assert main(["task", "go", "--id", task_id, "--by", "request"]) == EXIT_BAD_VALUE
    with_quote = ["task", "go", "--id", task_id, "--by", "cli", f"--quote={CHRIS_QUOTE}"]
    assert main(with_quote) == EXIT_BAD_VALUE
    assert stored(task_id=task_id).go_by == ""


# ---- what the prompt hook keeps -------------------------------------------------------------


def test_text_claude_code_adds_and_captures_are_not_kept() -> None:
    chris_types(prompt="<task-notification> agent finished: fix all the things </task-notification>")
    chris_types(prompt="later: look at the flaky test")
    assert recent_prompts(session_id=SESSION, limit=5) == []


def test_a_prompt_with_a_unicode_line_separator_stays_one_prompt() -> None:
    chris_types(prompt=CHRIS_PROMPT)
    chris_types(prompt="fix the findings\u2028on every open PR please")
    assert recent_prompts(session_id=SESSION, limit=5)[-1].startswith("fix the findings")
    task_id = big_task_with_card()
    assert go_by_request(task_id=task_id, quote="on every open PR") == 0


def test_only_the_newest_prompts_are_kept() -> None:
    for number in range(TASK_SESSION_PROMPTS_KEPT + 5):
        assert record_prompt(session_id=SESSION, text=f"prompt {number}")
    kept = recent_prompts(session_id=SESSION, limit=TASK_SESSION_PROMPTS_KEPT + 5)
    assert len(kept) == TASK_SESSION_PROMPTS_KEPT
    assert kept[-1] == f"prompt {TASK_SESSION_PROMPTS_KEPT + 4}"


def test_the_hook_go_still_works_alongside() -> None:
    task_id = big_task_with_card()
    TaskStore().update(task_id=task_id, step="card_ready")
    assert SessionTasks().current(session_id=SESSION) == task_id
    chris_types(prompt="go")
    assert stored(task_id=task_id).go_by.startswith("hook ")
