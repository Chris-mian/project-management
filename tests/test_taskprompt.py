"""The prompt hook helper (`spine taskprompt`) and `hooks/spine-task-prompt.sh`, on temp dirs."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from spine.cli import main
from spine.task.model import Task, TaskParseError
from spine.task.store import SessionTasks, TaskStore
from spine.taskprompt import read_prompt
from spine.taskprompt import respond as respond_module
from spine.taskprompt.respond import handle, resolve_session_id
from spine.taskprompt.transcript import last_assistant_reply

REPO_ROOT = Path(__file__).resolve().parent.parent
HOOK_PATH = REPO_ROOT / "hooks" / "spine-task-prompt.sh"
REAL_CARDS_DIR = Path("~/dev/docs/claude-config/cards").expanduser()
SESSION = "sess-1"
NO_PREFIX_BUDGET_SECONDS = 0.3
HOOK_SUBPROCESS_TIMEOUT_SECONDS = 20
RULE_TEXT = (
    "Task card (applies to this turn).\n"
    + 'Record it: `spine task start --session {session} "<title>"`.\n'
)
LAYOUTS_TEXT = "Reply layouts. Use the one that fits."
CODE_TEMPLATE_TEXT = "# Card template: code change"
ATTENDED_ENV = {"CLAUDE_CODE_ENTRYPOINT": "cli", "CLAUDE_CODE_SESSION_ATTENDED": "1"}
HEADLESS_ENV = {"CLAUDE_CODE_ENTRYPOINT": "sdk-cli", "CLAUDE_CODE_SESSION_ATTENDED": "0"}
HEADLESS_CAPTURE_PROMPT = "Track: every open PR and report its review state"
STUB_SPINE_MARKER = "printed by the stub spine"
DASH_SESSION = "-abc"
GIT_CONFIG_TEXT = (
    "[user]\n\tname = Spine Test\n\temail = spine@example.invalid\n"
    + "[init]\n\tdefaultBranch = main\n[commit]\n\tgpgsign = false\n"
)


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Temp spine home, tasks dir and claude-config with small card files."""
    config_dir = tmp_path / "claude-config"
    cards = config_dir / "cards"
    cards.mkdir(parents=True)
    (cards / "_rule.md").write_text(RULE_TEXT)
    (cards / "_layouts.md").write_text(LAYOUTS_TEXT + "\n")
    (cards / "code.md").write_text(CODE_TEMPLATE_TEXT + "\n")
    monkeypatch.setenv("SPINE_HOME", str(tmp_path / "spine-home"))
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tmp_path / "tasks"))
    monkeypatch.setenv("SPINE_CLAUDE_CONFIG_DIR", str(config_dir))
    for name in (
        "SPINE_TASK_PREFIX",
        "SPINE_SESSION_ID",
        "CLAUDE_CODE_SESSION_ID",
        "CLAUDE_SESSION_ID",
        "SPINE_DISABLED",
        "SPINE_TASK_GATE",
        "CLAUDE_CODE_ENTRYPOINT",
        "CLAUDE_CODE_SESSION_ATTENDED",
    ):
        monkeypatch.delenv(name, raising=False)
    return config_dir


@pytest.fixture
def attended(monkeypatch: pytest.MonkeyPatch) -> None:
    """An attended terminal session: the only kind where a capture prefix saves a task."""
    for name, value in ATTENDED_ENV.items():
        monkeypatch.setenv(name, value)


