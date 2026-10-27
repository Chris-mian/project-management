"""Dated todos: reading a due date, bucketing by day, and the dashboard routes."""

from __future__ import annotations

from pathlib import Path

import pytest

from spine.constants import (
    SPINE_HOME_ENV_VAR,
    TODO_CALENDAR_DAYS,
    TODO_MAX_STORED,
    TODO_MAX_TITLE_CHARS,
    TODO_UPCOMING_HORIZON_DAYS,
)
from spine.serve.api import (
    ERROR_FIELD,
    GROUPS_FIELD,
    OK_FIELD,
    PROJECT_COUNTS_FIELD,
    todo_add_payload,
    todo_defer_payload,
    todo_state_payload,
    todos_payload,
)
from spine.todo.dates import UnparseableDueDateError, day_label, parse_due, shift_days
from spine.todo.model import Todo, TodoBucket
from spine.todo.store import TodoStore
from spine.todo.view import build_day_view, open_counts_by_project

TODAY = "2026-09-17"
TOMORROW = "2026-09-18"
YESTERDAY = "2026-09-16"
FAR_OFF = "2026-12-01"
PROJECT_SLUG = "rbac"


@pytest.fixture(autouse=True)
def isolated_spine_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(SPINE_HOME_ENV_VAR, str(tmp_path))


@pytest.fixture
def store() -> TodoStore:
    return TodoStore()


def _todo(*, due: str | None, completed_at: str | None = None) -> Todo:
    return Todo(
        todo_id="1",
        title="a thing",
        due=due,
        project_slug=None,
        created_at=f"{TODAY}T00:00:00+00:00",
        completed_at=completed_at,
    )


class TestParseDue:
    def test_reads_an_iso_date(self) -> None:
        assert parse_due(text="2026-09-25", today=TODAY) == "2026-09-25"

    @pytest.mark.parametrize(
        ("text", "expected"),
        [("today", TODAY), ("tonight", TODAY), ("tomorrow", TOMORROW), ("yesterday", YESTERDAY)],
    )
    def test_reads_relative_words(self, text: str, expected: str) -> None:
        assert parse_due(text=text, today=TODAY) == expected

    def test_reads_a_weekday_as_the_next_one(self) -> None:
        assert parse_due(text="fri", today=TODAY) == "2026-09-18"

    def test_a_weekday_that_is_today_means_next_week(self) -> None:
        assert parse_due(text="thu", today=TODAY) == "2026-09-24"

    def test_reads_a_short_date(self) -> None:
        assert parse_due(text="9/25", today=TODAY) == "2026-09-25"

    def test_a_short_date_already_past_rolls_to_next_year(self) -> None:
        assert parse_due(text="1/5", today=TODAY) == "2027-01-05"

    def test_an_impossible_short_date_is_not_a_date(self) -> None:
        with pytest.raises(UnparseableDueDateError):
            parse_due(text="2/31", today=TODAY)

    @pytest.mark.parametrize("text", ["", "   ", "none", "someday", "later", "-"])
    def test_undated_words_mean_no_due_date(self, text: str) -> None:
        assert parse_due(text=text, today=TODAY) is None

    def test_unreadable_text_raises_rather_than_going_undated(self) -> None:
        with pytest.raises(UnparseableDueDateError):
            parse_due(text="next lunar cycle", today=TODAY)

    def test_is_case_insensitive(self) -> None:
        assert parse_due(text="Tomorrow", today=TODAY) == TOMORROW


class TestDayLabel:
    def test_names_today_and_tomorrow(self) -> None:
        assert day_label(due=TODAY, today=TODAY) == "Today"
        assert day_label(due=TOMORROW, today=TODAY) == "Tomorrow"

    def test_spells_out_any_other_day(self) -> None:
        assert day_label(due="2026-09-25", today=TODAY) == "Fri 25 Sep"


class TestBucket:
    @pytest.mark.parametrize(
        ("due", "expected"),
        [
            (YESTERDAY, TodoBucket.OVERDUE),
            (TODAY, TodoBucket.TODAY),
            (TOMORROW, TodoBucket.UPCOMING),
            (FAR_OFF, TodoBucket.LATER),
            (None, TodoBucket.SOMEDAY),
        ],
    )
    def test_sorts_by_how_far_off_the_due_date_is(
        self, due: str | None, expected: TodoBucket
    ) -> None:
        assert _todo(due=due).bucket(today=TODAY) == expected

    def test_a_dated_todo_past_the_horizon_is_not_undated(self) -> None:
        """A date beyond the week must not collapse into the undated bucket."""
        beyond = shift_days(start=TODAY, days=TODO_UPCOMING_HORIZON_DAYS + 1)
        assert _todo(due=beyond).bucket(today=TODAY) == TodoBucket.LATER

    def test_the_last_day_of_the_horizon_is_still_upcoming(self) -> None:
        edge = shift_days(start=TODAY, days=TODO_UPCOMING_HORIZON_DAYS)
        assert _todo(due=edge).bucket(today=TODAY) == TodoBucket.UPCOMING

    def test_completion_outranks_the_due_date(self) -> None:
        done = _todo(due=YESTERDAY, completed_at=f"{TODAY}T01:00:00+00:00")
        assert done.bucket(today=TODAY) == TodoBucket.DONE


