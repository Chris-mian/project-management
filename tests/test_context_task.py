"""Context follows the session's task: goal project, re-pick per task, must-read files."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest

import spine.context as context_module
import spine.relevance as relevance_module
import spine.session.checkout as checkout_module
import spine.task as task_module
from spine.classify.client import ModelUnavailableError
from spine.cli import EXIT_ERROR, EXIT_OK, main
from spine.constants import (
    PICK_REASON_MODEL_NONE,
    PICK_REASON_MODEL_PICK,
    PICK_REASON_MODEL_UNAVAILABLE,
)
from spine.context import task_context_for
from spine.context.attach import (
    CHECKOUT_SOURCE,
    INFERRED_SOURCE,
    STAMP_SOURCE,
    TASK_SOURCE,
    attach,
)
from spine.context.render import (
    OVERFLOW_HEADER,
    UNAVAILABLE_INDEX_HEADER,
    must_read_paths,
)
from spine.guard.card import must_read_paths as gate_must_read_paths
from spine.model import Project
from spine.paths import registry_path
from spine.picker.record import SqlitePickRecorder
from spine.registry import RegistryError, TomlProjectRegistry
from spine.relevance import CatalogEntry
from spine.task.store import SessionTasks, TaskStore

REPO_ROOT = Path(__file__).resolve().parents[1]
INTENT_HOOK = REPO_ROOT / "hooks" / "spine-intent.sh"
SESSION_ID_HELPER = REPO_ROOT / "hooks" / "spine-session-id.sh"
GOAL_SLUG = "alpha"
OTHER_SLUG = "beta"
SESSION = "sess-1"
MUST_READ_HEADER = "## Must read for"
PICKED_PREFIX = "picked:"


@pytest.fixture(autouse=True)
def isolated_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SPINE_HOME", str(tmp_path / "spine-home"))
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tmp_path / "tasks"))
    monkeypatch.setenv("SPINE_CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    for name in ("SPINE_SESSION_ID", "SPINE_PROJECT", "SPINE_TASK_PREFIX", "SPINE_DISABLED"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def _register(
    *,
    root: Path,
    slug: str,
    must_read: tuple[str, ...] = (),
    docs: dict[str, str] | None = None,
) -> Project:
    """Register a project; by default its folder holds one note whose body names the slug."""
    docs_dir = root / f"{slug}-docs"
    docs_dir.mkdir(parents=True, exist_ok=True)
    written = (
        docs if docs is not None else {"notes": f"# {slug} notes\n\n{PICKED_PREFIX} {slug}\n"}
    )
    for stem, text in written.items():
        (docs_dir / f"{stem}.md").write_text(text, encoding="utf-8")
    project = Project(
        slug=slug,
        name=slug.title(),
        docs_dir=docs_dir,
        path_globs=(f"{root}/{slug}-checkout*",),
        must_read=must_read,
    )
    TomlProjectRegistry().add_project(project=project)
    return project


def _registered(*, slug: str) -> Project:
    project = TomlProjectRegistry().get(slug)
    assert project is not None
    return project


def _bind_new_task(*, title: str, goal: str | None) -> str:
    task = TaskStore().add(title=title, request=title, source="t", goal=goal)
    SessionTasks().bind(session_id=SESSION, task_id=task.task_id)
    return task.task_id


@dataclass
class FakeJudge:
    """Stands in for the relevance model: records what it was asked and answers as told.

    With no answer set it chooses every document; `unavailable` makes it fail as a model would.
    """

    topics: list[str] = field(default_factory=list)
    catalogs: list[tuple[CatalogEntry, ...]] = field(default_factory=list)
    answer: Callable[[Sequence[CatalogEntry]], tuple[str, ...]] | None = None
    unavailable: bool = False

    def relevant_docs(self, *, task: str, catalog: Sequence[CatalogEntry]) -> tuple[str, ...]:
        self.topics.append(task)
        self.catalogs.append(tuple(catalog))
        if self.unavailable:
            raise ModelUnavailableError("no model")
        if self.answer is not None:
            return self.answer(catalog)
        return tuple(entry.key for entry in catalog)

    def projects_for_change(
        self, *, title: str, body: str, paths: Sequence[str], projects: Sequence[CatalogEntry]
    ) -> tuple[str, ...]:
        return ()


@pytest.fixture
def fake_judge(monkeypatch: pytest.MonkeyPatch) -> FakeJudge:
    judge = FakeJudge()
    monkeypatch.setattr(relevance_module, "default_judge", lambda: judge)
    return judge


def _pick_rows(*, session_id: str = SESSION) -> list[tuple[str, float, str]]:
    return (
        sqlite3.connect(SqlitePickRecorder().db_path)
        .execute(
            "SELECT project_slug, confidence, reason FROM picks WHERE session_id = ? ORDER BY id",
            (session_id,),
        )
        .fetchall()
    )


# ---- registry ------------------------------------------------------------------------------


def test_a_registry_without_must_read_loads_unchanged(isolated_state: Path) -> None:
    path = registry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f'[projects.{GOAL_SLUG}]\nname = "Alpha"\ndocs_dir = "{isolated_state}"\n',
        encoding="utf-8",
    )
    loaded = _registered(slug=GOAL_SLUG)
    assert loaded == Project(slug=GOAL_SLUG, name="Alpha", docs_dir=isolated_state)
    assert loaded.must_read == ()


def test_must_read_survives_a_rewrite_of_the_registry(isolated_state: Path) -> None:
    _register(root=isolated_state, slug=GOAL_SLUG, must_read=("~/a.md", "/abs/b.md"))
    _register(root=isolated_state, slug=OTHER_SLUG)
    assert _registered(slug=GOAL_SLUG).must_read == ("~/a.md", "/abs/b.md")
    assert _registered(slug=OTHER_SLUG).must_read == ()
    other_table = registry_path().read_text().split(f"[projects.{OTHER_SLUG}]")[1]
    assert "\nmust_read =" not in other_table


@pytest.mark.parametrize("value", ['"one.md"', '["a.md", 3]', "7"])
def test_must_read_that_is_not_a_list_of_strings_counts_as_none(
    value: str, capsys: pytest.CaptureFixture[str]
) -> None:
    path = registry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f'[projects.{GOAL_SLUG}]\nname = "A"\ndocs_dir = "/x"\nmust_read = {value}\n',
        encoding="utf-8",
    )
    assert _registered(slug=GOAL_SLUG).must_read == ()
    stderr_lines = capsys.readouterr().err.splitlines()
    assert len(stderr_lines) == 1
    assert "must_read" in stderr_lines[0]
    assert main(["context", "mustread", "--project", GOAL_SLUG]) == EXIT_OK
    assert capsys.readouterr().out == ""


def test_other_malformed_keys_are_still_an_error() -> None:
    path = registry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f'[projects.{GOAL_SLUG}]\nname = "A"\ndocs_dir = "/x"\nrepos = "one"\n',
        encoding="utf-8",
    )
    with pytest.raises(RegistryError):
        TomlProjectRegistry().all_projects()


def test_registry_add_takes_must_read(isolated_state: Path) -> None:
    code = main(
        ["registry", "add", GOAL_SLUG, "--docs-dir", str(isolated_state), "--must-read", "/a.md"]
    )
    assert code == EXIT_OK
    assert _registered(slug=GOAL_SLUG).must_read == ("/a.md",)


def test_mustread_verb_prints_one_expanded_path_per_line(
    isolated_state: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _register(root=isolated_state, slug=GOAL_SLUG, must_read=("~/notes/a.md", "/abs/b.md"))
    capsys.readouterr()
    assert main(["context", "mustread", "--project", GOAL_SLUG]) == EXIT_OK
    lines = capsys.readouterr().out.splitlines()
    assert lines == [str(Path("~/notes/a.md").expanduser()), "/abs/b.md"]


def test_must_read_paths_resolve_as_the_gate_checks_them(isolated_state: Path) -> None:
    project = _register(
        root=isolated_state,
        slug=GOAL_SLUG,
        must_read=("tracker.md", "  /abs/b.md  ", "   ", " notes/c.md", "~/d.md"),
    )
    resolved = must_read_paths(project=_registered(slug=GOAL_SLUG))
    assert resolved == (
        project.docs_dir / "tracker.md",
        Path("/abs/b.md"),
        project.docs_dir / "notes" / "c.md",
        Path("~/d.md").expanduser(),
    )
    gate_paths = gate_must_read_paths(goal=GOAL_SLUG)
    assert [str(path) for path in resolved] == [str(path) for path in gate_paths]


def test_the_task_block_names_a_relative_must_read_under_the_docs_dir(
    isolated_state: Path, fake_judge: FakeJudge
) -> None:
    project = _register(root=isolated_state, slug=GOAL_SLUG, must_read=(" tracker.md ",))
    _bind_new_task(title="Writer stalls", goal=GOAL_SLUG)
    payload = task_context_for(cwd=isolated_state, session_id=SESSION, task="go", budget=100)
    assert f"`{project.docs_dir / 'tracker.md'}`" in payload


def test_mustread_verb_on_an_unknown_project_fails_quietly(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["context", "mustread", "--project", "nope"]) == EXIT_ERROR
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "nope" in captured.err


# ---- project from the task's goal ----------------------------------------------------------


def test_a_task_goal_attaches_from_an_unregistered_folder(isolated_state: Path) -> None:
    _register(root=isolated_state, slug=GOAL_SLUG)
    _bind_new_task(title="Fix the writer", goal=GOAL_SLUG)
    elsewhere = isolated_state / "home-folder"
    elsewhere.mkdir()
    attachment = attach(cwd=elsewhere, session_id=SESSION)
    assert [project.slug for project in attachment.projects] == [GOAL_SLUG]
    assert attachment.source == TASK_SOURCE


def test_the_task_goal_beats_the_folder(isolated_state: Path) -> None:
    _register(root=isolated_state, slug=GOAL_SLUG)
    _register(root=isolated_state, slug=OTHER_SLUG)
    _bind_new_task(title="Fix the writer", goal=GOAL_SLUG)
    beta_checkout = isolated_state / f"{OTHER_SLUG}-checkout"
    beta_checkout.mkdir()
    assert [p.slug for p in attach(cwd=beta_checkout, session_id=SESSION).projects] == [GOAL_SLUG]


def test_the_task_goal_beats_a_project_set_for_the_session(isolated_state: Path) -> None:
    _register(root=isolated_state, slug=GOAL_SLUG)
    _register(root=isolated_state, slug=OTHER_SLUG)
    elsewhere = isolated_state / "home-folder"
    elsewhere.mkdir()
    code = main(
        ["session", "set", "--project", OTHER_SLUG, "--session", SESSION, "--session-only"]
    )
    assert code == EXIT_OK
    stamped = attach(cwd=elsewhere, session_id=SESSION)
    assert [project.slug for project in stamped.projects] == [OTHER_SLUG]
    assert stamped.source == STAMP_SOURCE

    _bind_new_task(title="Fix the writer", goal=GOAL_SLUG)
    attachment = attach(cwd=elsewhere, session_id=SESSION)
    assert attachment.projects == (_registered(slug=GOAL_SLUG),)
    assert attachment.source == TASK_SOURCE


def test_the_task_goal_beats_the_folder_remembered_choice(
    isolated_state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _register(root=isolated_state, slug=GOAL_SLUG)
    _register(root=isolated_state, slug=OTHER_SLUG)
    worktree = isolated_state / "some-worktree"
    worktree.mkdir()
    monkeypatch.setattr(checkout_module, "linked_worktree_root", lambda *, cwd: worktree)
    assert checkout_module.remember_choice(cwd=worktree, project_slugs=(OTHER_SLUG,)) == worktree
    remembered = attach(cwd=worktree, session_id=SESSION)
    assert [project.slug for project in remembered.projects] == [OTHER_SLUG]
    assert remembered.source == CHECKOUT_SOURCE

    _bind_new_task(title="Fix the writer", goal=GOAL_SLUG)
    attachment = attach(cwd=worktree, session_id=SESSION)
    assert attachment.projects == (_registered(slug=GOAL_SLUG),)
    assert attachment.source == TASK_SOURCE


def test_which_survives_a_broken_task_store(
    isolated_state: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _register(root=isolated_state, slug=GOAL_SLUG)
    checkout = isolated_state / f"{GOAL_SLUG}-checkout"
    checkout.mkdir()

    def broken(*, session_id: str) -> None:
        raise OSError("task store unreadable")

    monkeypatch.setattr(task_module, "current_task_view", broken)
    capsys.readouterr()
    code = main(["context", "which", "--cwd", str(checkout), "--session", SESSION])
    captured = capsys.readouterr()
    assert code == EXIT_OK
    assert captured.out.splitlines() == [f"{GOAL_SLUG}\t{INFERRED_SOURCE}"]
    warnings = [
        line
        for line in captured.err.splitlines()
        if line.startswith("spine: could not read the session's task")
    ]
    assert len(warnings) == 1


def test_a_session_without_a_task_attaches_by_folder_as_before(isolated_state: Path) -> None:
    _register(root=isolated_state, slug=GOAL_SLUG)
    elsewhere = isolated_state / "home-folder"
    elsewhere.mkdir()
    assert attach(cwd=elsewhere, session_id=SESSION).projects == ()


def test_a_goal_that_is_not_registered_falls_back_to_the_folder(isolated_state: Path) -> None:
    _register(root=isolated_state, slug=GOAL_SLUG)
    _bind_new_task(title="Unregistered goal", goal="ghost")
    checkout = isolated_state / f"{GOAL_SLUG}-checkout"
    checkout.mkdir()
    attachment = attach(cwd=checkout, session_id=SESSION)
    assert [project.slug for project in attachment.projects] == [GOAL_SLUG]
    assert attachment.source != TASK_SOURCE


def test_which_names_the_goal_project(
    isolated_state: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _register(root=isolated_state, slug=GOAL_SLUG)
    _bind_new_task(title="Fix the writer", goal=GOAL_SLUG)
    capsys.readouterr()
    main(["context", "which", "--cwd", str(isolated_state), "--session", SESSION])
    assert capsys.readouterr().out.splitlines() == [f"{GOAL_SLUG}\t{TASK_SOURCE}"]


# ---- documents picked again per task -------------------------------------------------------


def test_a_session_without_a_task_still_picks_once(
    isolated_state: Path, fake_judge: FakeJudge
) -> None:
    _register(root=isolated_state, slug=GOAL_SLUG)
    cwd = isolated_state / f"{GOAL_SLUG}-checkout"
    cwd.mkdir()
    first = task_context_for(cwd=cwd, session_id=SESSION, task="first prompt", budget=100)
    second = task_context_for(cwd=cwd, session_id=SESSION, task="second prompt", budget=100)
    assert PICKED_PREFIX in first
    assert second == ""
    assert fake_judge.topics == ["first prompt"]


def test_documents_are_picked_again_when_the_task_changes(
    isolated_state: Path, fake_judge: FakeJudge
) -> None:
    _register(root=isolated_state, slug=GOAL_SLUG)
    _register(root=isolated_state, slug=OTHER_SLUG)
    elsewhere = isolated_state / "home-folder"
    elsewhere.mkdir()
    before_task = task_context_for(cwd=elsewhere, session_id=SESSION, task="hello", budget=100)
    assert f"{PICKED_PREFIX} {GOAL_SLUG}" in before_task

    _bind_new_task(title="Writer stalls", goal=GOAL_SLUG)
    first = task_context_for(cwd=elsewhere, session_id=SESSION, task="look at it", budget=100)
    again = task_context_for(cwd=elsewhere, session_id=SESSION, task="and now?", budget=100)
    _bind_new_task(title="Ledger totals", goal=OTHER_SLUG)
    switched = task_context_for(cwd=elsewhere, session_id=SESSION, task="next", budget=100)

    assert f"{PICKED_PREFIX} {GOAL_SLUG}" in first
    assert again == ""
    assert f"{PICKED_PREFIX} {OTHER_SLUG}" in switched
    assert fake_judge.topics == ["hello", "Writer stalls\nlook at it", "Ledger totals\nnext"]


def test_setting_the_goal_later_names_its_must_read_files(
    isolated_state: Path, fake_judge: FakeJudge
) -> None:
    _register(root=isolated_state, slug=GOAL_SLUG, must_read=("/docs/tracker.md",))
    task_id = _bind_new_task(title="No goal yet", goal=None)
    cwd = isolated_state / f"{GOAL_SLUG}-checkout"
    cwd.mkdir()
    first = task_context_for(cwd=cwd, session_id=SESSION, task="go", budget=100)
    assert MUST_READ_HEADER not in first

    TaskStore().update(task_id=task_id, goal=GOAL_SLUG)
    after_goal = task_context_for(cwd=cwd, session_id=SESSION, task="go on", budget=100)
    again = task_context_for(cwd=cwd, session_id=SESSION, task="and on", budget=100)
    assert MUST_READ_HEADER in after_goal
    assert again == ""


def test_nothing_attached_leaves_no_marker_so_a_later_registration_picks(
    isolated_state: Path, fake_judge: FakeJudge
) -> None:
    _bind_new_task(title="Ghost work", goal="ghost")
    elsewhere = isolated_state / "home-folder"
    elsewhere.mkdir()
    assert task_context_for(cwd=elsewhere, session_id=SESSION, task="go", budget=100) == ""

    _register(root=isolated_state, slug="ghost")
    payload = task_context_for(cwd=elsewhere, session_id=SESSION, task="go", budget=100)
    assert f"{PICKED_PREFIX} ghost" in payload
    assert len(fake_judge.topics) == 1


def test_a_task_goal_names_its_must_read_files_first(
    isolated_state: Path, fake_judge: FakeJudge
) -> None:
    _register(root=isolated_state, slug=GOAL_SLUG, must_read=("/docs/tracker.md",))
    _bind_new_task(title="Writer stalls", goal=GOAL_SLUG)
    payload = task_context_for(cwd=isolated_state, session_id=SESSION, task="go", budget=100)
    must_read_at = payload.index(MUST_READ_HEADER)
    assert payload.index("`/docs/tracker.md`") > must_read_at
    assert payload.index(PICKED_PREFIX) > must_read_at
    assert payload.startswith(context_module.TASK_CONTEXT_HEADER)


def test_must_read_is_named_even_when_the_goal_has_no_docs_folder(
    isolated_state: Path, fake_judge: FakeJudge
) -> None:
    project = _register(
        root=isolated_state, slug=GOAL_SLUG, must_read=("/docs/tracker.md",), docs={}
    )
    project.docs_dir.rmdir()
    _bind_new_task(title="Writer stalls", goal=GOAL_SLUG)
    payload = task_context_for(cwd=isolated_state, session_id=SESSION, task="go", budget=100)
    assert MUST_READ_HEADER in payload
    assert fake_judge.topics == []


def test_a_task_without_a_goal_names_no_must_read(
    isolated_state: Path, fake_judge: FakeJudge
) -> None:
    _register(root=isolated_state, slug=GOAL_SLUG, must_read=("/docs/tracker.md",))
    _bind_new_task(title="No goal yet", goal=None)
    cwd = isolated_state / f"{GOAL_SLUG}-checkout"
    cwd.mkdir()
    payload = task_context_for(cwd=cwd, session_id=SESSION, task="go", budget=100)
    assert PICKED_PREFIX in payload
    assert MUST_READ_HEADER not in payload


# ---- the UserPromptSubmit hook -------------------------------------------------------------


def _run_intent_hook(
    *, tmp_path: Path, prompt: str, which_output: str = "alpha\\ttask\\n"
) -> list[str]:
    """Run hooks/spine-intent.sh against a fake `spine`; return the spine calls it made."""
    home = tmp_path / "hook-home"
    (home / ".claude" / "hooks").mkdir(parents=True, exist_ok=True)
    shutil.copy(SESSION_ID_HELPER, home / ".claude" / "hooks" / "spine-session-id.sh")
    bin_dir = tmp_path / "hook-bin"
    bin_dir.mkdir(exist_ok=True)
    calls_log = tmp_path / "spine-calls.log"
    fake_spine = bin_dir / "spine"
    fake_spine.write_text(
        "#!/usr/bin/env bash\n"
        + f'printf "%s\\n" "$*" >> "{calls_log}"\n'
        + f'if [[ "$1 $2" == "context which" ]]; then printf "{which_output}"; fi\n',
        encoding="utf-8",
    )
    fake_spine.chmod(0o755)
    environment = {
        "HOME": str(home),
        "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
    }
    subprocess.run(
        ["bash", str(INTENT_HOOK)],
        input=json.dumps({"session_id": SESSION, "prompt": prompt}),
        text=True,
        env=environment,
        cwd=tmp_path,
        check=True,
        timeout=30,
    )
    if not calls_log.exists():
        return []
    return calls_log.read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize(
    "prompt",
    ["later: look at the writer", "track: ledger totals", "missed: the tracker", "Card: wrong"],
)
def test_task_ledger_prefixes_are_not_declared_as_intent(tmp_path: Path, prompt: str) -> None:
    assert _run_intent_hook(tmp_path=tmp_path, prompt=prompt) == []


def test_the_hook_resolves_the_project_with_the_session_id(tmp_path: Path) -> None:
    calls = _run_intent_hook(tmp_path=tmp_path, prompt="why does the writer stall")
    assert calls[0].startswith("context which")
    assert f"--session {SESSION}" in calls[0]
    assert any(call.startswith("live declare") for call in calls)
    assert any(call.startswith("context task") for call in calls)


def _task_argument(*, call: str) -> str:
    return call.split("--task ", 1)[1].split(" --cwd ", 1)[0]


def test_the_hook_picks_documents_when_the_folder_attaches_to_no_project(tmp_path: Path) -> None:
    calls = _run_intent_hook(tmp_path=tmp_path, prompt="why does the writer stall", which_output="")
    assert not any(call.startswith("live declare") for call in calls)
    assert any(call.startswith("context task") for call in calls)


def test_the_hook_gives_the_picker_a_longer_flattened_prompt_than_the_intent(
    tmp_path: Path,
) -> None:
    prompt = "first line\nsecond line " + "word " * 600
    calls = _run_intent_hook(tmp_path=tmp_path, prompt=prompt)
    declare = next(call for call in calls if call.startswith("live declare"))
    task_call = next(call for call in calls if call.startswith("context task"))
    task_argument = _task_argument(call=task_call)
    assert task_argument.startswith("first line second line word")
    assert len(task_argument) == 1500
    intent = declare.split("--intent ", 1)[1]
    assert len(intent) == 161
    assert intent.endswith("…")


# ---- documents chosen by the relevance model -----------------------------------------------


def test_documents_from_two_projects_are_both_given_whatever_the_folder(
    isolated_state: Path, fake_judge: FakeJudge
) -> None:
    _register(root=isolated_state, slug=GOAL_SLUG)
    _register(root=isolated_state, slug=OTHER_SLUG)
    checkout = isolated_state / f"{GOAL_SLUG}-checkout"
    checkout.mkdir()
    in_alpha = task_context_for(cwd=checkout, session_id=SESSION, task="go", budget=100)
    elsewhere = isolated_state / "home-folder"
    elsewhere.mkdir()
    in_home = task_context_for(cwd=elsewhere, session_id="sess-2", task="go", budget=100)
    for payload in (in_alpha, in_home):
        assert f"{PICKED_PREFIX} {GOAL_SLUG}" in payload
        assert f"{PICKED_PREFIX} {OTHER_SLUG}" in payload
    assert sorted(row[0] for row in _pick_rows()) == [GOAL_SLUG, OTHER_SLUG]
    assert {row[1:] for row in _pick_rows()} == {(1.0, PICK_REASON_MODEL_PICK)}


def test_documents_follow_the_model_order(isolated_state: Path, fake_judge: FakeJudge) -> None:
    _register(root=isolated_state, slug=GOAL_SLUG)
    _register(root=isolated_state, slug=OTHER_SLUG)
    fake_judge.answer = lambda catalog: tuple(sorted((entry.key for entry in catalog), reverse=True))
    payload = task_context_for(cwd=isolated_state, session_id=SESSION, task="go", budget=100)
    assert payload.index(f"{PICKED_PREFIX} {OTHER_SLUG}") < payload.index(
        f"{PICKED_PREFIX} {GOAL_SLUG}"
    )


def test_a_model_that_chooses_none_gives_no_documents_and_is_not_asked_again(
    isolated_state: Path, fake_judge: FakeJudge
) -> None:
    _register(root=isolated_state, slug=GOAL_SLUG)
    fake_judge.answer = lambda catalog: ()
    first = task_context_for(cwd=isolated_state, session_id=SESSION, task="go", budget=100)
    second = task_context_for(cwd=isolated_state, session_id=SESSION, task="more", budget=100)
    assert first == ""
    assert second == ""
    assert fake_judge.topics == ["go"]
    assert [row[2] for row in _pick_rows()] == [PICK_REASON_MODEL_NONE]


def test_keys_the_catalog_never_held_are_ignored(
    isolated_state: Path, fake_judge: FakeJudge
) -> None:
    _register(root=isolated_state, slug=GOAL_SLUG)
    fake_judge.answer = lambda catalog: ("nowhere:ghost",)
    assert task_context_for(cwd=isolated_state, session_id=SESSION, task="go", budget=100) == ""
    assert [row[2] for row in _pick_rows()] == [PICK_REASON_MODEL_NONE]


def test_a_chosen_document_too_long_for_the_budget_is_listed_not_dropped(
    isolated_state: Path, fake_judge: FakeJudge
) -> None:
    project = _register(
        root=isolated_state,
        slug=GOAL_SLUG,
        docs={
            "huge": "# Huge\n\n" + "filler line\n" * 200,
            "small": f"# Small\n\n{PICKED_PREFIX} small\n",
        },
    )
    fake_judge.answer = lambda catalog: (f"{GOAL_SLUG}:huge", f"{GOAL_SLUG}:small")
    payload = task_context_for(cwd=isolated_state, session_id=SESSION, task="go", budget=50)
    assert f"{PICKED_PREFIX} small" in payload
    assert "filler line\nfiller line" not in payload
    assert payload.index(OVERFLOW_HEADER) < payload.index(f"`{project.docs_dir / 'huge.md'}`")
    assert _pick_rows() == [(GOAL_SLUG, 1.0, PICK_REASON_MODEL_PICK)]


def test_an_unavailable_model_shows_the_index_once_and_the_next_prompt_asks_again(
    isolated_state: Path, fake_judge: FakeJudge
) -> None:
    project = _register(root=isolated_state, slug=GOAL_SLUG)
    fake_judge.unavailable = True
    first = task_context_for(cwd=isolated_state, session_id=SESSION, task="go", budget=100)
    second = task_context_for(cwd=isolated_state, session_id=SESSION, task="more", budget=100)
    fake_judge.unavailable = False
    third = task_context_for(cwd=isolated_state, session_id=SESSION, task="again", budget=100)

    assert UNAVAILABLE_INDEX_HEADER in first
    assert f"`{project.docs_dir / 'notes.md'}`" in first
    assert PICKED_PREFIX not in first
    assert second == ""
    assert f"{PICKED_PREFIX} {GOAL_SLUG}" in third
    assert fake_judge.topics == ["go", "more", "again"]
    assert [row[2] for row in _pick_rows()] == [
        PICK_REASON_MODEL_UNAVAILABLE,
        PICK_REASON_MODEL_UNAVAILABLE,
        PICK_REASON_MODEL_PICK,
    ]


def test_an_unavailable_model_does_not_settle_a_bound_task(
    isolated_state: Path, fake_judge: FakeJudge
) -> None:
    _register(root=isolated_state, slug=GOAL_SLUG)
    _bind_new_task(title="Writer stalls", goal=GOAL_SLUG)
    fake_judge.unavailable = True
    task_context_for(cwd=isolated_state, session_id=SESSION, task="go", budget=100)
    fake_judge.unavailable = False
    retried = task_context_for(cwd=isolated_state, session_id=SESSION, task="go on", budget=100)
    assert f"{PICKED_PREFIX} {GOAL_SLUG}" in retried
    assert len(fake_judge.topics) == 2


def test_an_unrelated_project_never_reaches_the_task_when_the_model_excludes_it(
    isolated_state: Path, fake_judge: FakeJudge
) -> None:
    """A shared word such as "requests" or "access" must not pull in another project's documents."""
    access = "access-rules"
    deletion = "data-deletion"
    _register(
        root=isolated_state,
        slug=access,
        docs={
            "remix": "# Remix permission\n\nWho may remix a shared song.\n",
            "download": "# Download permission\n\nWho may download a shared song.\n",
        },
    )
    _register(
        root=isolated_state,
        slug=deletion,
        docs={
            "requests": "# Deletion requests\n\nHow account data deletion requests are handled.\n",
            "access-export": "# Access export\n\nExporting a person's data on request.\n",
        },
    )

    def access_only(catalog: Sequence[CatalogEntry]) -> tuple[str, ...]:
        projects = {entry.key.split(":", 1)[0] for entry in catalog}
        assert projects == {access, deletion}
        return tuple(entry.key for entry in catalog if entry.key.startswith(f"{access}:"))

    fake_judge.answer = access_only
    checkout = isolated_state / f"{deletion}-checkout"
    checkout.mkdir()
    payload = task_context_for(
        cwd=checkout,
        session_id=SESSION,
        task="Check remix rights and download permission requests for shared songs",
        budget=100,
    )
    assert "Who may remix a shared song." in payload
    assert "Who may download a shared song." in payload
    for absent in ("Deletion requests", "Access export", "data deletion", f"{deletion}-docs"):
        assert absent not in payload
    assert [row[0] for row in _pick_rows()] == [access]


