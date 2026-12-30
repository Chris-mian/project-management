"""The lead's plan for a milestone: the facts it reads, the plan file, and the manifest."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from spine.cli import main
from spine.lead.client import AnthropicLead, PlanResponseError, parse_plan, plan_schema
from spine.lead.facts import UnknownMilestoneError, milestone_facts
from spine.lead.manifest import ManifestError, read_manifest
from spine.lead.plan_file import (
    PlanLockedError,
    plan_path,
    read_plan_file,
    render_plan_file,
    write_plan_file,
)
from spine.lead.prompt import lead_prompt
from spine.model import Doc, DocKind, Project, ReadWhen
from spine.plan import plan_in
from spine.task.model import new_task
from spine.taskboard.project import project_view

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone(timedelta(hours=-5)))
SLUG = "relay"
PLAN_LINES = (
    "# Relay",
    "## Milestone 1 — One switch (target Jan 15, 2027)",
    "Build one switch every route reads.",
    "- [ ] Build the switch (REL-10)",
    "- [x] Decide the name (REL-11)",
    "### Notes",
    "- the switch defaults to off",
    "## Milestone 2 — Every route (target Feb 3)",
    "- [ ] Move route A (REL-20)",
    "## Reference",
    "- not milestone text",
)
PLAN_BODY = "\n".join(PLAN_LINES)


def _doc() -> Doc:
    return Doc(
        doc_id=f"{SLUG}:README",
        path=Path("README.md"),
        kind=DocKind.ROLLOUT,
        read_when=ReadWhen.IN_AREA,
        title="README.md",
        body=PLAN_BODY,
        project_slug=SLUG,
    )


def _view():
    task = new_task(
        task_id="T1", title="Wire the switch", request="x", source="t", step="working", goal=SLUG
    ).with_fields(fields={"milestone": "milestone-1"})
    return project_view(
        project=Project(slug=SLUG, name="Relay", docs_dir=Path(".")),
        tasks=(task,),
        plan=plan_in(doc=_doc()),
        now=NOW,
    )


def _facts():
    return milestone_facts(view=_view(), key="milestone-1", docs=(_doc(),), now=NOW)


def _task(*, key: str, order: int, depends_on: tuple[str, ...] = ()) -> dict[str, object]:
    return {
        "key": key,
        "title": f"Do {key}",
        "kind": "code",
        "size": "small",
        "order": order,
        "depends_on": list(depends_on),
        "ticket": "",
        "card": "Problem: p.\nGoal: g.\nHow: h.",
    }


def _answer(*, tasks: list[dict[str, object]] | None = None) -> str:
    return json.dumps(
        {
            "summary": "Ship the switch, then move route A.",
            "dates": [{"when": "2027-01-10", "what": "switch merged", "basis": "two PRs"}],
            "deliverables": [{"what": "the switch", "done_when": "routes read it"}],
            "risks": [{"risk": "route A owner busy", "mitigation": "start early"}],
            "open_questions": [],
            "needs_decision": [
                {"question": "Default on?", "recommendation": "off", "if_wrong": "flip it"}
            ],
            "decided": [{"decision": "one PR per route", "why": "small reviews"}],
            "alternatives": [{"option": "a config file", "why_not": "no audit trail"}],
            "outside_brief": [{"idea": "a dry-run mode", "why": "safer first week"}],
            "tasks": tasks
            if tasks is not None
            else [_task(key="switch", order=1), _task(key="docs", order=2, depends_on=("switch",))],
        }
    )


class FakeMessages:
    def __init__(self, *, text: str) -> None:
        self.text = text
        self.calls: list[dict[str, object]] = []

    def create(self, **keywords: object) -> object:
        self.calls.append(keywords)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=self.text)])


# ---- facts --------------------------------------------------------------------------------


def test_facts_carry_the_milestone_its_section_and_its_tasks() -> None:
    facts = _facts()
    assert facts.title.startswith("Milestone 1")
    assert facts.target == "2027-01-15"
    assert "Build one switch every route reads." in facts.section_text
    # A lower heading stays in the section; the next milestone and later headings do not.
    assert "the switch defaults to off" in facts.section_text
    assert "Move route A" not in facts.section_text
    assert facts.open_items == ("Build the switch (REL-10) [not_started]",)
    assert facts.tasks == ("T1 [working, unset, unset] Wire the switch",)
    assert facts.other_milestones[0].startswith("milestone-2: Milestone 2")


def test_an_unknown_milestone_names_the_keys_there_are() -> None:
    with pytest.raises(UnknownMilestoneError, match="milestone-1, milestone-2"):
        milestone_facts(view=_view(), key="m9", docs=(_doc(),), now=NOW)


def test_the_prompt_states_the_facts() -> None:
    prompt = lead_prompt(facts=_facts())
    assert "Milestone to plan: milestone-1" in prompt
    assert "Today: 2026-12-15" in prompt
    assert "- T1 [working" in prompt
    assert "## Questions already waiting on the owner\n- none" in prompt


# ---- the model's answer ---------------------------------------------------------------------


def test_one_call_returns_the_plan_with_its_manifest() -> None:
    messages = FakeMessages(text=_answer())
    plan = AnthropicLead(client=SimpleNamespace(messages=messages)).plan(facts=_facts())
    assert len(messages.calls) == 1
    assert messages.calls[0]["output_config"]["format"]["schema"] == plan_schema()
    assert [task.key for task in plan.manifest.tasks] == ["switch", "docs"]
    assert plan.manifest.project == SLUG and plan.manifest.milestone == "milestone-1"
    assert plan.entries(field="needs_decision") == (("Default on?", "off", "flip it"),)


def test_every_schema_field_is_required_so_no_section_is_skipped() -> None:
    schema = plan_schema()
    assert set(schema["required"]) == set(schema["properties"])
    assert "outside_brief" in schema["required"] and "decided" in schema["required"]


@pytest.mark.parametrize(
    ("tasks", "message"),
    [
        ([], "at least one task"),
        ([_task(key="a", order=1), _task(key="a", order=2)], "repeat"),
        ([_task(key="a", order=1, depends_on=("zz",))], "unknown"),
        ([_task(key="a", order=1, depends_on=("b",)), _task(key="b", order=2)], "earlier"),
        ([_task(key="a", order=1, depends_on=("b",)), _task(key="b", order=1)], "earlier"),
        ([{**_task(key="a", order=1), "kind": "unset"}], "kind"),
        ([{**_task(key="a", order=1), "size": "huge"}], "size"),
        ([_task(key="Bad Key", order=1)], "lower-case"),
        ([{**_task(key="a", order=1), "order": True}], "order"),
    ],
)
def test_a_manifest_that_breaks_a_rule_is_refused(tasks, message) -> None:
    with pytest.raises(PlanResponseError, match=message):
        parse_plan(payload=_answer(tasks=tasks), facts=_facts())


def test_an_answer_that_is_not_json_is_refused() -> None:
    with pytest.raises(PlanResponseError, match="not JSON"):
        parse_plan(payload="sure, here is a plan", facts=_facts())


# ---- the plan file ----------------------------------------------------------------------------


def _plan():
    return parse_plan(payload=_answer(), facts=_facts())


def test_the_plan_file_has_every_section_and_a_manifest_that_reads_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tmp_path / "tasks"))
    path = write_plan_file(plan=_plan(), made_at="2026-12-15T12:00:00-05:00")
    assert path == tmp_path / "tasks" / "lead-plans" / "relay--milestone-1.md"
    text = path.read_text(encoding="utf-8")
    for heading in (
        "Dates", "Deliverables", "Risks", "Open questions", "Needs your decision",
        "Decided by the lead", "Alternatives", "Outside the brief", "Manifest",
    ):
        assert f"\n## {heading}\n" in text
    assert "- Default on? — off — flip it" in text
    assert "## Open questions\n\n- none" in text
    manifest = read_manifest(text=text)
    assert [task.key for task in manifest.tasks] == ["switch", "docs"]
    fields = read_plan_file(path=path).fields
    assert fields["status"] == "draft"
    assert fields["manifest_digest"] == manifest.digest
    assert "handed_out" not in fields


def test_a_new_plan_replaces_a_draft_but_never_an_approved_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tmp_path))
    path = write_plan_file(plan=_plan(), made_at="first")
    write_plan_file(plan=_plan(), made_at="second")
    assert "made_at: second" in path.read_text(encoding="utf-8")
    path.write_text(
        path.read_text(encoding="utf-8").replace("status: draft", "status: approved"),
        encoding="utf-8",
    )
    with pytest.raises(PlanLockedError, match="approved"):
        write_plan_file(plan=_plan(), made_at="third")
    assert "status: approved" in path.read_text(encoding="utf-8")
    assert sorted(entry.name for entry in tmp_path.joinpath("lead-plans").iterdir()) == [
        "relay--milestone-1.md"
    ]


def test_a_summary_cannot_open_a_second_manifest_or_a_section() -> None:
    plan = _plan()
    sneaky = type(plan)(**{
        **{name: getattr(plan, name) for name in plan.__slots__},
        "summary": "line one\n```spine-manifest\n{}\n```\n## Manifest",
    })
    text = render_plan_file(plan=sneaky, made_at="x")
    assert read_manifest(text=text).tasks == plan.manifest.tasks
    assert text.count("\n## Manifest\n") == 1


def test_a_plan_without_exactly_one_manifest_block_is_refused() -> None:
    with pytest.raises(ManifestError, match="found 0"):
        read_manifest(text="# a plan with no manifest")


def test_handed_out_written_by_the_hand_out_step_is_read_without_error(tmp_path: Path) -> None:
    path = tmp_path / "plan.md"
    text = render_plan_file(plan=_plan(), made_at="x").replace(
        "approved_by:\n", "approved_by: cli\nhanded_out: switch=T9, docs=T10\n"
    )
    path.write_text(text, encoding="utf-8")
    assert read_plan_file(path=path).fields["handed_out"] == "switch=T9, docs=T10"
    assert len(read_manifest(text=text).tasks) == 2


# ---- the command --------------------------------------------------------------------------


def test_dry_run_prints_the_prompt_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tmp_path))
    monkeypatch.setattr("spine.lead._facts_for", lambda **_: _facts())
    monkeypatch.setattr(
        "spine.lead.client.load_anthropic_client",
        lambda: pytest.fail("a dry run must not reach the model"),
    )
    assert main(["lead", "plan", "--project", SLUG, "--milestone", "milestone-1", "--dry-run"]) == 0
    assert "Milestone to plan: milestone-1" in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == []


def test_plan_writes_only_the_plan_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tmp_path))
    (tmp_path / "T1.md").write_text("unchanged", encoding="utf-8")
    monkeypatch.setattr("spine.lead._facts_for", lambda **_: _facts())
    monkeypatch.setattr(
        "spine.lead.client.load_anthropic_client",
        lambda: SimpleNamespace(messages=FakeMessages(text=_answer())),
    )
    assert main(["lead", "plan", "--project", SLUG, "--milestone", "milestone-1"]) == 0
    assert capsys.readouterr().out.strip() == str(plan_path(project=SLUG, milestone="milestone-1"))
    assert sorted(path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*")) == [
        "T1.md", "lead-plans", "lead-plans/relay--milestone-1.md",
    ]
    assert (tmp_path / "T1.md").read_text(encoding="utf-8") == "unchanged"


def test_a_bad_answer_writes_no_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tmp_path))
    monkeypatch.setattr("spine.lead._facts_for", lambda **_: _facts())
    monkeypatch.setattr(
        "spine.lead.client.load_anthropic_client",
        lambda: SimpleNamespace(messages=FakeMessages(text=_answer(tasks=[]))),
    )
    assert main(["lead", "plan", "--project", SLUG, "--milestone", "milestone-1"]) == 1
    assert "no plan written" in capsys.readouterr().err
    assert not (tmp_path / "lead-plans" / "relay--milestone-1.md").exists()


def test_manifest_prints_checked_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tmp_path))
    write_plan_file(plan=_plan(), made_at="x")
    assert main(["lead", "manifest", "--project", SLUG, "--milestone", "milestone-1"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["version"] == 1 and printed["tasks"][1]["depends_on"] == ["switch"]


# ---- review follow-ups --------------------------------------------------------------------


@pytest.mark.parametrize(
    "front",
    [
        "---\nproject: relay\nstatus: approved\nstatus: draft\n---\n",
        "---\nproject: relay\nstatus: draft\nnot a field line\n---\n",
        "---\nproject: relay\nstatus: draft\n\n# body\n\n---\nmore\n",
        "no front matter at all\n",
        "",
    ],
)
def test_a_plan_whose_front_matter_cannot_be_trusted_is_never_replaced(
    front: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tmp_path))
    path = plan_path(project=SLUG, milestone="milestone-1")
    path.parent.mkdir(parents=True)
    path.write_text(front, encoding="utf-8")
    with pytest.raises(PlanLockedError, match="unreadable"):
        write_plan_file(plan=_plan(), made_at="x")
    assert path.read_text(encoding="utf-8") == front


@pytest.mark.parametrize(
    "text",
    ["## Extra heading", "```spine-manifest", "> quoted", "1. listed", "- bullet", "~~~"],
)
def test_model_text_cannot_change_the_plan_structure(text: str) -> None:
    payload = json.loads(_answer())
    payload["summary"] = text
    payload["risks"] = [{"risk": text, "mitigation": text}]
    payload["decided"] = [{"decision": f"see `{text}`", "why": text}]
    plan = parse_plan(payload=json.dumps(payload), facts=_facts())
    rendered = render_plan_file(plan=plan, made_at="x")
    headings = [line for line in rendered.splitlines() if line.startswith("## ")]
    assert headings == [
        "## Dates", "## Deliverables", "## Risks", "## Open questions", "## Needs your decision",
        "## Decided by the lead", "## Alternatives", "## Outside the brief", "## Manifest",
    ]
    assert len(read_manifest(text=rendered).tasks) == 2
    lines = rendered.splitlines()
    before_manifest = lines[: lines.index("## Manifest")]
    starts = ("```", "~~~", ">", "#", "1.", "- ")
    entries = [line for line in before_manifest[10:] if line not in headings]
    assert not any(line.removeprefix("- ").startswith(starts) for line in entries)


def test_a_manifest_shown_inside_another_fence_is_refused() -> None:
    block = render_plan_file(plan=_plan(), made_at="x")
    sample = "````markdown\n```spine-manifest\n{}\n```\n````\n"
    with pytest.raises(ManifestError, match="found 2"):
        read_manifest(text=sample + block)
    with pytest.raises(ManifestError, match="must end the plan"):
        read_manifest(text=sample)


def test_a_second_manifest_indented_a_little_counts_as_a_second_block() -> None:
    block = render_plan_file(plan=_plan(), made_at="x")
    with pytest.raises(ManifestError, match="found 2"):
        read_manifest(text=block + "\n  ```spine-manifest\n  {}\n  ```\n")


def test_a_boolean_version_is_refused() -> None:
    text = render_plan_file(plan=_plan(), made_at="x").replace('"version": 1', '"version": true')
    with pytest.raises(ManifestError, match="version"):
        read_manifest(text=text)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("needs_decision", ["Increase the budget?"]),
        ("risks", [{"risk": None, "mitigation": "x"}]),
        ("risks", [{"risk": {"a": 1}, "mitigation": "x"}]),
        ("summary", None),
    ],
)
def test_an_entry_outside_the_schema_refuses_the_plan(field: str, value: object) -> None:
    payload = json.loads(_answer())
    payload[field] = value
    with pytest.raises(PlanResponseError):
        parse_plan(payload=json.dumps(payload), facts=_facts())


def test_the_real_client_is_built_without_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}
    retrying = SimpleNamespace(with_options=lambda **options: seen.update(options) or "no-retry")
    monkeypatch.setattr("spine.lead.client.load_anthropic_client", lambda: retrying)
    assert AnthropicLead()._ensure_client() == "no-retry"
    assert seen == {"max_retries": 0}


def _facts_from(*, body: str):
    doc = Doc(
        doc_id=f"{SLUG}:README", path=Path("README.md"), kind=DocKind.ROLLOUT,
        read_when=ReadWhen.IN_AREA, title="README.md", body=body, project_slug=SLUG,
    )
    view = project_view(
        project=Project(slug=SLUG, name="Relay", docs_dir=Path(".")),
        tasks=(), plan=plan_in(doc=doc), now=NOW,
    )
    return milestone_facts(view=view, key=view.milestones[0].milestone.key, docs=(doc,), now=NOW)


FENCED_EXAMPLE = (
    "## Milestone 1 — One switch", "```", "## Example", "```", "- [ ] keep this line",
    "## Milestone 2 — Routes", "- [ ] Move route A",
)
DEEPER_MILESTONE = ("## M1 — One switch", "- [ ] Build it", "### M2 — Routes", "- [ ] Move route A")


def test_a_heading_inside_a_fence_does_not_end_the_section() -> None:
    section = _facts_from(body="\n".join(FENCED_EXAMPLE)).section_text
    assert "keep this line" in section and "## Example" in section
    assert "Move route A" not in section


def test_a_deeper_milestone_heading_still_ends_the_section() -> None:
    facts = _facts_from(body="\n".join(DEEPER_MILESTONE))
    assert facts.key == "m1"
    assert "Build it" in facts.section_text and "Move route A" not in facts.section_text


# ---- review follow-ups, round 2 -------------------------------------------------------------


def test_a_card_with_a_unicode_line_separator_reads_back_whole() -> None:
    payload = json.loads(_answer())
    payload["tasks"][0]["card"] = "Problem: one\u2028two\u0085three"
    plan = parse_plan(payload=json.dumps(payload), facts=_facts())
    manifest = read_manifest(text=render_plan_file(plan=plan, made_at="x"))
    assert manifest.tasks[0].card == "Problem: one\u2028two\u0085three"
    assert manifest.digest == plan.manifest.digest


@pytest.mark.parametrize("text", ["<pre>", "<div>", "<!--", "a \\` b", "x\\<y"])
def test_html_and_backslashes_from_the_model_stay_text(text: str) -> None:
    payload = json.loads(_answer())
    payload["summary"] = text
    payload["risks"] = [{"risk": text, "mitigation": "m"}]
    rendered = render_plan_file(plan=parse_plan(payload=json.dumps(payload), facts=_facts()), made_at="x")
    assert not any(line.lstrip("- ").startswith("<") for line in rendered.splitlines())
    assert len(read_manifest(text=rendered).tasks) == 2


def test_a_plan_with_raw_html_is_refused_by_the_reader() -> None:
    text = "<!--\n" + render_plan_file(plan=_plan(), made_at="x")
    with pytest.raises(ManifestError, match="raw HTML"):
        read_manifest(text=text)


@pytest.mark.parametrize("version", ["1.0", "1e0"])
def test_a_float_version_is_refused(version: str) -> None:
    text = render_plan_file(plan=_plan(), made_at="x").replace('"version": 1', f'"version": {version}')
    with pytest.raises(ManifestError, match="version"):
        read_manifest(text=text)


@pytest.mark.parametrize(
    "change",
    [
        lambda payload: payload["risks"][0].update(extra="x"),
        lambda payload: payload["tasks"][0].update(extra="x"),
        lambda payload: payload["tasks"][0].pop("card"),
        lambda payload: payload["tasks"][0].pop("depends_on"),
        lambda payload: payload.update(bonus=[]),
        lambda payload: payload.pop("alternatives"),
    ],
)
def test_keys_outside_the_schema_or_missing_from_it_refuse_the_plan(change) -> None:
    payload = json.loads(_answer())
    change(payload)
    with pytest.raises(PlanResponseError, match="keys differ"):
        parse_plan(payload=json.dumps(payload), facts=_facts())


def test_a_wholly_blank_entry_is_left_out() -> None:
    payload = json.loads(_answer())
    payload["risks"] = [{"risk": "  ", "mitigation": "\n"}]
    rendered = render_plan_file(plan=parse_plan(payload=json.dumps(payload), facts=_facts()), made_at="x")
    assert "## Risks\n\n- none" in rendered


def test_the_documents_open_questions_reach_the_prompt() -> None:
    questions = Doc(
        doc_id=f"{SLUG}:questions", path=Path("questions.md"), kind=DocKind.ROLLOUT,
        read_when=ReadWhen.IN_AREA, title="questions.md",
        body="# Questions\n## Open questions\n- Can support own rollback?", project_slug=SLUG,
    )
    facts = milestone_facts(view=_view(), key="milestone-1", docs=(_doc(), questions), now=NOW)
    assert "Can support own rollback?" in facts.open_questions
    assert "- Can support own rollback?" in lead_prompt(facts=facts)


def test_a_number_too_long_to_decode_is_a_manifest_error() -> None:
    text = render_plan_file(plan=_plan(), made_at="x").replace('"order": 1', '"order": ' + "9" * 5000, 1)
    with pytest.raises(ManifestError, match="not JSON"):
        read_manifest(text=text)


# ---- review follow-ups, round 3 -------------------------------------------------------------


def test_a_renamed_task_field_on_disk_is_refused_not_defaulted() -> None:
    text = render_plan_file(plan=_plan(), made_at="x").replace('"depends_on": [\n        "switch"', '"dependsOn": [\n        "switch"')
    assert '"dependsOn"' in text
    with pytest.raises(ManifestError, match="keys differ"):
        read_manifest(text=text)


def test_a_closing_fence_with_a_no_break_space_does_not_close() -> None:
    block = render_plan_file(plan=_plan(), made_at="x")
    with pytest.raises(ManifestError):
        read_manifest(text="```text\n```\u00a0\n" + block)


def test_a_second_manifest_in_a_quote_or_list_is_counted() -> None:
    block = render_plan_file(plan=_plan(), made_at="x")
    for extra in ("\n> ```spine-manifest\n> {}\n> ```\n", "\n- ```spine-manifest\n  {}\n  ```\n"):
        with pytest.raises(ManifestError, match="found 2"):
            read_manifest(text=block + extra)


def test_a_card_that_spells_a_fence_round_trips() -> None:
    payload = json.loads(_answer())
    payload["tasks"][0]["card"] = "see ```spine-manifest and ~~~spine-manifest here"
    plan = parse_plan(payload=json.dumps(payload), facts=_facts())
    manifest = read_manifest(text=render_plan_file(plan=plan, made_at="x"))
    assert manifest.tasks[0].card == "see ```spine-manifest and ~~~spine-manifest here"


def test_an_unpaired_surrogate_is_refused_by_both_readers() -> None:
    payload = json.loads(_answer())
    payload["tasks"][0]["card"] = "\ud800"
    with pytest.raises(PlanResponseError):
        parse_plan(payload=json.dumps(payload), facts=_facts())
    payload = json.loads(_answer())
    payload["summary"] = "\ud800"
    with pytest.raises(PlanResponseError):
        parse_plan(payload=json.dumps(payload), facts=_facts())
    text = render_plan_file(plan=_plan(), made_at="x").replace("Problem: p.", "\\ud800", 1)
    with pytest.raises(ManifestError, match="cannot be written"):
        read_manifest(text=text)


@pytest.mark.parametrize(
    ("text", "written"),
    [
        ("3.14 days", "3.14 days"),
        ("1. listed", "1\\. listed"),
        ("2) listed", "2\\) listed"),
        ("x\\<y", "x\\\\\\<y"),
    ],
)
def test_model_text_is_escaped_only_where_markdown_needs_it(text: str, written: str) -> None:
    from spine.lead.plan_file import inline_text

    assert inline_text(text=text) == written



# ---- review follow-ups, round 4 -------------------------------------------------------------


@pytest.mark.parametrize(
    "extra",
    ["\n> ``` spine-manifest\n> {}\n> ```\n", "\n-  ~~~~ spine-manifest\n   {}\n   ~~~~\n"],
)
def test_any_spelling_of_a_second_opener_is_counted(extra: str) -> None:
    with pytest.raises(ManifestError, match="found 2"):
        read_manifest(text=render_plan_file(plan=_plan(), made_at="x") + extra)


def test_a_manifest_indented_under_a_list_item_is_refused() -> None:
    text = render_plan_file(plan=_plan(), made_at="x")
    head, _, tail = text.partition("## Manifest\n\n")
    indented = head + "- item\n\n" + "\n".join("  " + line for line in tail.splitlines()) + "\n"
    with pytest.raises(ManifestError, match="must end the plan"):
        read_manifest(text=indented)


@pytest.mark.parametrize(
    "text", ["See ~~~spine-manifest for details.", "See ```spine-manifest too", "[Release]: /checklist"]
)
def test_prose_that_spells_markdown_round_trips_through_the_reader(text: str) -> None:
    payload = json.loads(_answer())
    payload["summary"] = text
    payload["needs_decision"] = [{"question": text, "recommendation": "", "if_wrong": ""}]
    rendered = render_plan_file(plan=parse_plan(payload=json.dumps(payload), facts=_facts()), made_at="x")
    assert len(read_manifest(text=rendered).tasks) == 2
    decision = rendered.split("## Needs your decision\n\n")[1].splitlines()[0]
    assert decision.startswith(("- \\", "- See"))


# ---- review follow-ups, round 5 -------------------------------------------------------------


@pytest.mark.parametrize("html", ["Note <script>", "> <!--", "a <b>bold</b>"])
def test_hand_written_html_before_the_manifest_is_refused(html: str) -> None:
    text = render_plan_file(plan=_plan(), made_at="x").replace("Ship the switch, then move route A.", html)
    with pytest.raises(ManifestError, match="raw HTML"):
        read_manifest(text=text)


def test_a_byte_order_mark_does_not_hide_an_opener() -> None:
    text = "\ufeff````text\n" + render_plan_file(plan=_plan(), made_at="x")
    with pytest.raises(ManifestError, match="fence"):
        read_manifest(text=text)
    assert len(read_manifest(text="\ufeff" + render_plan_file(plan=_plan(), made_at="x")).tasks) == 2


@pytest.mark.parametrize(
    ("project", "milestone"),
    [("relay~~~spine-manifest", "m1"), ("../escape", "m1"), ("relay", "a--b"), ("relay", "m 1")],
)
def test_a_name_that_cannot_name_a_plan_file_is_refused(project: str, milestone: str) -> None:
    from spine.lead.plan_file import UnsafeNameError

    with pytest.raises(UnsafeNameError):
        plan_path(project=project, milestone=milestone)


def test_the_manifest_command_refuses_an_unsafe_name(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["lead", "manifest", "--project", "../x", "--milestone", "m1"]) == 1
    assert "cannot name a plan file" in capsys.readouterr().err


# ---- review follow-ups, final round -----------------------------------------------------------


def test_a_linked_plans_folder_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    approved = elsewhere / "relay--milestone-1.md"
    approved.write_text("---\nstatus: approved\n---\n", encoding="utf-8")
    tasks = tmp_path / "tasks"
    tasks.mkdir()
    (tasks / "lead-plans").symlink_to(elsewhere)
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tasks))
    with pytest.raises(OSError):
        write_plan_file(plan=_plan(), made_at="x")
    assert approved.read_text(encoding="utf-8") == "---\nstatus: approved\n---\n"
    assert sorted(entry.name for entry in elsewhere.iterdir()) == ["relay--milestone-1.md"]


def test_a_linked_plan_file_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tmp_path))
    target = tmp_path / "target.md"
    target.write_text("---\nstatus: draft\n---\n", encoding="utf-8")
    path = plan_path(project=SLUG, milestone="milestone-1")
    path.parent.mkdir()
    path.symlink_to(target)
    with pytest.raises(OSError):
        write_plan_file(plan=_plan(), made_at="x")
    assert target.read_text(encoding="utf-8") == "---\nstatus: draft\n---\n"


def test_a_manifest_nested_too_deep_is_a_manifest_error() -> None:
    # Where the decoder hits its recursion limit depends on the Python build; either way the
    # reader answers with a ManifestError, never a crash.
    depth = 100_000
    text = render_plan_file(plan=_plan(), made_at="x").replace('"order": 1', '"order": ' + "[" * depth + "1" + "]" * depth, 1)
    with pytest.raises(ManifestError):
        read_manifest(text=text)


def test_a_recursion_error_while_decoding_is_a_manifest_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def too_deep(*args: object, **kwargs: object) -> object:
        raise RecursionError("maximum recursion depth exceeded")

    text = render_plan_file(plan=_plan(), made_at="x")
    monkeypatch.setattr("spine.lead.manifest.json.loads", too_deep)
    with pytest.raises(ManifestError, match="not JSON"):
        read_manifest(text=text)


def test_a_plan_file_is_written_for_its_owner_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SPINE_TASKS_DIR", str(tmp_path))
    path = write_plan_file(plan=_plan(), made_at="x")
    assert path.stat().st_mode & 0o777 == 0o600
