"""An update never leaves something half done: what the new version goes on with is just stopped, and it waits for the rest."""
import json
import os
import threading
import time

import pytest

from familyphotos import ai_tags, dupes, jobs, updater
from familyphotos import server as srv_mod

from .test_ai_tags import FakeAnthropic, use_own_key
from .test_app import env, server  # noqa: F401
from .test_carry_on import _until, call, opened  # noqa: F401
from .test_ui import app_url, page  # noqa: F401
from .test_updater import fake  # noqa: F401


@pytest.fixture()
def held(monkeypatch):
    """Deletes wait until the event is set, like on a slow drive."""
    go, real = threading.Event(), dupes.delete_files

    def slow(*a, **kw):
        go.wait(30)
        return real(*a, **kw)

    monkeypatch.setattr(dupes, "delete_files", slow)
    yield go
    go.set()


@pytest.fixture()
def install(fake, monkeypatch):  # noqa: F811
    """The app's own updater, with a made-up release and nothing really started. Answers what was started."""
    exe, new_exe, release = fake
    release()
    monkeypatch.setattr(updater, "UPDATER", updater.Updater())
    started = []
    monkeypatch.setattr(srv_mod, "restart_into", started.append)
    monkeypatch.setattr(srv_mod, "SAVES_QUIET", 0.2)
    updater.UPDATER.check()
    return started


def _photo(lib):
    return lib.conn().execute("SELECT id, path FROM photos WHERE kind='photo' AND status='ok' LIMIT 1").fetchone()


def test_an_update_lets_a_delete_finish_first(opened, install, held):  # noqa: F811
    url, lib = opened
    pid, path = _photo(lib)
    call(url, "/api/delete", {"sets": [{"ids": [pid]}], "last_ok": True, "confirm": True})
    call(url, "/api/update/install", {})
    _until(lambda: call(url, "/api/update")["state"] == "waiting")
    st = call(url, "/api/update")
    assert st["waiting"]["label"] == srv_mod.STATE.deleting.ctl.label and not st["waiting"]["paused"]
    time.sleep(1)
    assert not install and os.path.exists(lib.abs_path(path))
    held.set()
    _until(lambda: install)
    assert not os.path.exists(lib.abs_path(path)) and srv_mod.STATE.deleting.ctl.state == "done"
    assert call(url, "/api/update")["waiting"] is None


@pytest.mark.parametrize("answer", ["now", "later"])
def test_somebody_can_go_on_without_waiting_or_not_update_after_all(opened, install, held, fake, answer):  # noqa: F811
    url, lib = opened
    call(url, "/api/delete", {"sets": [{"ids": [_photo(lib)[0]]}], "last_ok": True, "confirm": True})
    call(url, "/api/update/install", {})
    _until(lambda: call(url, "/api/update")["state"] == "waiting")
    call(url, "/api/update/install", {"answer": answer})
    exe = str(fake[0])
    if answer == "now":
        _until(lambda: install)
        return
    _until(lambda: updater.UPDATER.state == "idle" and not os.path.exists(exe + ".download"))
    assert not install and open(exe, "rb").read() == b"MZ old version"
    held.set()
    _until(lambda: srv_mod.must_finish() is None)
    call(url, "/api/update/install", {})  # and later it goes ahead
    _until(lambda: install)


def test_what_goes_on_by_itself_is_never_waited_for(opened, monkeypatch):  # noqa: F811
    """The tasks from the old banner, and a scan of the drive (which used to refuse the update)."""
    monkeypatch.setattr(srv_mod, "SAVES_QUIET", 0)
    st = srv_mod.STATE
    _until(lambda: srv_mod.must_finish() is None)

    class Working:
        state = "working"
        active = stopping = True
        ctl = jobs.Job("x", "Working")

        def running(self):
            return True

    for name in ("scan", "phone_scan", "looks", "sharp", "bestshot", "posters", "transcribe", "faces", "pets", "printed", "keeper"):
        with monkeypatch.context() as m:
            m.setattr(st, name, Working())
            assert srv_mod.must_finish() is None, name
    assert srv_mod.must_finish() is None
    for name in ("reorganizing", "cloning", "merging", "comparing", "checking_copy", "vault_job", "sharpening"):
        with monkeypatch.context() as m:
            m.setattr(st, name, Working())
            assert srv_mod.must_finish(), name


