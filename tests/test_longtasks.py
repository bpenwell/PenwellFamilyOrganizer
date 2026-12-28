"""Manage › Clean up › Long tasks: what is left, how long it takes, and starting several at once (longtasks.py)."""
import json
import os
import time

import pytest

from familyphotos import faces, jobs, licensing, longtasks, paths, printed, transcribe
from familyphotos import server as srv

from .test_app import call as _call, env, lib, server  # noqa: F401
from .test_carry_on import _until, opened  # noqa: F401
from .test_speech_offer import HOUR, tape


@pytest.fixture(autouse=True)
def own_data(tmp_path, monkeypatch):
    monkeypatch.setenv("FAMILYPHOTOS_DATA", str(tmp_path / "speeds"))
    longtasks.count_again()


@pytest.fixture()
def speech_works(monkeypatch):
    monkeypatch.setattr(transcribe, "ENGINE", lambda *a: [])
    monkeypatch.setattr(transcribe, "script_dirs", lambda: [])


def call(url, path, body=None):
    status, text, _ = _call(url, path, body)
    assert status == 200, text
    return json.loads(text)


def row(url, key):
    return next(t for t in call(url, "/api/tasks")["tasks"] if t["key"] == key)


def test_a_guess_becomes_a_time_once_it_was_done_here():
    low, high = longtasks.takes("faces", "photos", 1000)
    assert 0 < low < high
    longtasks.learn("faces", "photos", 3, 2)
    assert longtasks.takes("faces", "photos", 1000)[0] == low, "two seconds say nothing"
    longtasks.learn("faces", "photos", 100, 50)
    assert longtasks.takes("faces", "photos", 1000) == (500, 500)
    for _ in range(3):  # another drive, twice as slow: hours of it count for more than what was before
        longtasks.learn("faces", "photos", 3600, 3600)
    assert longtasks.takes("faces", "photos", 1000)[0] == pytest.approx(1000, rel=0.1)
    with open(os.path.join(paths.app_data_dir(), longtasks.SPEEDS), "w") as f:
        f.write('{"faces photos": "?"}')
    assert longtasks.takes("faces", "photos", 1000) == (low, high), "a broken file is only a guess again"