@pytest.fixture
def headless(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unattended SDK session, as a scheduled job runs."""
    for name, value in HEADLESS_ENV.items():
        monkeypatch.setenv(name, value)


def stored(task_id: str) -> Task:
    found = TaskStore().get(task_id=task_id)
    assert found is not None
    return found


def git(*arguments: str, cwd: Path) -> None:
    subprocess.run(["git", *arguments], cwd=cwd, check=True, capture_output=True)


def payload(prompt: str, **extra: str) -> dict[str, object]:
    return {"session_id": SESSION, "prompt": prompt, "hook_event_name": "UserPromptSubmit", **extra}


def write_transcript(path: Path, *, reply: str) -> Path:
    """A transcript ending in: user prompt, tool call, tool result, thinking, reply text."""
    entries = [
        {"type": "user", "message": {"role": "user", "content": "do the thing"}},
        {
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "Looking."}]},
        },
        {
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "tool_use", "name": "Read"}]},
        },
        {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result"}]}},
        {"type": "attachment"},
        {
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "thinking", "thinking": "hm"}]},
        },
        {
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": reply}]},
        },
        {"type": "system"},
    ]
    path.write_text("\n".join(json.dumps(entry) for entry in entries) + "\n")
    return path


def big_card_ready_task(*, kind: str = "code") -> str:
    """A big task bound to SESSION with its card on file, so its step is card_ready."""
    task = TaskStore().add(title="Big change", request="Big change", source="t")
    assert main(["task", "start", "--session", SESSION, "--id", task.task_id, "--size", "big"]) == 0
    card = Path(os.environ["SPINE_TASKS_DIR"]).parent / "card.md"
    card.write_text("Understood: x\n")
    assert main(["task", "card", "--id", task.task_id, "--file", str(card), "--kind", kind]) == 0
    assert stored(task.task_id).step == "card_ready"
    return task.task_id


# ---- reading the prompt --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("prompt", "source", "text"),
    [
        ("later: check the writer", "later", "check the writer"),
        ("  TRACK:  stalls on the main database ", "later", "stalls on the main database"),
        ("missed: the cron alert", "missed", "the cron alert"),
    ],
)
def test_capture_prefixes(prompt: str, source: str, text: str) -> None:
    reading = read_prompt(prompt=prompt)
    assert (reading.capture_source, reading.capture_text) == (source, text)


@pytest.mark.parametrize(
    ("prompt", "is_go"),
    [
        ("go", True),
        ("Go ahead", True),
        ("yes go, and keep it small", True),
        ("approved.", True),
        ("going home", False),
        ("goal is unclear", False),
        ("let's go", False),
    ],
)
def test_go_phrases(prompt: str, is_go: bool) -> None:
    assert read_prompt(prompt=prompt).is_go is is_go


PEER_MESSAGE = (
    '<cross-session-message from="bridge:abc" from-name="worker">\n'
    + "  The board is up to date. Two tasks have no card yet. Approved by review.\n"
    + "</cross-session-message>"
)
NESTED_PEER_GO = (
    '<cross-session-message from="a">forwarding:'
    + '<cross-session-message from="b">done</cross-session-message>\n'
    + "go ahead\n</cross-session-message>"
)
QUOTED_CLOSER_PEER = (
    '<cross-session-message from="a">it ends with </cross-session-message>\n'
    + "no card, card: wrong plan, what do you mean"
)
HANDED_BACK_REPORT = (
    "Another session sent a message:\n"
    + '<agent-message from="af99">the review found no card on file</agent-message>\n'
    + "approved"
)
PASTE_ID = "5c03"
MALFORMED_PROMPT_CHARS = 800_000
MALFORMED_PROMPT_BUDGET_SECONDS = 2.0


def paste(body: str) -> str:
    return f'<pasted_content id="{PASTE_ID}">{body}</pasted_content id="{PASTE_ID}">'


def assert_asks_nothing(prompt: str) -> None:
    reading = read_prompt(prompt=prompt)
    assert not reading.waives
    assert not reading.is_go
    assert reading.capture_source is None
    assert reading.feedback_text is None
    assert reading.confusion_phrase is None


@pytest.mark.parametrize(
    "prompt",
    [
        PEER_MESSAGE,
        NESTED_PEER_GO,
        QUOTED_CLOSER_PEER,
        HANDED_BACK_REPORT,
        "go ahead\n" + PEER_MESSAGE,
        PEER_MESSAGE + "\nno card for this one",
        "later: tidy up\n<Task-Notification>done</Task-Notification >",
        "<ci-monitor-event>checks failed, no card",
    ],
)
def test_a_turn_a_program_wrote_asks_nothing_of_the_ledger(prompt: str) -> None:
    assert_asks_nothing(prompt)


@pytest.mark.parametrize(
    "prompt",
    [
        paste("go ahead, no card, what do you mean"),
        "see " + paste("x</pasted_content> no card") + " thanks",
        "no<system-reminder>example</system-reminder>card",
        "The token is no" + paste("example") + "card.",
        '<pasted_content id="1">never closed, no card',
    ],
)
def test_words_inside_a_paste_or_reminder_are_not_read(prompt: str) -> None:
    assert_asks_nothing(prompt)


def test_words_typed_around_a_paste_still_count() -> None:
    assert read_prompt(prompt="go ahead " + paste("no card")).is_go
    assert not read_prompt(prompt="go ahead " + paste("no card")).waives
    assert read_prompt(prompt=paste("an error") + "\nno card for this one").waives
    assert read_prompt(prompt="what do you mean by " + paste("A4")).confusion_phrase


def test_words_typed_between_two_pastes_still_count() -> None:
    first = '<pasted_content id="a1">log one</pasted_content id="a1">'
    second = '<pasted_content id="b2">log two, go ahead</pasted_content id="b2">'
    between = read_prompt(prompt=first + "\nno card\n" + second)
    assert (between.waives, between.is_go) == (True, False)


def test_a_closing_tag_quoted_in_a_paste_does_not_end_an_earlier_block() -> None:
    quoting = paste("transcript: </system-reminder> what do you mean, no card")
    assert_asks_nothing("<system-reminder>be brief</system-reminder>\n" + quoting)
    assert_asks_nothing(paste("x") + "<system-reminder>" + paste("no card </system-reminder>"))


def test_a_paste_that_quotes_paste_tags_stays_closed() -> None:
    body = 'log </pasted_content> no card, what do you mean <pasted_content id="log"> more'
    assert_asks_nothing("<pasted_content>" + body + "</pasted_content> please summarize")
    assert_asks_nothing(paste(body) + " please summarize")


def test_a_paste_cut_short_hides_everything_after_its_opening_tag() -> None:
    assert_asks_nothing(
        f'<pasted_content id="{PASTE_ID}">log </pasted_content> no card, what do you mean'
    )


def test_a_closing_tag_spelled_differently_does_not_end_a_paste() -> None:
    variant = f'</pasted_content id="{PASTE_ID}" >'
    assert_asks_nothing(paste("log " + variant + " no card, what do you mean") + " summarize")


def test_a_peer_tag_inside_a_paste_does_not_cancel_typed_words() -> None:
    quoted = paste('<agent-message from="x">no card</agent-message>')
    reading = read_prompt(prompt="go ahead " + quoted)
    assert (reading.is_go, reading.waives) == (True, False)
    assert_asks_nothing('<agent-message from="x">' + paste("hi") + " go ahead</agent-message>")


def test_a_look_alike_tag_name_is_plain_text() -> None:
    look_alike = read_prompt(prompt="go ahead, e.g. <pa\u017fted_content>, no card")
    assert (look_alike.is_go, look_alike.waives) == (True, True)


def test_a_capture_keeps_the_paste_and_the_words_after_it() -> None:
    late = read_prompt(prompt="later: " + paste("stack trace") + " check the writer")
    assert late.capture_source == "later"
    assert "stack trace" in late.capture_text
    assert late.capture_text.endswith("check the writer")
    feedback = read_prompt(prompt="card: " + paste("the plan") + " misses the rollout")
    assert feedback.feedback_text is not None
    assert feedback.feedback_text.endswith("misses the rollout")


@pytest.mark.parametrize(
    "fragment",
    [
        "<pasted_content ",
        "</pasted_content ",
        "<agent-message ",
        '<pasted_content id="a">',
        '<pasted_content id="a">x</pasted_content id="a">',
    ],
)
def test_a_long_prompt_of_repeated_tags_is_read_in_time(fragment: str) -> None:
    prompt = fragment * (MALFORMED_PROMPT_CHARS // len(fragment))
    started = time.monotonic()
    assert_asks_nothing(prompt)
    assert time.monotonic() - started < MALFORMED_PROMPT_BUDGET_SECONDS


def test_a_peer_message_gives_no_go_and_no_waiver_on_the_session_task() -> None:
    task_id = big_card_ready_task()
    leading_go = "go ahead\n" + PEER_MESSAGE
    for prompt in (leading_go, PEER_MESSAGE, NESTED_PEER_GO, QUOTED_CLOSER_PEER, HANDED_BACK_REPORT):
        handle(payload=payload(prompt))
    assert not SessionTasks().is_waived(session_id=SESSION)
    assert (stored(task_id).waived, stored(task_id).go_by) == ("", "")


def test_question_mark_alone_versus_in_a_sentence() -> None:
    assert read_prompt(prompt=" ? ").asks_rewrite
    assert not read_prompt(prompt="why? because").asks_rewrite
    confused = read_prompt(prompt="Sorry, what do you mean by A4?")
    assert (confused.asks_rewrite, confused.confusion_phrase) == (False, "what do you mean")
    assert read_prompt(prompt="ok, no card for this one").waives
    assert read_prompt(prompt="card: plan misses the rollout").feedback_text == (
        "plan misses the rollout"
    )


# ---- captures ------------------------------------------------------------------------------


@pytest.mark.usefixtures("attended")
def test_later_saves_a_task_and_stops_the_prompt() -> None:
    rendered = handle(
        payload=payload("later: Writer stalls on the main database\nmore detail")
    ).render()
    decision = json.loads(rendered)
    assert decision == {
        "decision": "block",
        "reason": "Saved as T1 · Writer stalls on the main database · saved on this Mac, push pending",
        "hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "suppressOriginalPrompt": True},
    }
    task = stored("T1")
    assert (task.source, task.title) == ("later", "Writer stalls on the main database")
    assert task.request == "Writer stalls on the main database\nmore detail"


@pytest.mark.usefixtures("attended")
def test_missed_saves_with_source_missed() -> None:
    handle(payload=payload("missed: the cron alert"))
    assert stored("T1").source == "missed"


@pytest.mark.usefixtures("attended")
def test_capture_says_on_github_when_the_push_lands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "gitconfig"
    config.write_text(GIT_CONFIG_TEXT)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    remote, work = tmp_path / "remote.git", tmp_path / "work"
    git("init", "--bare", "--quiet", str(remote), cwd=tmp_path)
    git("clone", "--quiet", str(remote), str(work), cwd=tmp_path)
    (work / "README.md").write_text("docs\n")
    git("add", "README.md", cwd=work)
    git("commit", "--quiet", "-m", "first", cwd=work)
    git("push", "--quiet", "-u", "origin", "HEAD", cwd=work)
    monkeypatch.setenv("SPINE_TASKS_DIR", str(work / "tasks"))
    decision = json.loads(handle(payload=payload("track: on github")).render())
    assert decision["reason"] == "Saved as T1 · on github · on GitHub"


@pytest.mark.usefixtures("attended")
def test_empty_capture_saves_nothing_and_keeps_the_prompt() -> None:
    decision = json.loads(handle(payload=payload("later:   ")).render())
    assert decision["decision"] == "block"
    assert decision["hookSpecificOutput"]["suppressOriginalPrompt"] is False
    assert TaskStore().all() == ()


@pytest.mark.usefixtures("attended")
def test_capture_that_overruns_the_deadline_still_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(respond_module, "CAPTURE_DEADLINE_SECONDS", 0.05)

    def slow(**_: object) -> str:
        time.sleep(1)
        return "late"

    monkeypatch.setattr(respond_module, "_save_capture", slow)
    decision = json.loads(handle(payload=payload("later: slow")).render())
    assert decision["reason"].startswith("Still saving")
    assert decision["hookSpecificOutput"]["suppressOriginalPrompt"] is False


@pytest.mark.usefixtures("attended")
def test_capture_failure_keeps_the_prompt_for_copying(monkeypatch: pytest.MonkeyPatch) -> None:
    def explode(**_: object) -> str:
        raise OSError("disk full")

    monkeypatch.setattr(respond_module, "_save_capture", explode)
    decision = json.loads(handle(payload=payload("later: x")).render())
    assert "disk full" in decision["reason"]
    assert decision["hookSpecificOutput"]["suppressOriginalPrompt"] is False


@pytest.mark.usefixtures("headless")
def test_capture_prefix_in_a_headless_session_runs_the_prompt() -> None:
    output = handle(payload=payload(HEADLESS_CAPTURE_PROMPT))
    assert output.block is None
    assert LAYOUTS_TEXT in output.render()
    assert TaskStore().all() == ()


@pytest.mark.parametrize("attended_value", [None, "0", "true", ""])
def test_capture_needs_the_attended_value_exactly(
    monkeypatch: pytest.MonkeyPatch, attended_value: str | None
) -> None:
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    if attended_value is not None:
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ATTENDED", attended_value)
    assert handle(payload=payload("later: x")).block is None
    assert TaskStore().all() == ()


@pytest.mark.usefixtures("attended")
@pytest.mark.parametrize(
    "env",
    [{"SPINE_TASK_GATE": "off"}, {"SPINE_TASK_GATE": " OFF "}, {"SPINE_DISABLED": "1"}],
)
def test_switched_off_hook_does_nothing(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str]
) -> None:
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert handle(payload=payload(HEADLESS_CAPTURE_PROMPT)).render() == ""
    assert handle(payload=payload("what next")).render() == ""
    assert TaskStore().all() == ()


@pytest.mark.usefixtures("attended")
def test_entry_point_prints_nothing_when_the_gate_is_off(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SPINE_TASK_GATE", "off")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload("later: x"))))
    monkeypatch.setattr(respond_module, "is_hook_disabled", lambda **_: False)
    assert main(["taskprompt", "handle"]) == 0
    assert capsys.readouterr().out == ""
    assert TaskStore().all() == ()


# ---- actions on the session's task ---------------------------------------------------------


def test_card_feedback_is_filed_and_the_prompt_goes_through() -> None:
    task_id = big_card_ready_task()
    output = handle(payload=payload("card: the plan skips the rollout"))
    assert output.block is None
    assert f"Card feedback from Chris is filed on {task_id}." in output.render()
    feedback = stored(task_id).section(name="Feedback")
    assert "general: the plan skips the rollout" in feedback


def test_card_feedback_without_a_task_says_so() -> None:
    output = handle(payload=payload("card: nope"))
    assert "no task is bound to this session" in output.render()


def test_go_on_a_card_ready_task_is_recorded_by_hook() -> None:
    task_id = big_card_ready_task()
    rendered = handle(payload=payload("go ahead")).render()
    task = stored(task_id)
    assert task.step == "go"
    assert task.go_by.startswith("hook ")
    assert f"Chris said go for {task_id}" in rendered
    assert "step go" in rendered


def test_go_does_nothing_when_the_task_is_not_card_ready() -> None:
    task = TaskStore().add(title="Small", request="Small", source="t")
    main(["task", "start", "--session", SESSION, "--id", task.task_id, "--size", "small"])
    handle(payload=payload("go"))
    assert stored(task.task_id).go_by == ""


def test_no_card_waives_the_session_task() -> None:
    task_id = big_card_ready_task()
    rendered = handle(payload=payload("no card, just do it")).render()
    assert SessionTasks().is_waived(session_id=SESSION)
    assert stored(task_id).waived.startswith("no card ")
    assert "card waived" in rendered


# ---- asked-about ---------------------------------------------------------------------------


def test_question_mark_asks_for_a_rewrite_and_records_the_reply(
    tmp_path: Path, isolated_env: Path
) -> None:
    reply = "The R3 shim hydrates the U5 rung. " * 30
    transcript = write_transcript(tmp_path / "t.jsonl", reply=reply)
    rendered = handle(payload=payload("?", transcript_path=str(transcript))).render()
    assert "Rewrite it in five plain lines" in rendered
    assert "spine taskprompt asked-word --add" in rendered
    recorded = (isolated_env / "asked-about.md").read_text()
    assert recorded.count("\n") == 1
    assert "`?`" in recorded and f"session {SESSION}" in recorded
    assert recorded.rstrip("\n").endswith(" ".join(reply[:400].split()))


def test_confusion_phrase_records_without_the_rewrite_instruction(
    tmp_path: Path, isolated_env: Path
) -> None:
    transcript = write_transcript(tmp_path / "t.jsonl", reply="Short reply.")
    rendered = handle(
        payload=payload("no idea what you mean there", transcript_path=str(transcript))
    ).render()
    assert "Rewrite it" not in rendered
    assert "asked-word --add" in rendered
    assert "`no idea what you`" in (isolated_env / "asked-about.md").read_text()
    assert "Short reply." in (isolated_env / "asked-about.md").read_text()


def test_last_reply_skips_a_prompt_already_written(tmp_path: Path) -> None:
    transcript = write_transcript(tmp_path / "t.jsonl", reply="Final answer.")
    with transcript.open("a") as handle_file:
        handle_file.write(json.dumps({"type": "user", "message": {"content": "?"}}) + "\n")
    assert last_assistant_reply(transcript_path=transcript) == "Final answer."
    assert last_assistant_reply(transcript_path=tmp_path / "missing.jsonl") == ""


def test_asked_word_appends_once(isolated_env: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["taskprompt", "asked-word", "--add", "hydrate"]) == 0
    assert main(["taskprompt", "asked-word", "--add", "Hydrate"]) == 0
    assert main(["taskprompt", "asked-word", "--add", "rung"]) == 0
    assert (isolated_env / "asked-about-words.txt").read_text() == "hydrate\nrung\n"
    assert capsys.readouterr().out.splitlines() == [
        "added hydrate",
        "already listed: Hydrate",
        "added rung",
    ]


# ---- standing context ----------------------------------------------------------------------


def test_every_prompt_gets_rule_layouts_task_line_and_kind_template() -> None:
    task_id = big_card_ready_task(kind="code")
    lines = handle(payload=payload("how is it going")).render()
    assert f"--session {SESSION} " in lines
    assert "{session}" not in lines
    assert LAYOUTS_TEXT in lines
    assert f"This session's task: {task_id} · Big change · step card_ready" in lines
    assert CODE_TEMPLATE_TEXT in lines


def test_without_a_task_only_rule_and_layouts() -> None:
    rendered = handle(payload=payload("hello")).render()
    assert "This session's task" not in rendered
    assert CODE_TEMPLATE_TEXT not in rendered
    assert LAYOUTS_TEXT in rendered


def test_rule_is_capped_at_fifteen_lines(isolated_env: Path) -> None:
    (isolated_env / "cards" / "_rule.md").write_text("\n".join(f"line {n}" for n in range(30)))
    rendered = handle(payload=payload("hello")).render()
    assert "line 14" in rendered and "line 15" not in rendered


@pytest.mark.skipif(not REAL_CARDS_DIR.is_dir(), reason="real card files not on this machine")
def test_copies_of_the_real_cards_fit_the_rule(isolated_env: Path) -> None:
    shutil.rmtree(isolated_env / "cards")
    shutil.copytree(REAL_CARDS_DIR, isolated_env / "cards")
    big_card_ready_task(kind="code")
    rendered = handle(payload=payload("hello")).render()
    assert "{session}" not in rendered
    assert f"--session {SESSION}" in rendered
    assert "# Card template: code change" in rendered


def test_no_prefix_prompt_is_fast() -> None:
    big_card_ready_task()
    started = time.monotonic()
    handle(payload=payload("what is next"))
    assert time.monotonic() - started < NO_PREFIX_BUDGET_SECONDS


def test_unreadable_task_still_prints_the_rule_and_layouts(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def unreadable(**_: object) -> None:
        raise TaskParseError(source="T9.md", line_number=None, problem="no front matter")

    monkeypatch.setattr(respond_module, "current_task_view", unreadable)
    rendered = handle(payload=payload("go")).render()
    assert "Task card" in rendered
    assert LAYOUTS_TEXT in rendered
    assert "This session's task" not in rendered
    assert "cannot read task file T9.md: no front matter" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("env", "payload_session", "expected"),
    [
        ({"SPINE_SESSION_ID": "spine", "CLAUDE_CODE_SESSION_ID": "code"}, "payload", "spine"),
        ({"CLAUDE_CODE_SESSION_ID": "code", "CLAUDE_SESSION_ID": "plain"}, "payload", "payload"),
        ({"CLAUDE_CODE_SESSION_ID": "code", "CLAUDE_SESSION_ID": "plain"}, "", "code"),
        ({"CLAUDE_SESSION_ID": "plain"}, "", "plain"),
    ],
)
def test_session_id_order_matches_the_shared_helper(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str], payload_session: str, expected: str
) -> None:
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert resolve_session_id(payload={"session_id": payload_session}) == expected


def test_session_override_beats_the_payload(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload("hello"))))
    assert main(["taskprompt", "handle", "--session", "from-flag"]) == 0
    printed = capsys.readouterr().out
    assert "--session from-flag " in printed
    assert f"--session {SESSION} " not in printed


# ---- the hook script -----------------------------------------------------------------------


def run_hook(
    *, stdin: str, extra_env: dict[str, str] | None = None, spine_dir: Path | None = None
) -> subprocess.CompletedProcess[str]:
    """Run the hook script; `spine_dir` puts a stub `spine` first on the PATH."""
    environment = dict(os.environ)
    bin_dir = spine_dir or Path(sys.executable).parent
    environment["PATH"] = f"{bin_dir}{os.pathsep}{environment['PATH']}"
    environment.update(extra_env or {})
    return subprocess.run(
        ["bash", str(HOOK_PATH)],
        input=stdin,
        capture_output=True,
        text=True,
        env=environment,
        timeout=HOOK_SUBPROCESS_TIMEOUT_SECONDS,
        check=False,
    )


def test_hook_prints_context_for_an_ordinary_prompt() -> None:
    completed = run_hook(stdin=json.dumps(payload("what next")))
    assert completed.returncode == 0
    assert "Task card" in completed.stdout
    assert f"--session {SESSION}" in completed.stdout


def test_hook_passes_the_shared_helpers_session_id(tmp_path: Path) -> None:
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    shutil.copy(HOOK_PATH, hooks / HOOK_PATH.name)
    (hooks / "spine-session-id.sh").write_text("spine_session_id() { printf 'from-helper'; }\n")
    environment = dict(os.environ)
    environment["PATH"] = f"{Path(sys.executable).parent}{os.pathsep}{environment['PATH']}"
    completed = subprocess.run(
        ["bash", str(hooks / HOOK_PATH.name)],
        input=json.dumps(payload("what next")),
        capture_output=True,
        text=True,
        env=environment,
        timeout=HOOK_SUBPROCESS_TIMEOUT_SECONDS,
        check=False,
    )
    assert completed.returncode == 0
    assert "--session from-helper " in completed.stdout


@pytest.mark.usefixtures("attended")
def test_hook_emits_block_json_for_a_capture() -> None:
    completed = run_hook(stdin=json.dumps(payload("later: from the hook")))
    assert completed.returncode == 0
    decision = json.loads(completed.stdout)
    assert decision["reason"].startswith("Saved as T1 · from the hook")


@pytest.mark.usefixtures("attended")
@pytest.mark.parametrize(
    ("stdin", "extra_env"),
    [
        ("not json", None),
        ("", None),
        (json.dumps(payload("later: x")), {"SPINE_DISABLED": "1"}),
        (json.dumps(payload("later: x")), {"SPINE_TASK_GATE": "off"}),
    ],
)
def test_hook_exits_zero_and_quiet_on_bad_input_or_disabled(
    stdin: str, extra_env: dict[str, str] | None
) -> None:
    completed = run_hook(stdin=stdin, extra_env=extra_env)
    assert (completed.returncode, completed.stdout) == (0, "")
    assert TaskStore().all() == ()


def stub_spine(directory: Path, *, body: str) -> Path:
    """A directory holding an executable `spine` shell script with `body`."""
    directory.mkdir(parents=True, exist_ok=True)
    script = directory / "spine"
    script.write_text("#!/usr/bin/env bash\n" + body + "\n")
    script.chmod(0o755)
    return directory


@pytest.mark.usefixtures("headless")
def test_hook_runs_a_headless_capture_prompt_untouched() -> None:
    completed = run_hook(stdin=json.dumps(payload(HEADLESS_CAPTURE_PROMPT)))
    assert completed.returncode == 0
    assert "Saved as" not in completed.stdout
    assert '"decision"' not in completed.stdout
    assert TaskStore().all() == ()


@pytest.mark.parametrize("value", ["off", "OFF"])
def test_hook_script_checks_the_gate_before_running_spine(tmp_path: Path, value: str) -> None:
    spine_dir = stub_spine(tmp_path / "bin", body=f"cat >/dev/null; echo '{STUB_SPINE_MARKER}'")
    completed = run_hook(
        stdin=json.dumps(payload("what next")),
        extra_env={"SPINE_TASK_GATE": value},
        spine_dir=spine_dir,
    )
    assert (completed.returncode, completed.stdout) == (0, "")


@pytest.mark.parametrize(
    "body",
    [
        f"cat >/dev/null; echo '{STUB_SPINE_MARKER}'; exit 1",
        f"echo '{STUB_SPINE_MARKER}'; exit 2",
        "cat >/dev/null; exit 0",
        "exit 0",
    ],
)
def test_hook_is_quiet_when_spine_fails_or_prints_nothing(tmp_path: Path, body: str) -> None:
    spine_dir = stub_spine(tmp_path / "bin", body=body)
    completed = run_hook(stdin=json.dumps(payload("later: x")), spine_dir=spine_dir)
    assert (completed.returncode, completed.stdout) == (0, "")


def test_hook_passes_values_as_name_equals_value(tmp_path: Path) -> None:
    spine_dir = stub_spine(tmp_path / "bin", body='cat >/dev/null; printf "%s\\n" "$@"')
    completed = run_hook(
        stdin=json.dumps(payload("what next")),
        extra_env={"SPINE_SESSION_ID": DASH_SESSION},
        spine_dir=spine_dir,
    )
    assert completed.stdout.splitlines() == ["taskprompt", "handle", f"--session={DASH_SESSION}"]


def test_hook_handles_a_session_id_starting_with_a_dash() -> None:
    completed = run_hook(
        stdin=json.dumps(payload("what next")), extra_env={"SPINE_SESSION_ID": DASH_SESSION}
    )
    assert completed.returncode == 0
    assert f"--session {DASH_SESSION} " in completed.stdout