def test_names_given_quickly_are_all_saved_first(monkeypatch):
    monkeypatch.setattr(srv_mod, "LAST_CHANGE", [time.monotonic()])
    assert srv_mod.must_finish()["label"] == "Saving your last change"
    srv_mod.LAST_CHANGE[0] -= srv_mod.SAVES_QUIET
    assert srv_mod.must_finish() is None


def _restart(monkeypatch):
    """This copy hands over, and the new one opens the drive."""
    vid = srv_mod.STATE.drive["volume_id"]
    monkeypatch.setattr(updater, "launch", lambda exe, port: None)
    monkeypatch.setattr(srv_mod, "SERVER", None)
    srv_mod.restart_into("new.exe")
    srv_mod.AUTO_IMPORT_STOP.clear()
    srv_mod.STATE.__init__()
    ai_tags.RUNNER = None
    return srv_mod.open_library(vid)


def test_ai_tags_go_on_after_an_update(opened, monkeypatch):  # noqa: F811
    url, lib = opened
    monkeypatch.setattr(srv_mod, "SAVES_QUIET", 0)
    answers = FakeAnthropic()
    go = threading.Event()

    def ask(*a, **kw):
        if answers.requests:
            go.wait(30)
        return answers(*a, **kw)

    monkeypatch.setattr(ai_tags, "URLOPEN", ask)
    use_own_key(lib)
    waiting = len(ai_tags.pending_events(lib))
    assert waiting > 2
    _until(lambda: not srv_mod._ai_busy())
    ai_tags.start(lib, busy=srv_mod._ai_busy)
    _until(lambda: ai_tags.RUNNER.done == 1)
    first = ai_tags.RUNNER
    assert srv_mod.must_finish() is None
    threading.Timer(0.5, go.set).start()
    _restart(monkeypatch)
    assert first.state == "stopped" and ai_tags.RUNNER is not None
    _until(lambda: ai_tags.RUNNER.state == "done")
    assert ai_tags.RUNNER.total < waiting and not ai_tags.pending_events(srv_mod.STATE.lib)
    assert not srv_mod.STATE.lib.meta_get(srv_mod.AI_STATE, "")  # only this once


def test_paused_ai_tags_stay_paused(opened, monkeypatch):  # noqa: F811
    url, lib = opened
    monkeypatch.setattr(ai_tags, "URLOPEN", FakeAnthropic())
    use_own_key(lib)
    ai_tags.start(lib, paused=True)
    _restart(monkeypatch)
    assert ai_tags.RUNNER.ctl.paused and ai_tags.RUNNER.running()
    ai_tags.stop_and_wait()


# ------------------------------------------------------------------ on the page
STATUS = """(st) => { UPD.dismissed = null; UPD.status = { state: 'idle', available: true, latest: '9.9.9', current: '9.9.8',
  can_install: true, ...st }; renderUpdateBar(); }"""


def test_the_banner_only_speaks_of_what_it_waits_for(page):  # noqa: F811
    page.wait_for_load_state("networkidle")
    page.evaluate(STATUS, {})
    bar = page.locator("#update-bar")
    assert "Still working" not in bar.inner_text() and "stops" not in bar.inner_text()
    assert bar.locator("button").all_inner_texts() == ["Update and restart", "What's new", "Later"]

    page.evaluate(STATUS, {"state": "waiting", "waiting": {"label": "Deleting photos", "eta_seconds": 180, "paused": False}})
    assert "The app updates when this is done" in bar.inner_text() and "Deleting photos · about 3 min left" in bar.inner_text()
    asked = []
    page.route("**/api/update/install", lambda r: (asked.append(json.loads(r.request.post_data)), r.fulfill(json={
        "state": "idle", "available": True, "latest": "9.9.9", "current": "9.9.8", "can_install": True})))
    bar.get_by_role("button", name="Update now").click()
    assert "This stops: Deleting photos." in page.locator(".modal").inner_text()
    page.get_by_role("button", name="Keep waiting").click()
    assert asked == [] and bar.is_visible()
    bar.get_by_role("button", name="Later").click()
    bar.wait_for(state="hidden")
    assert asked == [{"answer": "later"}]
    assert page.errors == []