def test_a_bound_task_shows_its_must_read_once_while_the_model_is_down(
    isolated_state: Path, fake_judge: FakeJudge
) -> None:
    _register(root=isolated_state, slug=GOAL_SLUG, must_read=("/docs/tracker.md",))
    _register(root=isolated_state, slug=OTHER_SLUG)
    _bind_new_task(title="Writer stalls", goal=GOAL_SLUG)
    fake_judge.unavailable = True
    first, second, third = (
        task_context_for(cwd=isolated_state, session_id=SESSION, task=text, budget=100)
        for text in ("one", "two", "three")
    )
    assert MUST_READ_HEADER in first
    assert UNAVAILABLE_INDEX_HEADER in first
    assert second == ""
    assert third == ""
    assert len(fake_judge.topics) == 3

    _bind_new_task(title="Ledger totals", goal=OTHER_SLUG)
    next_task = task_context_for(cwd=isolated_state, session_id=SESSION, task="go", budget=100)
    assert UNAVAILABLE_INDEX_HEADER in next_task
    assert len(fake_judge.topics) == 4


def test_a_bound_task_stops_asking_a_model_that_keeps_failing(
    isolated_state: Path, fake_judge: FakeJudge
) -> None:
    _register(root=isolated_state, slug=GOAL_SLUG)
    _bind_new_task(title="Writer stalls", goal=GOAL_SLUG)
    fake_judge.unavailable = True
    for text in ("one", "two", "three", "four"):
        task_context_for(cwd=isolated_state, session_id=SESSION, task=text, budget=100)
    assert len(fake_judge.topics) == 3
    fake_judge.unavailable = False
    after = task_context_for(cwd=isolated_state, session_id=SESSION, task="five", budget=100)
    assert after == ""
    assert len(fake_judge.topics) == 3


def test_a_session_without_a_task_stops_asking_a_model_that_keeps_failing(
    isolated_state: Path, fake_judge: FakeJudge
) -> None:
    _register(root=isolated_state, slug=GOAL_SLUG)
    fake_judge.unavailable = True
    outputs = [
        task_context_for(cwd=isolated_state, session_id=SESSION, task=text, budget=100)
        for text in ("one", "two", "three", "four")
    ]
    assert UNAVAILABLE_INDEX_HEADER in outputs[0]
    assert outputs[1:] == ["", "", ""]
    assert fake_judge.topics == ["one", "two", "three"]
    assert [row[2] for row in _pick_rows()] == [PICK_REASON_MODEL_UNAVAILABLE] * 3
