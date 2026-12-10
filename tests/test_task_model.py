"""Task file parsing and rendering: round trips, unknown content kept, bad files refused."""

from __future__ import annotations

import pytest

from spine.constants import TASK_FIELDS, TASK_SECTIONS
from spine.task.messages import Message, add_message, mark_read, messages, unread
from spine.task.model import (
    InvalidTaskValueError,
    TaskParseError,
    new_task,
    parse_task,
    render_task,
    split_task_id,
    task_to_dict,
)

HAND_WRITTEN = (
    "---\n"
    "id: T42\n"
    "title: Writer stalls on the main database\n"
    "kind: investigation\n"
    "size:   small   \n"
    "step: working\n"
    "# a comment Chris left\n"
    "\n"
    "goal:\n"
    "priority_hint: high\n"
    "source: later\n"
    "---\n"
    "Stray text before any section.\n"
    "## Request\n"
    "Chris's words, verbatim.\n"
    "\n"
    "## Card\n"
    "```\n"
    "## not a heading inside a fence\n"
    "```\n"
    "- [ ] done means one\n"
    "\n"
    "## Scratch notes\n"
    "Kept even though nobody knows this section.\n"
    "\n"
    "## Needs you\n"
    "- [ ] Which table?\n"
    "- [x] Which env? — answer: prod\n"
    "## Log\n"
    "- 2026-12-09T10:00:00-05:00 created"
)


def test_unchanged_task_renders_byte_for_byte() -> None:
    task = parse_task(text=HAND_WRITTEN)
    assert render_task(task=task) == HAND_WRITTEN


def test_crlf_file_round_trips() -> None:
    crlf = HAND_WRITTEN.replace("\n", "\r\n")
    assert render_task(task=parse_task(text=crlf)) == crlf


def test_fields_unknown_keys_and_sections_are_read() -> None:
    task = parse_task(text=HAND_WRITTEN)
    assert task.task_id == "T42"
    assert task.size == "small"
    assert task.goal == ""
    assert task.extra_fields == {"priority_hint": "high"}
    assert task.section_names == ("Request", "Card", "Scratch notes", "Needs you", "Log")
    assert "## not a heading inside a fence" in task.card
    assert task.has_card
    assert task.questions() == ((False, "Which table?"), (True, "Which env? — answer: prod"))
    assert task.open_question_count == 1


def test_changing_one_field_rewrites_only_that_line() -> None:
    task = parse_task(text=HAND_WRITTEN).with_fields(fields={"step": "in_review"})
    rendered = render_task(task=task)
    assert rendered == HAND_WRITTEN.replace("step: working\n", "step: in_review\n")


def test_setting_an_equal_value_keeps_the_original_spacing() -> None:
    task = parse_task(text=HAND_WRITTEN).with_fields(fields={"size": "small"})
    assert render_task(task=task) == HAND_WRITTEN


def test_new_field_is_appended_and_empty_value_renders_bare_key() -> None:
    task = parse_task(text=HAND_WRITTEN).with_fields(fields={"pr": "https://x/1", "goal": None})
    rendered = render_task(task=task)
    assert "source: later\npr: https://x/1\n---\n" in rendered
    assert "\ngoal:\n" in rendered


def test_invalid_step_is_refused() -> None:
    with pytest.raises(InvalidTaskValueError):
        parse_task(text=HAND_WRITTEN).with_fields(fields={"step": "finished"})


def test_go_by_must_name_who_said_go() -> None:
    task = parse_task(text=HAND_WRITTEN)
    assert task.with_fields(fields={"go_by": "hook 2026-12-09T10:00:00"}).go_by.startswith("hook")
    with pytest.raises(InvalidTaskValueError):
        task.with_fields(fields={"go_by": "slack 2026"})


def test_section_replace_keeps_other_sections_and_demotes_headings() -> None:
    task = parse_task(text=HAND_WRITTEN).with_section(
        name="Card", text="Goal: find it\n## Done means\n- [ ] found"
    )
    assert task.card == "Goal: find it\n### Done means\n- [ ] found"
    assert task.section(name="Scratch notes") == "Kept even though nobody knows this section."
    assert render_task(task=task).startswith(HAND_WRITTEN.split("## Card")[0])


def test_missing_known_section_is_inserted_in_canonical_order() -> None:
    task = parse_task(text=HAND_WRITTEN).with_section(name="Feedback", text="- general: shorter")
    assert task.section_names == (
        "Request",
        "Card",
        "Scratch notes",
        "Needs you",
        "Feedback",
        "Log",
    )


