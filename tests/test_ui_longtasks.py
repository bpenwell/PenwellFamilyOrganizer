"""Browser test for Manage › Long tasks (longtasks.js)."""
import os
import threading

import pytest

from familyphotos import faces, jobs, longtasks, transcribe
from familyphotos import server as srv

from .test_app import env  # noqa: F401  (fixture)
from .manage_boxes import open_tool
from .test_speech_offer import HOUR, tape
from .test_longtasks import _pretend, own_data, speech_works  # noqa: F401  (fixtures)
from .test_ui import app_url, page  # noqa: F401  (fixtures)


def shot(pg, name):
    folder = os.environ.get("LONGTASKS_SHOTS")
    if folder:
        pg.wait_for_timeout(500)
        pg.screenshot(path=os.path.join(folder, name + ".png"), full_page=True)


@pytest.fixture()
def paused_faces(app_url, monkeypatch):  # noqa: F811
    """Faces were paused, and the app was started again since."""
    monkeypatch.setattr(faces, "support", lambda: {"ok": True, "models_ready": True})
    monkeypatch.setattr(faces.FaceJob, "_run", _pretend)
    lib = srv.STATE.lib
    for i in range(3):
        tape(lib, f"Tape {i}.avi", 2 * HOUR)
    faces.answer(lib, True)
    lib.meta_set("faces_state", "paused")
    vid = srv.STATE.drive["volume_id"]
    srv.close_library()
    srv.open_library(vid)
    yield
    if srv.STATE.faces:
        srv.STATE.faces.ctl.halt()


def test_a_paused_task_is_found_after_a_restart_and_goes_on(paused_faces, page, speech_works):  # noqa: F811
    page.wait_for_selector("#workbar.on:has-text('Paused: Finding Family and Friends')")
    page.click("#tabs button[data-tab=manage]")
    page.wait_for_selector(".lt-note:has-text('1 task paused')")
    shot(page, "manage")
    page.click("#tabs button[data-tab=manage]")
    open_tool(page, "longtasks")
    row = page.wait_for_selector(".lt-pick[data-task=faces]")
    assert "Paused" in page.inner_text(".lt-list:has([data-task=faces]) h3") and "left" in row.inner_text()
    assert page.is_checked("[data-task=faces] input"), "what was paused comes ticked"
    assert page.inner_text(".lt-go") == "Resume 1 task"
    assert not page.is_checked("[data-task=transcribe] input")
    assert "6 h of video" in page.inner_text("[data-task=transcribe]") and " to " in page.inner_text("[data-task=transcribe] .lt-time")
    page.click(".lt-pick[data-task=transcribe]")
    assert page.inner_text(".lt-go") == "Start 2 tasks" and "in all" in page.inner_text(".lt-sum")
    shot(page, "page")
    todo = page.inner_text(".lt-list:has([data-task=clone])")
    assert "To Do" in todo and "Video Transcription" in todo and "Copying Drive" in todo and "Checking Second Copy" in todo, "one list for all of them"
    assert page.locator(".lt-list:has([data-task=clone]) h3").count() == 2  # Paused, To Do
    assert not page.locator("[data-task=clone] input").count(), "it asks for a drive first, so Start can't begin it"
    page.click(".lt-pick[data-task=transcribe]")
    page.click(".lt-go")
    page.wait_for_function("!document.querySelector('.lt-pick[data-task=faces]')")
    assert srv.STATE.transcribe is None
    assert not page.errors, page.errors


def test_tick_all_leaves_out_what_costs_money(page, monkeypatch, speech_works):  # noqa: F811
    real = longtasks.overview

    def two(*a):
        out = real(*a)
        extra = longtasks._row("aitags", "AI Tags", None, 40, "events", (300, 900), costs=True)
        out["tasks"] = [t for t in out["tasks"] if t["key"] != "aitags"] + [extra]
        return out

    monkeypatch.setattr(longtasks, "overview", two)
    page.click("#tabs button[data-tab=manage]")
    open_tool(page, "longtasks")
    page.wait_for_selector("[data-task=aitags]")
    assert "Your AI account pays for it" in page.inner_text("[data-task=aitags]")
    page.click(".lt-all")
    assert page.inner_text(".lt-all") == "Untick all"
    assert not page.is_checked("[data-task=aitags] input") and page.is_checked("[data-task=tones] input")
    page.set_viewport_size({"width": 390, "height": 844})
    shot(page, "phone")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not page.errors, page.errors


