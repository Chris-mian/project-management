"""The `claude` command line client the sweep and card learning fall back to."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from spine.classify.cli_client import (
    CLI_CALL_TIMEOUT_SECONDS,
    ClaudeCliClient,
    cli_client_or_none,
    is_auth_failure,
)
from spine.classify.client import ModelUnavailableError, first_text_block
from spine.tasklearn.judge import ModelCorrectionJudge
from spine.tasksweep.finder import WantFinder
from spine.tasksweep.transcripts import TypedMessage

SCHEMA = {"type": "object", "properties": {"match": {"type": "integer"}}}
REQUEST = {
    "model": "claude-opus-5",
    "max_tokens": 100,
    "output_config": {"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
    "system": [{"type": "text", "text": "Be brief."}],
    "messages": [{"role": "user", "content": "hello"}],
}


class AuthenticationError(Exception):
    """Named like the SDK's error for a rejected key."""


class RecordedRun:
    """Stands in for subprocess.run and keeps what it was called with."""

    def __init__(self, *, stdout: str, stderr: str = "") -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.calls: list[dict[str, object]] = []

    def __call__(self, command: list[str], **keywords: object) -> subprocess.CompletedProcess[str]:
        self.calls.append({"command": command, **keywords})
        return subprocess.CompletedProcess(
            args=command, returncode=0, stdout=self.stdout, stderr=self.stderr
        )


def _patch_run(monkeypatch: pytest.MonkeyPatch, *, stdout: str) -> RecordedRun:
    recorded = RecordedRun(stdout=stdout)
    monkeypatch.setattr("spine.classify.cli_client.subprocess.run", recorded)
    return recorded


def test_the_call_loads_no_user_settings_keeps_no_transcript_and_drops_the_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "rejected-key")
    recorded = _patch_run(
        monkeypatch, stdout=json.dumps({"is_error": False, "structured_output": {"match": 2}})
    )
    response = ClaudeCliClient(binary="/bin/claude").messages.create(**REQUEST)
    assert json.loads(first_text_block(response=response)) == {"match": 2}
    call = recorded.calls[0]
    command = call["command"]
    assert command[:2] == ["/bin/claude", "-p"]
    assert command[command.index("--setting-sources") + 1] == "project"
    assert command[command.index("--tools") + 1] == ""
    assert "--no-session-persistence" in command
    assert command[command.index("--system-prompt") + 1] == "Be brief."
    assert json.loads(command[command.index("--json-schema") + 1]) == SCHEMA
    assert command[command.index("--effort") + 1] == "low"
    assert call["input"] == "hello"
    assert "ANTHROPIC_API_KEY" not in call["env"]
    assert not (Path(str(call["cwd"])) / ".claude").exists()


def test_plain_result_text_is_used_when_there_is_no_structured_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_run(monkeypatch, stdout=json.dumps({"result": "{\"match\": 0}", "stop_reason": "x"}))
    response = ClaudeCliClient(binary="claude").messages.create(**REQUEST)
    assert first_text_block(response=response) == '{"match": 0}'
    assert response.stop_reason == "x"


@pytest.mark.parametrize(
    "stdout",
    [
        json.dumps({"is_error": True, "result": "Not logged in"}),
        "not json at all",
        json.dumps(["a", "list"]),
    ],
)
def test_a_failed_call_is_model_unavailable(monkeypatch: pytest.MonkeyPatch, stdout: str) -> None:
    _patch_run(monkeypatch, stdout=stdout)
    with pytest.raises(ModelUnavailableError):
        ClaudeCliClient(binary="claude").messages.create(**REQUEST)


def test_a_timeout_is_model_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    def time_out(command: list[str], **keywords: object) -> None:
        raise subprocess.TimeoutExpired(cmd=command, timeout=1)

    monkeypatch.setattr("spine.classify.cli_client.subprocess.run", time_out)
    with pytest.raises(ModelUnavailableError):
        ClaudeCliClient(binary="claude").messages.create(**REQUEST)


