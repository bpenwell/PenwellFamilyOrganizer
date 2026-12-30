"""Opening a photo comes before background work, and the similar-photos index isn't made again for every photo."""
import json
import threading
import time

import pytest

from familyphotos import jobs, similar
from familyphotos import server as srv_mod

from .test_app import call, env, lib, server  # noqa: F401  (fixtures)


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    monkeypatch.setattr(jobs, "_looked_at", -1e9)
    monkeypatch.setattr(jobs, "_limit", 100)
    monkeypatch.setattr(jobs, "memory_status", lambda: {"tight": False, "note": "", "computer_pct": 10})


def _took(fn) -> float:
    t = time.monotonic()
    fn()
    return time.monotonic() - t


def test_background_work_rests_while_a_photo_is_on_its_way():
    job = jobs.Job("looks", "Look-alike check")
    # a rest is never shorter than LOOK_QUIET; a busy test computer can take a tenth of a second for nothing
    assert _took(job.checkpoint) < jobs.LOOK_QUIET
    look = jobs.viewing().__enter__()
    threading.Timer(0.3, look.over).start()
    assert 0.3 <= _took(job.checkpoint) < 1.5  # until it's there, and a moment more
    look.over()  # twice is fine
    assert jobs._looking == 0
    with jobs.viewing():
        assert _took(jobs.breathe) >= 1.5  # never for good
        assert _took(jobs.Job("phone_import", "Importing").checkpoint) < jobs.LOOK_QUIET  # somebody is waiting for this one


def test_photos_count_as_looking_and_videos_only_until_they_start(lib, server, monkeypatch):
    d = json.loads(call(server, "/api/drives")[1])["drives"][0]
    assert call(server, "/api/open", {"volume_id": d["volume_id"]})[0] == 200
    seen = []
    real = jobs.viewing.over
    monkeypatch.setattr(jobs.viewing, "over", lambda self: (seen.append(self.on), real(self)))
    lib_ = srv_mod.STATE.lib
    c = lib_.conn()
    photo, video = (r[0] for r in c.execute("SELECT id FROM photos WHERE kind='photo' AND thumb IS NOT NULL ORDER BY id LIMIT 2"))
    c.execute("UPDATE photos SET kind='video' WHERE id=?", (video,))  # the made-up drive only has a real one where ffmpeg is
    c.commit()
    lib_.close()
    for path in (f"/thumb/{photo}", f"/media/{photo}", f"/api/photo/{photo}"):
        seen.clear()
        assert call(server, path)[0] == 200
        time.sleep(0.05)
        assert seen == [True], path
    seen.clear()
    assert call(server, f"/media/{video}")[0] == 200
    time.sleep(0.05)
    assert seen == [True, False]  # over before the video is sent, not after
    seen.clear()
    assert call(server, "/api/events")[0] == 200
    assert not seen and jobs._looking == 0
    assert call(server, "/media/99999999")[0] == 404
    time.sleep(0.05)
    assert jobs._looking == 0


def test_similar_photos_are_indexed_once_while_a_job_saves(lib, monkeypatch):
    srv_mod._looks_gen[0] = None
    monkeypatch.setattr(srv_mod, "_busy_writing", lambda: True)
    built = []
    real = similar._build
    monkeypatch.setattr(similar, "_build", lambda l: (built.append(1), real(l))[1])
    pid = lib.conn().execute("SELECT id FROM photos WHERE kind='photo' LIMIT 1").fetchone()[0]
    for i in range(4):
        lib.meta_set("bench", i)
        similar.similar(lib, pid, 5, srv_mod._looks_generation(lib))
    assert len(built) == 1
    srv_mod.USER_CHANGES[0] += 1  # the family changed something
    lib.meta_set("bench", 9)
    similar.similar(lib, pid, 5, srv_mod._looks_generation(lib))
    assert len(built) == 2


def test_the_checks_of_a_drive_take_turns(monkeypatch):
    class Going:
        def __init__(self):
            self.ctl = jobs.Job("x", "X")
            self.alive = True
            self.thread = self

        def is_alive(self):
            return self.alive

    first = Going()
    monkeypatch.setattr(srv_mod.STATE, "scan", None)
    monkeypatch.setattr(srv_mod.STATE, "warmer", first)
    busy = srv_mod._after("warmer")
    assert busy()
    first.ctl.pause()
    assert not busy()  # one that was paused doesn't hold up the others
    first.ctl.resume()
    first.alive = False
    assert not busy()


def test_a_task_that_waits_names_the_one_at_the_front_of_the_line(monkeypatch):
    """"Waiting for new photos" was said whatever it waited for, also long after the app was done looking for photos."""
    class At:
        def __init__(self, label, busy=lambda: False):
            self.ctl = jobs.Job(label, label, busy=busy)
            self.alive, self.thread = True, self

        def is_alive(self):
            return self.alive

    monkeypatch.setattr(srv_mod.STATE, "scan", None)
    warmer = At("Thumbnails")
    looks = At("Look-alikes", srv_mod._after("warmer"))
    monkeypatch.setattr(srv_mod.STATE, "warmer", warmer)
    monkeypatch.setattr(srv_mod.STATE, "looks", looks)
    best = jobs.Job("best", "Best shot", busy=srv_mod._after("looks"))
    threads = [threading.Thread(target=j.checkpoint, daemon=True) for j in (looks.ctl, best)]
    for t in threads:
        t.start()

    def says(words):
        until = time.monotonic() + 5
        while best.status()["waiting_for"] != words and time.monotonic() < until:
            time.sleep(0.02)
        return best.status()["waiting_for"] == words

    assert says("Thumbnails") and best.status()["state"] == "waiting"
    warmer.alive = False
    assert says("Look-alikes")
    looks.alive = False
    assert says("") and best.status()["state"] == "working"
    for t in threads:
        t.join(5)
        assert not t.is_alive()


def test_long_sums_really_let_the_page_have_a_turn(monkeypatch):
    naps = []
    real = time.sleep
    monkeypatch.setattr(jobs.time, "sleep", lambda s: (naps.append(s), real(s)))
    began = time.monotonic()
    while time.monotonic() - began < 0.2:
        jobs.breathe()
    assert 3 <= len(naps) <= 21 and min(naps) > 0  # a sleep of 0 hands over and takes the turn right back
    job = jobs.Job("looks", "Look-alike check")
    naps.clear()
    real(0.02)
    assert job.checkpoint() and naps


def test_photos_opened_while_the_similar_index_is_made_wait_for_that_one(lib, monkeypatch):
    built = []
    real = similar._build
    monkeypatch.setattr(similar, "_build", lambda l: (built.append(1), time.sleep(0.4), real(l))[2])
    threads = [threading.Thread(target=similar.index, args=(lib, ("made", "once"))) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert len(built) == 1