def test_a_task_that_asks_first_opens_its_page(page):  # noqa: F811
    page.click("#tabs button[data-tab=manage]")
    open_tool(page, "longtasks")
    page.click("[data-task=clone] button:has-text('Choose drive')")
    page.wait_for_function("S.tool === 'clone'")
    assert not page.errors, page.errors


def test_a_task_at_work_is_in_progress(page):  # noqa: F811
    ctl = jobs.register(jobs.Job("samefolders", "Comparing Folders", stop=threading.Event()))
    ctl.total, ctl.done = 100, 40
    try:
        page.click("#tabs button[data-tab=manage]")
        open_tool(page, "longtasks")
        page.wait_for_selector(".lt-live h3:text-is('In Progress')")
        shot(page, "in-progress")
        assert "Comparing Folders" in page.inner_text(".lt-live")
    finally:
        ctl.finish()


def test_how_a_time_reads(page):  # noqa: F811
    say = lambda a, b: page.evaluate("([a, b]) => taskTime(a, b)", [a, b])  # noqa: E731
    assert say(20, 20) == "less than a minute"
    assert say(1800, 1800) == "about 30 min"
    assert say(108000, 108000) == "about 30 h"
    assert say(7200, 21600) == "2 to 6 h"
    assert say(2400, 7200) == "40 min to 2 h"
    assert say(10, 300) == "up to 5 min"
    assert say(100 * 3600, 200 * 3600) == "4 to 8 days"


def test_activity_leads_to_the_list(page):  # noqa: F811
    page.evaluate("openJobs()")
    page.click(".modal button:text-is('See all tasks')")
    page.wait_for_selector(".lt-bar")
    assert "tool=longtasks" in page.url and page.locator(".modal").count() == 0


def test_long_tasks_has_its_own_box_and_a_row_where_its_finds_end_up(page):  # noqa: F811
    page.click("#tabs button[data-tab=manage]")
    page.wait_for_selector(".box-card[data-box=tasks] .st-line:has-text('ready to start')")
    shot(page, "hub")
    page.click(".box-card[data-box=tasks]")
    page.wait_for_selector(".lt-bar")
    page.click(".back:text-is('Manage')")
    for box in ("clean", "checklist"):
        page.click(f".box-card[data-box={box}]")
        row = page.wait_for_selector(".box-row[data-tool=tasksrow]:has-text('ready to start')")
        shot(page, box)
        assert "tasksrow" == page.locator(".box-list > button").last.get_attribute("data-tool")
        row.click()
        page.wait_for_selector(".lt-bar")
        page.click(".back:text-is('Manage')")
    assert not page.errors, page.errors


def test_every_count_is_on_a_line_of_its_own(page):  # noqa: F811
    page.click("#tabs button[data-tab=manage]")
    page.wait_for_selector(".box-card[data-box=clean] .st-line")
    page.evaluate("""() => {
      Object.assign(manageSummary, { screenshots: 1240, dupes: 6, dupes_tiers: { exact: 1, same: 2, similar: 3 }, blurry: 12, faces_off: false, faces_groups: 4, faces_guesses: 9 });
      S.lib.stats.review = 7; clearTimeout(followTimer);
      document.querySelector('.box-cards').replaceWith(boxCards(manageSummary));
    }""")
    lines = lambda box: page.locator(f"[data-box={box}] .st-line").all_inner_texts()  # noqa: E731
    assert lines("clean")[:3] == ["1,240 screenshots", "6 extra photos", "12 blurry"]
    assert lines("people") == ["4 groups to name", "7 tags to check"]
    tops = page.locator("[data-box=clean] .st-line").evaluate_all("ls => ls.map(l => l.getBoundingClientRect().top)")
    assert tops == sorted(set(tops))
    shot(page, "lines")
    assert not page.errors, page.errors
