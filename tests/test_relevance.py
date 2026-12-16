"""The model relevance judge: prompts, answer parsing and client fallback, with fake clients."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass

import pytest

from spine.classify.client import ModelUnavailableError
from spine.relevance import (
    RELEVANCE_MODEL_ID,
    RELEVANCE_TIMEOUT_SECONDS,
    CatalogEntry,
    ModelRelevanceJudge,
    default_judge,
    parse_keys,
)

CATALOG = (
    CatalogEntry(
        key="alpha/download-rules",
        project_name="alpha",
        title="Download rules",
        brief="Who may download or remix a track.",
    ),
    CatalogEntry(
        key="data-deletion/runbook",
        project_name="data-deletion",
        title="Deletion runbook",
        brief="How a deletion request is processed.",
    ),
)
PROJECTS = (
    CatalogEntry(key="alpha", project_name="alpha", title="Alpha", brief="Download rules."),
    CatalogEntry(key="beta", project_name="beta", title="Beta", brief="Billing pages."),
)


@dataclass(frozen=True, slots=True)
class FakeBlock:
    text: str
    type: str = "text"


@dataclass(frozen=True, slots=True)
class FakeResponse:
    content: tuple[FakeBlock, ...]
    stop_reason: str | None = "end_turn"


class FakeClient:
    """Answers every call with one fixed text and records the requests."""

    def __init__(self, *, text: str, stop_reason: str | None = "end_turn") -> None:
        self.messages = self
        self.text = text
        self.stop_reason = stop_reason
        self.requests: list[dict[str, object]] = []

    def create(self, **request: object) -> FakeResponse:
        self.requests.append(request)
        return FakeResponse(content=(FakeBlock(text=self.text),), stop_reason=self.stop_reason)


class AuthenticationError(Exception):
    """Named like the SDK's error for a rejected key."""


class RejectingClient:
    def __init__(self) -> None:
        self.messages = self
        self.calls = 0

    def create(self, **request: object) -> object:
        self.calls += 1
        raise AuthenticationError("401 invalid x-api-key")


def _answer(*keys: str) -> str:
    return json.dumps({"keys": list(keys)})


def _user_text(request: dict[str, object]) -> str:
    return request["messages"][0]["content"]  # type: ignore[index]


def _system_text(request: dict[str, object]) -> str:
    return request["system"][0]["text"]  # type: ignore[index]


def test_docs_prompt_lists_every_entry_and_says_none_is_valid() -> None:
    client = FakeClient(text=_answer("alpha/download-rules"))
    chosen = ModelRelevanceJudge(client=client).relevant_docs(
        task="let a listener remix a track", catalog=CATALOG
    )
    assert chosen == ("alpha/download-rules",)
    request = client.requests[0]
    user_text = _user_text(request)
    assert "let a listener remix a track" in user_text
    assert (
        "- key: data-deletion/runbook | project: data-deletion | title: Deletion runbook"
        + " | brief: How a deletion request is processed."
    ) in user_text
    system_text = _system_text(request)
    assert "Prefer few" in system_text
    assert "not relevance" in system_text
    assert "none" in system_text
    assert request["model"] == RELEVANCE_MODEL_ID
    schema = request["output_config"]["format"]["schema"]  # type: ignore[index]
    assert schema["required"] == ["keys"]


def test_change_prompt_carries_title_body_paths_and_projects() -> None:
    client = FakeClient(text=_answer("beta"))
    chosen = ModelRelevanceJudge(client=client).projects_for_change(
        title="Fix invoice rounding",
        body="Rounds totals to cents.",
        paths=["billing/invoice.py"],
        projects=PROJECTS,
    )
    assert chosen == ("beta",)
    request = client.requests[0]
    user_text = _user_text(request)
    for expected in ("Fix invoice rounding", "Rounds totals to cents.", "billing/invoice.py"):
        assert expected in user_text
    assert "- key: alpha | project: alpha | title: Alpha | brief: Download rules." in user_text
    system_text = _system_text(request)
    assert "merged" in system_text
    assert "None is a valid answer" in system_text


def test_keys_not_offered_and_repeats_are_dropped() -> None:
    client = FakeClient(text=_answer("made-up", "data-deletion/runbook", "data-deletion/runbook"))
    chosen = ModelRelevanceJudge(client=client).relevant_docs(task="t", catalog=CATALOG)
    assert chosen == ("data-deletion/runbook",)


def test_an_empty_answer_means_none_relevant() -> None:
    judge = ModelRelevanceJudge(client=FakeClient(text=_answer()))
    assert judge.relevant_docs(task="t", catalog=CATALOG) == ()
    assert judge.projects_for_change(title="t", body="", paths=[], projects=PROJECTS) == ()


def test_an_empty_catalog_makes_no_call() -> None:
    client = FakeClient(text=_answer())
    judge = ModelRelevanceJudge(client=client)
    assert judge.relevant_docs(task="t", catalog=()) == ()
    assert judge.projects_for_change(title="t", body="", paths=[], projects=()) == ()
    assert client.requests == []