class TestStore:
    def test_adds_and_reads_back(self, store: TodoStore) -> None:
        added = store.add(title="write the doc", due=TODAY, project_slug=PROJECT_SLUG)
        assert store.get(todo_id=added.todo_id) == added

    def test_orders_dated_before_undated(self, store: TodoStore) -> None:
        store.add(title="whenever", due=None)
        store.add(title="soon", due=TODAY)
        assert [todo.title for todo in store.open_todos()] == ["soon", "whenever"]

    def test_completing_removes_it_from_open(self, store: TodoStore) -> None:
        added = store.add(title="ship it", due=TODAY)
        assert store.complete(todo_id=added.todo_id) is True
        assert store.open_todos() == ()

    def test_reopening_brings_it_back(self, store: TodoStore) -> None:
        added = store.add(title="ship it", due=TODAY)
        store.complete(todo_id=added.todo_id)
        assert store.reopen(todo_id=added.todo_id) is True
        assert len(store.open_todos()) == 1

    def test_dropping_removes_it_without_completing_it(self, store: TodoStore) -> None:
        added = store.add(title="never mind", due=TODAY)
        assert store.drop(todo_id=added.todo_id) is True
        assert store.open_todos() == ()
        assert store.completed_on(day=TODAY) == ()

    def test_deferring_moves_the_due_date(self, store: TodoStore) -> None:
        added = store.add(title="later", due=TODAY)
        assert store.defer(todo_id=added.todo_id, due=FAR_OFF) is True
        assert store.get(todo_id=added.todo_id).due == FAR_OFF

    def test_deferring_to_no_date_is_allowed(self, store: TodoStore) -> None:
        added = store.add(title="unschedule me", due=TODAY)
        store.defer(todo_id=added.todo_id, due=None)
        assert store.get(todo_id=added.todo_id).due is None

    def test_filters_by_project(self, store: TodoStore) -> None:
        store.add(title="mine", due=TODAY, project_slug=PROJECT_SLUG)
        store.add(title="unfiled", due=TODAY)
        found = store.open_todos(project_slug=PROJECT_SLUG)
        assert [todo.title for todo in found] == ["mine"]

    def test_unknown_ids_change_nothing(self, store: TodoStore) -> None:
        assert store.complete(todo_id="404") is False
        assert store.reopen(todo_id="404") is False
        assert store.drop(todo_id="404") is False
        assert store.defer(todo_id="404", due=TODAY) is False

    def test_completed_today_is_reported_in_local_time(self, store: TodoStore) -> None:
        from spine.todo.dates import local_day_of, today_iso

        added = store.add(title="done just now", due=TODAY)
        store.complete(todo_id=added.todo_id)
        stored = store.get(todo_id=added.todo_id)
        local_day = local_day_of(timestamp=stored.completed_at)
        assert local_day == today_iso()
        assert [todo.title for todo in store.completed_on(day=local_day)] == ["done just now"]


