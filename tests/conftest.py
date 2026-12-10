"""Shared test setup.

The sweep now classifies unknown documents, so an unstubbed test would reach the
Anthropic API and spend real tokens. Every test starts with that door shut.
"""

from __future__ import annotations

import pytest

from spine.classify.client import ModelUnavailableError

OFFLINE_CLASSIFIER_MESSAGE = "the classifier is offline in tests"


@pytest.fixture(autouse=True)
def offline_classifier(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make an unstubbed classifier construction fail rather than call the API."""

    def refuse_to_reach_the_api(*args: object, **keywords: object) -> None:
        raise ModelUnavailableError(OFFLINE_CLASSIFIER_MESSAGE)

    monkeypatch.setattr("spine.classify.AnthropicClassifier", refuse_to_reach_the_api)
    # No test may start a real `claude` process either.
    monkeypatch.setenv("SPINE_MODEL_CLI", "off")
    # Nor may a board or CLI write start the background runner.
    monkeypatch.setenv("SPINE_TASKRUN_KICK", "off")


@pytest.fixture(autouse=True)
def own_folders(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep every test out of this machine's real state and settings folders, so the suite
    gives the same answer in a shell that may not read or write them."""
    root = tmp_path_factory.mktemp("machine")
    monkeypatch.setenv("SPINE_HOME", str(root / "spine-home"))
    monkeypatch.setenv("SPINE_CLAUDE_CONFIG_DIR", str(root / "claude-config"))
