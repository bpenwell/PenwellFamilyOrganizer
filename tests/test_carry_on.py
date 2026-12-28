"""A scan that was cut short (the app was closed) goes on the next time the drive opens, and the page says how far it is."""
import json
import os
import threading
import time

import pytest

from familyphotos import drives, scanner
from familyphotos import server as srv_mod

from .test_app import call as _call, env, lib, server  # noqa: F401
from .test_ui import app_url, page, settle  # noqa: F401


def call(url, path, body=None):
    status, text, _ = _call(url, path, body)
    assert status == 200, text
    return json.loads(text)


def _until(ok, seconds=30):
    end = time.time() + seconds
    while time.time() < end:
        if ok():
            return
        time.sleep(0.05)
    raise AssertionError("it never happened")


def _reopen(url):
    vid = srv_mod.STATE.drive["volume_id"]
    call(url, "/api/close", {})
    return call(url, "/api/open", {"volume_id": vid})


def _cut_short(lib, monkeypatch, after=6, by_hand=False):  # noqa: F811
    """A scan of everything that ends after a few photos, the way closing the app (or Stop) ends it."""
    real = scanner.ScanJob._save

    def save(self, *a):
        pid = real(self, *a)
        if self.done >= after - 1:
            self.by_hand = by_hand
            self.cancel()
        return pid

    with monkeypatch.context() as m:
        m.setattr(scanner.ScanJob, "_save", save)
        job = scanner.ScanJob(lib)
        job.carry_on = True
        job.start()._thread.join(60)
    assert job.state == "cancelled"


@pytest.fixture()
def opened(server):  # noqa: F811
    url = server
    vid = drives.list_drives()[0]["volume_id"]
    call(url, "/api/scan", {"volume_id": vid})
    _until(lambda: srv_mod.STATE.scan.state == "done")
    yield url, srv_mod.STATE.lib


def _start_over(lib):  # noqa: F811
    c = lib.conn()
    n = c.execute("SELECT COUNT(*) FROM photos").fetchone()[0]
    c.execute("DELETE FROM photos")
    c.execute("DELETE FROM meta WHERE key IN ('last_scan', 'scan_unfinished')")
    c.commit()
    return n


@pytest.mark.parametrize("older_version", [False, True])
def test_a_scan_cut_short_goes_on_when_the_drive_opens(opened, monkeypatch, older_version):
    url, lib = opened
    everything = _start_over(lib)
    _cut_short(lib, monkeypatch)
    assert 0 < lib.conn().execute("SELECT COUNT(*) FROM photos").fetchone()[0] < everything
    if older_version:  # it wrote nothing down
        lib.meta_set("scan_unfinished", "")
    r = _reopen(url)
    assert r["carrying_on"] and "scanning" not in r  # the photos stay on screen meanwhile
    _until(lambda: srv_mod.STATE.scan.state == "done")
    lib = srv_mod.STATE.lib
    assert lib.conn().execute("SELECT COUNT(*) FROM photos").fetchone()[0] == everything
    assert scanner.unfinished(lib) is None and call(url, "/api/facets")["unread"] is False
    assert "carrying_on" not in _reopen(url)


def test_a_scan_somebody_stopped_waits_until_asked(opened, monkeypatch):
    url, lib = opened
    everything = _start_over(lib)
    _cut_short(lib, monkeypatch, by_hand=True)
    assert "carrying_on" not in _reopen(url)
    assert call(url, "/api/facets")["unread"] is True
    assert call(url, "/api/scan/carry-on", {})["started"]
    _until(lambda: srv_mod.STATE.scan.state == "done")
    assert srv_mod.STATE.lib.conn().execute("SELECT COUNT(*) FROM photos").fetchone()[0] == everything


def test_a_scan_of_one_folder_doesnt_forget_the_rest(lib, monkeypatch):  # noqa: F811
    _start_over(lib)
    _cut_short(lib, monkeypatch)
    job = scanner.ScanJob(lib, ["Pictures"])
    job.carry_on = True
    job.start()._thread.join(60)
    assert job.state == "done" and scanner.unfinished(lib)["folders"] == [""]


def test_folders_left_out_since_dont_come_back(lib):  # noqa: F811
    lib.meta_set("scan_unfinished", json.dumps({"folders": ["", "Pictures/Maine", "Work"], "stopped": False}))
    scanner.pick_folders(lib, ["Pictures"], [])
    assert scanner.unfinished(lib)["folders"] == ["Pictures", "Pictures/Maine"]
    lib.meta_set("scan_unfinished", json.dumps({"folders": ["Work"], "stopped": False}))
    assert scanner.unfinished(lib) is None


def test_the_page_says_how_far_it_is_and_reads_the_rest_when_asked(page, monkeypatch):  # noqa: F811
    lib = srv_mod.STATE.lib  # noqa: F811
    assert page.locator("#unread-note").count() == 0
    lib.meta_set("scan_unfinished", json.dumps({"folders": [""], "stopped": True}))
    page.reload()
    go, walk = threading.Event(), scanner.ScanJob._walk

    def slow(self, *a):
        assert go.wait(60)
        yield from walk(self, *a)
    monkeypatch.setattr(scanner.ScanJob, "_walk", slow)
    try:
        page.click("#unread-note >> text=Read the rest")
        page.wait_for_selector("#workbar.on:has-text('Looking for photos')")
        settle(page)
        assert page.locator("#unread-note").count() == 0
    finally:
        go.set()
    _until(lambda: srv_mod.STATE.scan.state == "done")
    page.reload()
    settle(page)
    assert page.locator("#unread-note").count() == 0 and not page.errors


def test_opening_a_drive_that_was_cut_short_shows_the_bar(page, monkeypatch):  # noqa: F811
    lib = srv_mod.STATE.lib  # noqa: F811
    lib.meta_set("scan_unfinished", json.dumps({"folders": [""], "stopped": False}))
    srv_mod.close_library()
    go, walk = threading.Event(), scanner.ScanJob._walk

    def slow(self, *a):
        assert go.wait(60)
        yield from walk(self, *a)
    page.goto(page.url.split("#")[0])
    page.wait_for_selector(".drive.lib")
    monkeypatch.setattr(scanner.ScanJob, "_walk", slow)
    try:
        page.click(".drive.lib button.primary")
        page.wait_for_selector("#workbar.on:has-text('Looking for photos')")
        assert "reading the rest of your photos" in page.inner_text("body")
        if os.environ.get("SHOT"):
            page.screenshot(path=os.environ["SHOT"])
    finally:
        go.set()
    _until(lambda: srv_mod.STATE.scan.state == "done")
    assert not page.errors