def test_the_call_timeout_defaults_to_the_long_limit_and_can_be_shortened(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    structured = json.dumps({"is_error": False, "structured_output": {"match": 1}})
    recorded = _patch_run(monkeypatch, stdout=structured)
    ClaudeCliClient(binary="claude").messages.create(**REQUEST)
    monkeypatch.setenv("SPINE_MODEL_CLI", "on")
    monkeypatch.setattr("spine.classify.cli_client.shutil.which", lambda name: "/bin/claude")
    short = cli_client_or_none(timeout_seconds=8)
    assert short is not None
    short.messages.create(**REQUEST)
    assert [call["timeout"] for call in recorded.calls] == [CLI_CALL_TIMEOUT_SECONDS, 8]


def test_the_client_is_none_when_switched_off_or_not_installed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert cli_client_or_none() is None  # the test suite switches it off
    monkeypatch.setenv("SPINE_MODEL_CLI", "on")
    monkeypatch.setattr("spine.classify.cli_client.shutil.which", lambda name: None)
    monkeypatch.setattr("spine.classify.cli_client.Path.home", lambda: tmp_path)
    assert cli_client_or_none() is None
    monkeypatch.setattr("spine.classify.cli_client.shutil.which", lambda name: "/bin/claude")
    assert isinstance(cli_client_or_none(), ClaudeCliClient)


def test_only_a_rejected_key_counts_as_an_auth_failure() -> None:
    assert is_auth_failure(failure=AuthenticationError("401"))
    assert not is_auth_failure(failure=RuntimeError("503 overloaded"))


class RejectingClient:
    """An API client whose key is turned down on every call."""

    def __init__(self) -> None:
        self.messages = self
        self.calls = 0

    def create(self, **request: object) -> object:
        self.calls += 1
        raise AuthenticationError("401 invalid x-api-key")


def _use_the_command_line(monkeypatch: pytest.MonkeyPatch, *, structured: dict) -> RecordedRun:
    monkeypatch.setenv("SPINE_MODEL_CLI", "on")
    monkeypatch.setattr("spine.classify.cli_client.shutil.which", lambda name: "/bin/claude")
    return _patch_run(
        monkeypatch, stdout=json.dumps({"is_error": False, "structured_output": structured})
    )


def test_the_judge_falls_back_to_the_login_when_the_key_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded = _use_the_command_line(monkeypatch, structured={"match": 1})
    rejecting = RejectingClient()
    judge = ModelCorrectionJudge(client=rejecting)
    assert judge.same_as(kind="code", correction="b", earlier=["a"]) == 0
    assert judge.same_as(kind="code", correction="c", earlier=["a"]) == 0
    assert rejecting.calls == 1  # the rejected key is not tried again
    assert len(recorded.calls) == 2


def test_the_judge_uses_the_login_when_no_key_is_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    recorded = _use_the_command_line(monkeypatch, structured={"match": 0})
    assert ModelCorrectionJudge().same_as(kind="code", correction="b", earlier=["a"]) is None
    assert len(recorded.calls) == 1


def test_another_api_failure_does_not_fall_back(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded = _use_the_command_line(monkeypatch, structured={"match": 1})

    class Overloaded:
        def __init__(self) -> None:
            self.messages = self

        def create(self, **request: object) -> object:
            raise RuntimeError("503 overloaded")

    with pytest.raises(ModelUnavailableError, match="503 overloaded"):
        ModelCorrectionJudge(client=Overloaded()).same_as(
            kind="code", correction="b", earlier=["a"]
        )
    assert recorded.calls == []


def test_the_sweep_finder_falls_back_to_the_login_when_the_key_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded = _use_the_command_line(monkeypatch, structured={"wants": []})
    rejecting = RejectingClient()
    message = TypedMessage.__new__(TypedMessage)
    finder = WantFinder(client=rejecting)
    monkeypatch.setattr(
        "spine.tasksweep.finder.build_user_prompt", lambda **keywords: ("prompt", {})
    )
    assert finder.find(main_request="r", messages=[message], existing_titles=[]) == ()
    assert rejecting.calls == 1
    assert len(recorded.calls) == 1


def test_a_key_without_the_sdk_installed_also_uses_the_login(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "some-key")
    recorded = _use_the_command_line(monkeypatch, structured={"match": 1})

    def sdk_missing() -> None:
        raise ModelUnavailableError("anthropic is not installed")

    monkeypatch.setattr("spine.tasklearn.judge.load_anthropic_client", sdk_missing)
    monkeypatch.setattr("spine.tasksweep.finder.load_anthropic_client", sdk_missing)
    assert ModelCorrectionJudge().same_as(kind="code", correction="b", earlier=["a"]) == 0
    assert isinstance(WantFinder()._ensure_client(), ClaudeCliClient)
    assert len(recorded.calls) == 1
