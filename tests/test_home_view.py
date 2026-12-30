"""The Home view: a page part drawn from the board the page already reads."""

from __future__ import annotations

from spine.serve.page import render_page
from spine.serve.page_home import HOME_VIEW
from spine.serve.page_parts import PARTS


def test_home_is_a_part_whose_rail_entry_comes_before_the_task_filters() -> None:
    assert HOME_VIEW in PARTS and HOME_VIEW.nav_first
    page = render_page()
    assert page.index('data-show="home"') < page.index("All open")
    assert 'id="view-home"' in page


def test_home_is_redrawn_whenever_the_board_is_read_again() -> None:
    page = render_page()
    load_tasks = page[page.index("async function loadTasks") :]
    load_tasks = load_tasks[: load_tasks.index("\n}\n")]
    assert "pageHooks.redraw.forEach(f=>f())" in load_tasks
    assert "if(shownView==='home')renderHome()" in page


def test_home_shows_briefs_with_their_answers_and_running_tasks_with_receipts() -> None:
    page = render_page()
    assert "briefs.forEach(b=>item.append(taskBrief(t,b)))" in page
    assert "receiptLine(t)" in page
    assert "boardData.projects" in page and "doneRows().length" in page


def test_home_opens_first_when_no_view_was_saved() -> None:
    assert "showView(document.getElementById('view-home')?'home':'tasks','all')" in render_page()


def test_an_answer_box_keeps_its_focus_across_a_redraw() -> None:
    page = render_page()
    assert "form.dataset.briefFor=t.id+' '+b.id" in page
    assert "'#view-home [data-brief-for=\"'" in page
    assert "textContent=''" not in page


def test_home_says_when_the_board_could_not_be_read() -> None:
    page = render_page()
    assert "function boardFailed(host,message)" in page
    assert "if(!tasksShown||boardError){" in page
    assert "boardError||'Reading the board…'" in page


def test_a_long_home_section_opens_in_place() -> None:
    page = render_page()
    assert "homeExpanded.add(title);renderHome()" in page
    assert "showView('tasks',filter)" not in page


def test_a_brief_on_home_wraps() -> None:
    assert "#view-home .brief pre{" in render_page()
    assert "white-space:pre-wrap;overflow-wrap:anywhere}" in render_page()