def test_a_task_tells_how_fast_it_went(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(jobs.Job, "active_seconds", lambda self: clock[0])
    told = []
    monkeypatch.setattr(jobs, "_speed_listeners", [lambda *a: told.append(a)])
    job = jobs.Job("x", "X", unit="photos")
    job.progress(1000, 5000)  # done before this run: doesn't count
    clock[0] = 30
    job.progress(1300)
    assert told == []
    clock[0] = 70  # the app can be closed any time, so it's told while it runs
    job.progress(1700)
    assert told == [("x", "photos", 700, 70)]
    job.unit = "videos"
    job.progress(0, 10)
    clock[0] = 170
    job.progress(2)
    assert told[1:] == [("x", "videos", 2, 100)]


def test_videos_count_by_their_length(lib, speech_works):  # noqa: F811
    c = lib.conn()
    c.execute("DELETE FROM photos WHERE kind='video'")
    tape(lib, "a.avi", 2 * HOUR, size=7_200_000_000)
    tape(lib, "b.avi", None, size=3_600_000_000)  # no length: as many bytes a second as the other
    half = tape(lib, "c.avi", 2 * HOUR, size=7_200_000_000)
    n, seconds = longtasks.video_seconds(lib, printed.TODO, ("video",))
    assert n == 3 and seconds == pytest.approx(5 * 3600)
    c.execute("INSERT INTO transcript_progress(photo_id, done_ms, duration_ms, state) VALUES (?,?,?,'partial')", (half, HOUR, 2 * HOUR))
    c.commit()
    assert longtasks._speech_left(lib) == (3, pytest.approx(4 * 3600))


def test_every_task_is_on_the_list_with_its_name(opened, speech_works):  # noqa: F811
    url, _lib = opened
    vid = srv.STATE.drive["volume_id"]
    call(url, "/api/close", {})
    call(url, "/api/open", {"volume_id": vid})
    _until(lambda: not [j for j in jobs.all_status() if j["state"] in ("working", "waiting")])
    got = call(url, "/api/tasks")
    names = {t["key"]: t["name"] for t in got["tasks"]}
    assert set(longtasks.ORDER) - {"documents", "aitags", "phonesums"} <= set(names), names
    assert "phonesums" not in names, "no phone ever signed in here"
    _lib.meta_set("phone_sums", "0")  # one did, and somebody pressed Stop
    assert row(url, "phonesums")["name"] == longtasks.ASKED_FOR["phonesums"]
    for key, attr, name, _unit in longtasks.BY_ITSELF:
        job = getattr(srv.STATE, attr)
        if job:
            assert (job.ctl.key, job.ctl.label) == (key, name), "the same name as in Activity"
    f = next(t for t in got["tasks"] if t["key"] == "faces")
    assert f["state"] == "todo" and f["left"] > 0 and f["to"] >= f["from"]
    assert {p["key"] for p in got["pages"]} >= {"clone", "secondcheck"}


def test_start_several_and_go_on_with_a_paused_one_after_a_restart(opened, monkeypatch):  # noqa: F811
    url, lib = opened  # noqa: F811
    monkeypatch.setattr(faces, "support", lambda: {"ok": True, "models_ready": True})
    monkeypatch.setattr(faces.FaceJob, "_run", _pretend)
    faces.answer(lib, True)
    lib.meta_set("faces_state", "paused")
    vid = srv.STATE.drive["volume_id"]
    call(url, "/api/close", {})
    call(url, "/api/open", {"volume_id": vid})
    t = row(url, "faces")
    assert t["state"] == "paused" and t["left"] > 0 and t["to"] is not None, "how many and how long, before it goes on"
    assert call(url, "/api/manage")["paused"] == 1
    srv.STATE.shots.stop.set()
    srv.STATE.shots.thread.join(10)
    was = srv.STATE.shots
    r = call(url, "/api/jobs/start", {"keys": ["faces", "screenshots", "nothing"]})
    assert r["started"] == ["screenshots", "faces"] and [p["key"] for p in r["problems"]] == ["nothing"]
    assert srv.STATE.shots is not was
    _until(lambda: srv.STATE.faces.state == "done")
    assert call(url, "/api/manage")["paused"] == 0


def _pretend(self):
    """Every photo is looked at, and nobody is in it."""
    self.state = "finding"
    if self.ctl.wait_while_paused():
        c = self.lib.conn()
        c.executemany("INSERT INTO face_scans(photo_id, quick_hash, faces, turned) VALUES (?,?,0,1)", [(r["id"], r["quick_hash"]) for r in self._todo()])
        c.commit()
    self.state = "done"
    self.ctl.finish()


def test_faces_wait_for_a_yes_and_speech_for_a_key(opened, speech_works, monkeypatch):  # noqa: F811
    url, _lib = opened
    monkeypatch.setattr(faces, "support", lambda: {"ok": True, "models_ready": True})
    tape(srv.STATE.lib, "a.avi", HOUR)
    assert row(url, "faces")["setup"]["page"] == "people"
    r = call(url, "/api/jobs/start", {"keys": ["faces"]})
    assert not r["started"] and "Say yes" in r["problems"][0]["message"] and srv.STATE.faces is None
    monkeypatch.setattr(licensing, "unlocked_for", lambda lib: False)
    assert row(url, "transcribe")["setup"]["page"] == "licence"
    r = call(url, "/api/jobs/start", {"keys": ["transcribe", "aitags"]})
    assert not r["started"] and len(r["problems"]) == 2 and srv.STATE.transcribe is None


def test_reading_the_dates_in_files_is_on_the_list_too(opened):  # noqa: F811
    url, _lib = opened
    srv.STATE.lib.conn().execute("UPDATE photos SET date_source='folder'")
    srv.STATE.lib.conn().commit()
    before = row(url, "filedates")
    assert before["state"] == "todo" and before["left"] > 0 and 0 <= before["from"] <= before["to"]
    assert call(url, "/api/jobs/start", {"keys": ["filedates"]}) == {"started": ["filedates"], "problems": []}
    _until(lambda: row(url, "filedates")["state"] == "done")