def test_appending_to_the_last_section() -> None:
    task = parse_task(text=HAND_WRITTEN).with_line_appended(name="Log", line="- later  event")
    assert task.section(name="Log").splitlines()[-1] == "- later event"


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("id: T1\n---\n", "starts with"),
        ("---\nid: T1\n## Request\n", "no closing"),
        ("---\ntitle: x\n---\n", "no id"),
        ("---\nid: T1\n  nested: yes\n---\n", "flat"),
        ("---\nid: T1\njust words\n---\n", "key: value"),
        ("---\nid: T1\nid: T2\n---\n", "twice"),
        ("", "starts with"),
    ],
)
def test_unparseable_files_raise_a_clear_error(text: str, problem: str) -> None:
    with pytest.raises(TaskParseError, match=problem):
        parse_task(text=text, source="T1.md")


def test_new_task_has_every_field_and_section_and_parses_back() -> None:
    task = new_task(
        task_id="T7",
        title="  Fix   the thing ",
        request="please fix\nthe thing",
        source="later",
        created_at="2026-12-09T10:00:00-05:00",
    )
    assert tuple(task.fields) == TASK_FIELDS
    assert task.section_names == TASK_SECTIONS
    assert task.title == "Fix the thing"
    assert task.step == "saved"
    assert task.request == "please fix\nthe thing"
    assert task.updated_at == task.created_at == "2026-12-09T10:00:00-05:00"
    assert not task.has_card
    rendered = render_task(task=task)
    assert render_task(task=parse_task(text=rendered)) == rendered


def test_new_task_rejects_unknown_source() -> None:
    with pytest.raises(InvalidTaskValueError):
        new_task(task_id="T1", title="x", request="x", source="email")


def test_split_task_id() -> None:
    assert split_task_id(task_id="T42") == ("T", 42)
    assert split_task_id(task_id="D3") == ("D", 3)
    assert split_task_id(task_id="T-1") is None


def test_task_to_dict_includes_card_flag() -> None:
    view = task_to_dict(task=parse_task(text=HAND_WRITTEN))
    assert view["id"] == "T42"
    assert view["has_card"] is True
    assert view["priority_hint"] == "high"
    assert view["open_questions"] == 1


# ---- the message thread ----------------------------------------------------------------------


def _fresh_task():
    return new_task(task_id="T8", title="Widgets", request="make widgets", source="t")


def test_messages_survive_render_and_parse_and_sit_before_the_log() -> None:
    task = add_message(task=_fresh_task(), author="you", text="  use the\n backend_api  ")
    task = add_message(task=task, author="worker", text="on it")
    reread = parse_task(text=render_task(task=task))
    assert reread.section_names == (*TASK_SECTIONS[:-1], "Messages", TASK_SECTIONS[-1])
    assert reread.request == "make widgets"
    assert reread.section(name="Log").startswith("- ")
    found = messages(task=reread)
    assert [(found_message.author, found_message.text) for found_message in found] == [
        ("you", "use the backend_api"),
        ("worker", "on it"),
    ]
    assert all(found_message.stamp for found_message in found)
    assert render_task(task=parse_task(text=render_task(task=reread))) == render_task(task=reread)


def test_a_message_needs_text_and_a_known_author() -> None:
    with pytest.raises(InvalidTaskValueError):
        add_message(task=_fresh_task(), author="you", text="   ")
    with pytest.raises(InvalidTaskValueError):
        add_message(task=_fresh_task(), author="someone", text="hi")


def test_lines_that_are_not_messages_are_skipped() -> None:
    task = _fresh_task().with_section(
        name="Messages",
        text="- 2026-12-09T10:00:00-08:00 you: first\nfree text\n- stamp nobody: x",
    )
    assert messages(task=task) == (
        Message(stamp="2026-12-09T10:00:00-08:00", author="you", text="first"),
    )


def test_unread_counts_only_your_messages_past_messages_read() -> None:
    task = add_message(task=_fresh_task(), author="you", text="one")
    task = add_message(task=task, author="worker", text="reply")
    task = add_message(task=task, author="you", text="two")
    assert [message.text for message in unread(task=task)] == ["one", "two"]
    task = mark_read(task=task)
    assert task.field(key="messages_read") == "2"
    assert unread(task=task) == ()
    task = add_message(task=task, author="you", text="three")
    assert [message.text for message in unread(task=task)] == ["three"]


@pytest.mark.parametrize("stored", ["", "lots", "-3", "1.5"])
def test_an_invalid_messages_read_counts_as_none_read(stored: str) -> None:
    task = add_message(task=_fresh_task(), author="you", text="one")
    task = task.with_fields(fields={"messages_read": stored})
    assert [message.text for message in unread(task=task)] == ["one"]
