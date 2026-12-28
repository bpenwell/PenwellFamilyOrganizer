"""Guards around file changes: no second run after a locked catalog, jobs that move files don't overlap,
page sizes stay capped, a failed sharpening run doesn't block the next one."""
import json
import sqlite3
import time

from .test_manage import base  # noqa: F401  (fixture)
from .test_app import call, env  # noqa: F401


def test_page_size_cannot_be_turned_off(base):  # noqa: F811
    st, body, _ = call(base, "/api/photos?limit=-1")
    assert st == 200
    d = json.loads(body)
    assert len(d["items"]) <= 1
    st, body, _ = call(base, "/api/photos?limit=2&offset=-5")
    assert st == 200 and len(json.loads(body)["items"]) == 2


def test_rotate_is_not_run_twice_when_the_catalog_is_busy(base, monkeypatch):  # noqa: F811
    from familyphotos import crop
    from familyphotos import server as srv_mod

    calls = []

    def locked(lib, pid, turns):
        calls.append(pid)
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(crop, "rotate", locked)
    pid = srv_mod.STATE.lib.conn().execute("SELECT id FROM photos WHERE kind='photo' LIMIT 1").fetchone()[0]
    st, body, _ = call(base, "/api/rotate", {"id": pid, "turns": 1, "confirm": True})
    assert st == 503 and json.loads(body)["error_id"]
    assert calls == [pid]  # the file may already be turned: never a second time


def test_other_saves_still_get_a_second_try(base, monkeypatch):  # noqa: F811
    from familyphotos import blur

    calls = []
    real = blur.set_ok

    def flaky(lib, ids, ok):
        calls.append(1)
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")
        return real(lib, ids, ok)

    monkeypatch.setattr(blur, "set_ok", flaky)
    from familyphotos import server as srv_mod

    pid = srv_mod.STATE.lib.conn().execute("SELECT id FROM photos LIMIT 1").fetchone()[0]
    st, _, _ = call(base, "/api/blurry/ok", {"ids": [pid]})
    assert st == 200 and len(calls) == 2


def test_an_archive_waits_while_photos_are_being_hidden(base):  # noqa: F811
    """It isn't refused, and it doesn't touch a file before the hiding is done."""
    from familyphotos import jobs
    from familyphotos import server as srv_mod

    class Busy:
        ctl, on = jobs.Job("vault", "Hiding Photos"), True

        def running(self):
            return self.on

        def going(self):
            return set()

    busy = srv_mod.STATE.vault_job = Busy()
    try:
        pid = srv_mod.STATE.lib.conn().execute("SELECT id FROM photos LIMIT 1").fetchone()[0]
        st, body, _ = call(base, "/api/delete", {"sets": [{"ids": [pid]}], "action": "archive", "confirm": True})
        assert st == 200, body
        time.sleep(0.5)
        assert srv_mod.STATE.deleting.result["archived"] == 0 and srv_mod.STATE.deleting.running
        st, _, _ = call(base, "/api/rotate", {"id": pid, "turns": 1, "confirm": True})
        assert st == 409
        busy.on = False
        srv_mod.STATE.deleting.thread.join(30)
        gone = srv_mod.STATE.deleting
        assert gone.result["archived"] == 1, (gone.running, gone.result)  # still at it, or why the file stayed
    finally:
        srv_mod.STATE.vault_job = None


def test_a_crashed_sharpening_run_is_failed_not_stuck(base):  # noqa: F811
    from familyphotos import sharpen
    from familyphotos import server as srv_mod

    lib = srv_mod.STATE.lib
    pid = lib.conn().execute("SELECT id FROM photos LIMIT 1").fetchone()[0]
    job = sharpen.Job(lib, [pid])

    def locked(*a, **k):
        raise sqlite3.OperationalError("database is locked")

    job.lib.conn = locked  # the loop itself breaks, not one photo
    job.start().thread.join(10)
    assert job.state == "failed" and job.errors[0]["error_id"]
