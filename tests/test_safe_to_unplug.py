"""The line that says whether the drive could be unplugged, and the question when the window is closed while photos are being read."""
import sys
import time
import traceback

import pytest

from familyphotos import desktop, diag, jobs
from familyphotos import server as srv_mod

from .test_app import env  # noqa: F401  (fixture)
from .test_ui import app_url, page  # noqa: F401  (fixtures)


@pytest.fixture(autouse=True)
def as_before(monkeypatch):
    monkeypatch.setitem(desktop.CLOSING, "ok", False)
    monkeypatch.setitem(desktop.CLOSING, "stops", None)


class Reading:
    class ctl:  # noqa: N801
        paused = False

    def running(self):
        return True


def quiet(monkeypatch):
    monkeypatch.setattr(srv_mod, "LAST_CHANGE", [-1e9])
    monkeypatch.setattr(jobs, "all_status", lambda: [])


def what_is_left(lib):
    """For a failure: everything `drive_saved` looks at, and what the app's threads are doing. A reader that rests while it still
    looks at the catalog shows as fewer pages written than there are."""
    threads = ["".join(traceback.format_stack(f)[-5:]) for f in sys._current_frames().values()]
    return "\n".join([
        f"changes on their way: {jobs._user_actions}, must finish: {srv_mod.must_finish()}, reading photos: {srv_mod.STATE.scanning()}",
        f"checkpoint (busy, pages, written): {tuple(lib.conn().execute('PRAGMA wal_checkpoint(PASSIVE)').fetchone())}",
        f"saving: {diag.holders(exclude_current=False)}", *(t for t in threads if "familyphotos" in t)])


def saved_soon(lib):
    """Something the app began by itself may still be at work, also a moment after everything was saved."""
    until = time.time() + 20
    while not (saved := srv_mod.drive_saved()) and time.time() < until:
        time.sleep(0.1)
    assert saved is True, what_is_left(lib)


def test_saved_only_when_nothing_is_at_work_and_all_is_on_the_drive(app_url, monkeypatch):  # noqa: F811
    quiet(monkeypatch)
    lib = srv_mod.STATE.lib
    lib.conn().execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('x', '1')")
    lib.conn().commit()
    saved_soon(lib)
    _, pages, written = lib.conn().execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
    assert pages == written, what_is_left(lib)   # the second file keeps its pages after they were written through: the same number, not 0
    with jobs.user_action():
        assert srv_mod.drive_saved() is False
    monkeypatch.setattr(srv_mod, "LAST_CHANGE", [-1e9])
    monkeypatch.setattr(jobs, "all_status", lambda: [{"state": "working"}])
    assert srv_mod.drive_saved() is False
    monkeypatch.setattr(jobs, "all_status", lambda: [{"state": "paused"}])
    saved_soon(lib)
    monkeypatch.setattr(srv_mod.STATE, "scan", Reading())
    assert srv_mod.drive_saved() is False and srv_mod.closing_stops() == {"label": "Reading your photos", "goes_on": True}


class Window:
    width, height, x, y = 900, 700, 0, 0

    def __init__(self, answer):
        self.answer, self.asked, self.gone = answer, [], 0

    def evaluate_js(self, js):
        self.asked.append(js)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def destroy(self):
        self.gone += 1


def soon(ok):
    until = time.time() + 5
    while not ok() and time.time() < until:
        time.sleep(0.01)
    assert ok()


def test_the_window_asks_once_and_never_keeps_anybody_in(monkeypatch):
    monkeypatch.setattr(desktop, "_save_geometry", lambda win: None)
    what = {"label": "Reading your photos", "goes_on": True}
    win = Window(True)
    assert desktop._closing(win) is None  # nothing to say
    desktop.CLOSING["stops"] = lambda: None
    assert desktop._closing(win) is None
    desktop.CLOSING["stops"] = lambda: what
    assert desktop._closing(win) is False
    soon(lambda: win.asked)
    assert "Reading your photos" in win.asked[0] and not win.gone
    assert desktop._closing(win) is None  # pressed again: it closes
    for broken in (False, None, RuntimeError("no page")):
        desktop.CLOSING["ok"] = False
        win = Window(broken)
        monkeypatch.setitem(desktop.WINDOW, "w", win)
        assert desktop._closing(win) is False
        soon(lambda: win.gone == 1)


def test_the_line_and_the_question_on_the_page(page, monkeypatch):  # noqa: F811
    quiet(monkeypatch)
    page.evaluate("watchJobs()")
    page.wait_for_selector("#saved-line:has-text('All changes saved')", timeout=20000)
    # while a task is at work the bar takes its place and says so
    page.evaluate("() => { WORK.job = { label: 'Finding Duplicates', done: 1, total: 4, state: 'working' }; renderWorkbar(); }")
    assert page.is_hidden("#saved-line") and page.inner_text("#workbar .wb-verb") == "Saving…"
    monkeypatch.setitem(desktop.CLOSING, "ok", True)
    assert page.evaluate("askToClose({ label: 'Reading your photos', goes_on: true })") is True
    assert "goes on the next time you open this drive" in page.inner_text(".close-ask")
    page.click(".modal button:text-is('Keep it open')")
    soon(lambda: desktop.CLOSING["ok"] is False)
    closed = []
    monkeypatch.setattr(desktop, "close_window", lambda: closed.append(1))
    page.evaluate("askToClose({ label: 'Reading your photos', goes_on: true })")
    page.click(".modal button:text-is('Close anyway')")
    soon(lambda: closed)
    assert not page.errors