def test_a_refusal_is_model_unavailable() -> None:
    judge = ModelRelevanceJudge(client=FakeClient(text=_answer(), stop_reason="refusal"))
    with pytest.raises(ModelUnavailableError):
        judge.relevant_docs(task="t", catalog=CATALOG)


def test_structured_output_from_the_command_line_is_not_a_refusal() -> None:
    client = FakeClient(text=_answer("alpha"), stop_reason="tool_use")
    judge = ModelRelevanceJudge(client=client)
    assert judge.projects_for_change(title="t", body="", paths=[], projects=PROJECTS) == ("alpha",)


@pytest.mark.parametrize("text", ["not json", "[]", '{"other": []}', '{"keys": "alpha"}'])
def test_an_unreadable_answer_is_model_unavailable(text: str) -> None:
    judge = ModelRelevanceJudge(client=FakeClient(text=text))
    with pytest.raises(ModelUnavailableError):
        judge.projects_for_change(title="t", body="", paths=[], projects=PROJECTS)


def test_another_api_failure_is_model_unavailable() -> None:
    class Overloaded:
        def __init__(self) -> None:
            self.messages = self

        def create(self, **request: object) -> object:
            raise RuntimeError("503 overloaded")

    with pytest.raises(ModelUnavailableError, match="503 overloaded"):
        ModelRelevanceJudge(client=Overloaded()).relevant_docs(task="t", catalog=CATALOG)


def test_no_key_and_no_command_line_is_model_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ModelUnavailableError):
        default_judge().relevant_docs(task="t", catalog=CATALOG)


class RecordedRun:
    """Stands in for subprocess.run and keeps what it was called with."""

    def __init__(self, *, structured: dict[str, object]) -> None:
        self.stdout = json.dumps(
            {"is_error": False, "structured_output": structured, "stop_reason": "tool_use"}
        )
        self.calls: list[dict[str, object]] = []

    def __call__(self, command: list[str], **keywords: object) -> subprocess.CompletedProcess[str]:
        self.calls.append({"command": command, **keywords})
        return subprocess.CompletedProcess(
            args=command, returncode=0, stdout=self.stdout, stderr=""
        )


def _use_the_command_line(
    monkeypatch: pytest.MonkeyPatch, *, structured: dict[str, object]
) -> RecordedRun:
    monkeypatch.setenv("SPINE_MODEL_CLI", "on")
    monkeypatch.setattr("spine.classify.cli_client.shutil.which", lambda name: "/bin/claude")
    recorded = RecordedRun(structured=structured)
    monkeypatch.setattr("spine.classify.cli_client.subprocess.run", recorded)
    return recorded


def test_no_key_uses_the_login_with_the_short_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    recorded = _use_the_command_line(monkeypatch, structured={"keys": ["alpha/download-rules"]})
    chosen = ModelRelevanceJudge().relevant_docs(task="t", catalog=CATALOG)
    assert chosen == ("alpha/download-rules",)
    assert len(recorded.calls) == 1
    assert recorded.calls[0]["timeout"] == RELEVANCE_TIMEOUT_SECONDS


def test_a_rejected_key_falls_back_to_the_login(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded = _use_the_command_line(monkeypatch, structured={"keys": ["beta"]})
    rejecting = RejectingClient()
    judge = ModelRelevanceJudge(client=rejecting)
    for _ in range(2):
        chosen = judge.projects_for_change(title="t", body="", paths=[], projects=PROJECTS)
        assert chosen == ("beta",)
    assert rejecting.calls == 1  # the rejected key is not tried again
    assert len(recorded.calls) == 2
    assert recorded.calls[0]["timeout"] == RELEVANCE_TIMEOUT_SECONDS


def test_a_key_gets_a_bounded_sdk_client(monkeypatch: pytest.MonkeyPatch) -> None:
    options: dict[str, object] = {}
    bounded = FakeClient(text=_answer("alpha"))

    class SdkClient:
        def with_options(self, **keywords: object) -> FakeClient:
            options.update(keywords)
            return bounded

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr("spine.relevance.load_anthropic_client", lambda: SdkClient())
    judge = ModelRelevanceJudge()
    assert judge.projects_for_change(title="t", body="", paths=[], projects=PROJECTS) == ("alpha",)
    assert options == {"timeout": RELEVANCE_TIMEOUT_SECONDS, "max_retries": 0}
    assert len(bounded.requests) == 1


def test_only_unknown_keys_is_model_unavailable_not_none() -> None:
    with pytest.raises(ModelUnavailableError):
        parse_keys(payload='{"keys": ["not-offered", 3]}', allowed=["alpha:one"])


def test_some_unknown_keys_are_dropped_and_the_rest_kept() -> None:
    assert parse_keys(payload='{"keys": ["not-offered", "alpha:one"]}', allowed=["alpha:one"]) == (
        "alpha:one",
    )