class TestDayView:
    def test_leads_with_overdue_and_ends_with_done(self, store: TodoStore) -> None:
        view = build_day_view(store=store, today=TODAY)
        assert view.groups[0].key == TodoBucket.OVERDUE
        assert view.groups[-1].key == TodoBucket.DONE

    def test_has_a_group_for_every_day_in_the_horizon(self, store: TodoStore) -> None:
        view = build_day_view(store=store, today=TODAY)
        dated = [group.day for group in view.groups if group.day is not None]
        assert dated[0] == TODAY
        assert len(dated) == TODO_UPCOMING_HORIZON_DAYS + 1

    def test_keeps_empty_days_so_a_clear_day_still_shows(self, store: TodoStore) -> None:
        store.add(title="only today", due=TODAY)
        view = build_day_view(store=store, today=TODAY)
        tomorrow_group = next(group for group in view.groups if group.day == TOMORROW)
        assert tomorrow_group.todos == ()
        assert tomorrow_group.show_when_empty is True

    def test_a_distant_empty_day_is_not_worth_a_heading(self, store: TodoStore) -> None:
        distant = shift_days(start=TODAY, days=TODO_CALENDAR_DAYS + 1)
        view = build_day_view(store=store, today=TODAY)
        group = next(group for group in view.groups if group.day == distant)
        assert group.show_when_empty is False

    def test_overdue_keeps_its_heading_even_when_clear(self, store: TodoStore) -> None:
        view = build_day_view(store=store, today=TODAY)
        assert view.groups[0].show_when_empty is True

    def test_a_deadline_two_weeks_out_still_gets_its_own_day(self, store: TodoStore) -> None:
        """A date inside the horizon must land on a dated group, not in Later."""
        store.add(title="access refactor", due="2026-09-25")
        view = build_day_view(store=store, today=TODAY)
        by_day = {group.day: [todo.title for todo in group.todos] for group in view.groups}
        assert by_day["2026-09-25"] == ["access refactor"]

    def test_files_each_todo_under_its_own_day(self, store: TodoStore) -> None:
        store.add(title="today thing", due=TODAY)
        store.add(title="tomorrow thing", due=TOMORROW)
        view = build_day_view(store=store, today=TODAY)
        by_day = {group.day: [todo.title for todo in group.todos] for group in view.groups}
        assert by_day[TODAY] == ["today thing"]
        assert by_day[TOMORROW] == ["tomorrow thing"]

    def test_a_far_off_date_lands_in_later_not_no_date(self, store: TodoStore) -> None:
        store.add(title="system design questions", due=FAR_OFF)
        view = build_day_view(store=store, today=TODAY)
        groups = {group.key: [todo.title for todo in group.todos] for group in view.groups}
        assert groups[TodoBucket.LATER] == ["system design questions"]
        assert groups[TodoBucket.SOMEDAY] == []

    def test_counts_what_needs_attention(self, store: TodoStore) -> None:
        store.add(title="late", due=YESTERDAY)
        store.add(title="now", due=TODAY)
        store.add(title="whenever", due=None)
        view = build_day_view(store=store, today=TODAY)
        assert (view.overdue_count, view.due_today_count, view.attention_count) == (1, 1, 2)

    def test_counts_open_todos_per_project(self, store: TodoStore) -> None:
        store.add(title="one", due=TODAY, project_slug=PROJECT_SLUG)
        store.add(title="two", due=TODAY, project_slug=PROJECT_SLUG)
        store.add(title="unfiled", due=TODAY)
        assert open_counts_by_project(store=store) == {PROJECT_SLUG: 2}

    def test_a_completed_todo_leaves_the_day_but_shows_as_done(self, store: TodoStore) -> None:
        from spine.todo.dates import today_iso

        added = store.add(title="shipped", due=today_iso())
        store.complete(todo_id=added.todo_id)
        view = build_day_view(store=store)
        groups = {group.key: [todo.title for todo in group.todos] for group in view.groups}
        assert groups[TodoBucket.DONE] == ["shipped"]
        assert view.due_today_count == 0


class TestPayloads:
    def test_the_day_view_payload_carries_groups_and_project_counts(self) -> None:
        payload = todos_payload()
        assert GROUPS_FIELD in payload
        assert PROJECT_COUNTS_FIELD in payload
        assert ERROR_FIELD not in payload

    def test_adding_reads_the_due_date_a_human_typed(self) -> None:
        payload = todo_add_payload(title="legal review", due="today", project_slug="")
        assert payload[OK_FIELD] is True
        assert payload["todo"]["due"] is not None

    def test_adding_rejects_an_empty_title(self) -> None:
        assert ERROR_FIELD in todo_add_payload(title="   ", due="today", project_slug="")

    def test_adding_rejects_an_unreadable_due_date(self) -> None:
        payload = todo_add_payload(title="x", due="whenever-ish", project_slug="")
        assert ERROR_FIELD in payload

    def test_adding_with_no_due_date_is_allowed(self) -> None:
        payload = todo_add_payload(title="vague", due="", project_slug="")
        assert payload[OK_FIELD] is True
        assert payload["todo"]["due"] is None

    def test_state_changes_complete_and_reopen(self) -> None:
        added = todo_add_payload(title="ship", due="today", project_slug="")
        todo_id = added["todo"]["todo_id"]
        assert todo_state_payload(todo_id=todo_id, action="done")[OK_FIELD] is True
        assert todo_state_payload(todo_id=todo_id, action="reopen")[OK_FIELD] is True

    def test_state_rejects_an_unknown_action(self) -> None:
        added = todo_add_payload(title="ship", due="today", project_slug="")
        payload = todo_state_payload(todo_id=added["todo"]["todo_id"], action="incinerate")
        assert ERROR_FIELD in payload

    def test_state_rejects_an_unknown_todo(self) -> None:
        assert ERROR_FIELD in todo_state_payload(todo_id="404", action="done")

    def test_state_rejects_an_empty_todo_id(self) -> None:
        assert ERROR_FIELD in todo_state_payload(todo_id="", action="done")

    def test_deferring_moves_the_day(self) -> None:
        added = todo_add_payload(title="slip", due="today", project_slug="")
        payload = todo_defer_payload(todo_id=added["todo"]["todo_id"], due="2026-12-01")
        assert payload["due"] == FAR_OFF

    def test_deferring_rejects_an_unreadable_due_date(self) -> None:
        added = todo_add_payload(title="slip", due="today", project_slug="")
        payload = todo_defer_payload(todo_id=added["todo"]["todo_id"], due="soonish")
        assert ERROR_FIELD in payload

    def test_deferring_rejects_an_unknown_todo(self) -> None:
        assert ERROR_FIELD in todo_defer_payload(todo_id="404", due="today")

    def test_a_title_from_the_dashboard_is_capped(self) -> None:
        """The CLI caps titles; the HTTP route has to cap them too."""
        payload = todo_add_payload(title="x" * (TODO_MAX_TITLE_CHARS * 2), due="", project_slug="")
        assert len(payload["todo"]["title"]) == TODO_MAX_TITLE_CHARS


