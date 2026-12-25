"""A scan that was cut short (the app was closed) goes on the next time the drive opens, and the page says how far it is."""
import json
import os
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
    assert scanner.unfinished(lib) is None and call(url, "/api/facets")["reading"] is None
    assert "carrying_on" not in _reopen(url)


def test_a_scan_somebody_stopped_waits_until_asked(opened, monkeypatch):
    url, lib = opened
    everything = _start_over(lib)
    _cut_short(lib, monkeypatch, by_hand=True)
    assert "carrying_on" not in _reopen(url)
    assert call(url, "/api/facets")["reading"] == {"state": "stopped"}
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


def test_the_side_list_says_that_photos_are_still_being_read(page, monkeypatch):  # noqa: F811
    assert page.locator("#reading-note").count() == 0
    with monkeypatch.context() as m:
        m.setattr(srv_mod, "_still_reading", lambda lib: {"state": "reading", "done": 1200, "found": 140000, "paused": False})
        page.reload()
        page.wait_for_selector("#reading-note")
        assert page.inner_text("#reading-note") == "Still reading your photos: 1,200 of 140,000. The years below aren't complete yet."
        if os.environ.get("SHOT"):
            page.screenshot(path=os.environ["SHOT"])
    lib = srv_mod.STATE.lib  # noqa: F811
    lib.meta_set("scan_unfinished", json.dumps({"folders": [""], "documents": True, "stopped": True}))
    page.reload()
    page.click("#reading-note >> text=Read the rest")
    _until(lambda: srv_mod.STATE.scan and srv_mod.STATE.scan.state == "done")
    page.reload()
    settle(page)
    assert page.locator("#reading-note").count() == 0 and not page.errors