class TestRowCap:
    def test_todays_completions_survive_the_row_cap(self, store: TodoStore) -> None:
        """Completed rows are read newest-first, so the cap cannot hide today's."""
        from spine.todo.dates import local_day_of

        for index in range(TODO_MAX_STORED + 5):
            added = store.add(title=f"done {index}", due=None)
            store.complete(todo_id=added.todo_id)
        last = store.add(title="done last", due=None)
        store.complete(todo_id=last.todo_id)
        stored = store.get(todo_id=last.todo_id)
        titles = [
            todo.title
            for todo in store.completed_on(day=local_day_of(timestamp=stored.completed_at))
        ]
        assert "done last" in titles


class TestPriority:
    def test_a_new_todo_defaults_to_p2(self, store: TodoStore) -> None:
        assert store.add(title="x", due=None).priority == "P2"

    def test_priority_round_trips_through_the_store(self, store: TodoStore) -> None:
        added = store.add(title="x", due=None, priority="P0")
        assert store.get(todo_id=added.todo_id).priority == "P0"

    def test_prioritize_changes_one_todo(self, store: TodoStore) -> None:
        added = store.add(title="x", due=None)
        assert store.prioritize(todo_id=added.todo_id, priority="P1")
        assert store.get(todo_id=added.todo_id).priority == "P1"

    def test_prioritize_rejects_an_unknown_todo(self, store: TodoStore) -> None:
        assert not store.prioritize(todo_id="404", priority="P1")

    def test_a_store_from_before_priorities_is_upgraded_in_place(self, tmp_path: Path) -> None:
        import sqlite3

        legacy = tmp_path / "legacy.sqlite3"
        with sqlite3.connect(legacy) as connection:
            connection.execute(
                "CREATE TABLE todos (todo_id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,"
                " due TEXT, project_slug TEXT, created_at TEXT NOT NULL, completed_at TEXT,"
                " dropped_at TEXT)"
            )
            connection.execute(
                "INSERT INTO todos (title, created_at) VALUES ('old', '2026-09-01T00:00:00Z')"
            )
        upgraded = TodoStore(db_path=legacy)
        (old,) = upgraded.open_todos()
        assert old.priority == "P2"
        assert upgraded.prioritize(todo_id=old.todo_id, priority="P0")

    @pytest.mark.parametrize(
        ("typed", "expected"), [("p0", "P0"), ("1", "P1"), ("", "P2"), (" P3 ", "P3")]
    )
    def test_parse_priority_reads_what_a_human_types(self, typed: str, expected: str) -> None:
        from spine.todo.model import parse_priority

        assert parse_priority(text=typed) == expected

    def test_parse_priority_rejects_anything_else(self) -> None:
        from spine.todo.model import UnknownPriorityError, parse_priority

        with pytest.raises(UnknownPriorityError):
            parse_priority(text="urgent")

    def test_the_dashboard_payload_lists_open_todos_with_priority(self) -> None:
        todo_add_payload(title="ship it", due="", project_slug="", priority="P0")
        payload = todos_payload()
        assert payload["priorities"] == ["P0", "P1", "P2", "P3"]
        assert [(t["title"], t["priority"]) for t in payload["open_todos"]] == [("ship it", "P0")]

    def test_adding_with_a_bad_priority_is_an_error(self) -> None:
        payload = todo_add_payload(title="x", due="", project_slug="", priority="P9")
        assert ERROR_FIELD in payload

    def test_the_priority_payload_changes_a_todo(self) -> None:
        from spine.serve.api import todo_priority_payload

        added = todo_add_payload(title="x", due="", project_slug="")
        todo_id = added["todo"]["todo_id"]
        assert todo_priority_payload(todo_id=todo_id, priority="P1")[OK_FIELD] is True
        assert todos_payload()["open_todos"][0]["priority"] == "P1"
        assert ERROR_FIELD in todo_priority_payload(todo_id="404", priority="P1")
