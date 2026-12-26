"""Imports as fast as the computer can: no limits by default, previews made while photos arrive (ahead.py), and where the
time went (importclock.py)."""
import os
import shutil
import socket
import threading
import time

from familyphotos import ahead, importclock, jobs, localsend, paths, phones, scanner
from familyphotos.catalog import Library

from .sample_drive import _img
from .test_app import env  # noqa: F401
from .test_localsend import App, _photos, _say, _until
from .test_phones import setup, wifi  # noqa: F401


def test_there_is_no_limit_unless_the_family_picks_one(setup, monkeypatch):  # noqa: F811
    s = paths.settings()
    s.pop("cpu_limit", None), s.pop("mem_limit", None)
    paths.save_settings(s)
    monkeypatch.setattr(jobs, "_limit", None)
    monkeypatch.setattr(jobs, "_mem_limit", None)
    assert (jobs.cpu_limit(), jobs.mem_limit()) == (100, 100)
    paths.save_settings({**s, "cpu_limit": 25, "mem_limit": 30})  # somebody asked for quiet fans: that stays
    monkeypatch.setattr(jobs, "_limit", None)
    monkeypatch.setattr(jobs, "_mem_limit", None)
    assert (jobs.cpu_limit(), jobs.mem_limit()) == (25, 30)


def test_a_job_does_not_rest_when_windows_holds_the_app_to_the_limit(monkeypatch):
    monkeypatch.setattr(jobs, "_limit", 10)
    monkeypatch.setattr(jobs, "_app_job", object())
    job = jobs.Job("t", "Test", threads=8)
    job.checkpoint()
    time.sleep(0.1)
    t = time.monotonic()
    job.checkpoint()
    assert time.monotonic() - t < 0.1


def _scan(lib, folders=None):
    job = scanner.ScanJob(Library(lib.drive_root, lib.lib_dir), folders)
    job._work()
    assert job.state == "done", job.message
    return job


def _place(lib, name="IMG_1.JPG", colour=(200, 40, 90)):
    rel = f"From phones/iPhone/2025-03/{name}"
    os.makedirs(os.path.dirname(lib.abs_path(rel)), exist_ok=True)
    _img(lib.abs_path(rel), colour, exif_date="2025:03:04 05:06:07")
    return rel


def _made(lib, rel):
    _until(lambda: rel in ahead._open[lib.lib_dir].ready)


def _row(lib, rel):
    r = dict(lib.conn().execute("SELECT * FROM photos WHERE path=?", (rel,)).fetchone())
    return {k: v for k, v in r.items() if k not in ("id", "added_at", "event_id")}


def test_the_scan_takes_what_was_read_while_photos_arrived(setup, monkeypatch):  # noqa: F811
    lib, _ = setup
    rel = _place(lib)
    _scan(lib, ["From phones"])
    plain = _row(lib, rel)
    lib.conn().execute("DELETE FROM photos WHERE path=?", (rel,))
    lib.conn().commit()
    ahead.add(lib, rel)
    _made(lib, rel)
    read = []
    real = scanner.read_file
    monkeypatch.setattr(scanner, "read_file", lambda *a, **k: read.append(a[1]) or real(*a, **k))
    _scan(lib, ["From phones"])
    assert read == [] and _row(lib, rel) == plain
    assert os.path.isfile(os.path.join(lib.lib_dir, *plain["thumb"].split("/")))
    ahead.close()


def test_a_photo_that_changed_after_its_preview_is_read_again(setup):  # noqa: F811
    lib, _ = setup
    rel = _place(lib)
    ahead.add(lib, rel)
    _made(lib, rel)
    _img(lib.abs_path(rel), (10, 20, 250), size=(900, 700), exif_date="2019:01:02 03:04:05")
    _scan(lib, ["From phones"])
    r = _row(lib, rel)
    assert (r["width"], r["height"], r["taken_at"][:10]) == (900, 700, "2019-01-02")
    ahead.close()


def test_a_video_is_left_to_the_scan_and_a_closed_drive_to_nobody(setup):  # noqa: F811
    lib, _ = setup
    ahead.add(lib, "From phones/iPhone/2025-03/IMG_1.MOV")
    assert lib.lib_dir not in ahead._open  # it may be a Live Photo's clip
    rel = _place(lib)
    ahead.add(lib, rel)
    a = ahead._open[lib.lib_dir]
    ahead.close()
    _until(lambda: not a.threads)
    assert not a.ready and ahead.take(lib, rel, 1, 1.0) is None


def test_an_imported_copy_does_not_take_the_place_of_a_photo_that_is_still_there(setup):  # noqa: F811
    """Reading only the import's folder says nothing about the rest of the drive: the same picture with another date in it
    took over the older photo's entry, and that file was in no year any more."""
    import piexif

    lib, _ = setup
    old = "Pictures/kept.jpg"
    os.makedirs(os.path.dirname(lib.abs_path(old)), exist_ok=True)
    _img(lib.abs_path(old), (90, 160, 30), exif_date="2020:01:01 10:00:00")
    _scan(lib)
    new = "From phones/iPhone/2021-02/again.jpg"
    os.makedirs(os.path.dirname(lib.abs_path(new)), exist_ok=True)
    shutil.copy(lib.abs_path(old), lib.abs_path(new))
    piexif.insert(piexif.dump({"Exif": {piexif.ExifIFD.DateTimeOriginal: b"2021:02:02 10:00:00"}}), lib.abs_path(new))
    _scan(lib, ["From phones"])
    have = {r[0]: r[1] for r in lib.conn().execute("SELECT path, status FROM photos")}
    assert have[old] == "ok" and have[new] == "ok"
    os.rename(lib.abs_path(old), lib.abs_path("Pictures/renamed.jpg"))  # one that really moved is still followed
    pid = lib.conn().execute("SELECT id FROM photos WHERE path=?", (old,)).fetchone()[0]
    _scan(lib, ["Pictures"])
    assert lib.conn().execute("SELECT path FROM photos WHERE id=?", (pid,)).fetchone()[0] == "Pictures/renamed.jpg"


def test_small_pieces_that_arrive_together_are_all_read_at_once():
    """The last pieces of a photo were in memory already, and the import waited two minutes for the network to say so."""
    for chunks in ([65536, 1000, 1000], [10_000, 500], [3000, 2000], [100_000]):
        a, b = socket.socketpair()
        with a, b:
            b.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 18)  # a Mac's holds 8 KB, less than what arrives at once here
            a.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 18)
            b.sendall(b"".join(b"%x\r\n%s\r\n" % (n, b"x" * n) for n in chunks) + b"0\r\n\r\n")
            left = sum(chunks)
            body = phones._Body(localsend._Chunked(a.makefile("rb")), left, a)
            end = time.monotonic() + 2
            while left and time.monotonic() < end:
                if body.wait(0.1):
                    left -= len(body.read1(1 << 20))
            assert not left, chunks


# -- where the time went
def _clock(monkeypatch):
    t = [100.0]
    monkeypatch.setattr(importclock.time, "perf_counter", lambda: t[0])
    return importclock.Clock(10), t


def test_time_goes_to_what_the_import_was_waiting_for(monkeypatch):
    c, t = _clock(monkeypatch)
    c.shift(None, "open"), c.shift(None, "open")
    c.shift("open", "wait"), c.shift("open", "wait")
    t[0] += 10                      # two files on their way
    c.shift("wait", "held")
    c.shift(None, "readback")       # one can't go on: too much waits to be checked
    t[0] += 5
    c.shift("held", None)           # the phone doesn't come with the next one, the other still sends
    c.shift("readback", None)
    t[0] += 4
    c.shift("wait", "tail")
    c.unbegun = 0
    c.shift(None, "settle"), c.shift(None, "placewait")
    t[0] += 3                       # only the end of the checking is left
    r = c.result(12)
    assert r["share"] == {"wait": 12.0, "readback": 5.0, "gap": 2.0, "settle": 3.0}
    assert r["secs"] == 22.0 and r["at_once"] == 2 and r["files"] == 12


def test_time_is_shared_out_when_each_connection_waits_for_its_own_file(monkeypatch):
    _, t = _clock(monkeypatch)
    c = importclock.Clock(10 ** 9, own=True)  # (as for the Immich app)
    c.shift(None, "open"), c.shift(None, "open")
    c.shift("open", "wait"), c.shift("open", "wait")
    t[0] += 10
    c.shift("wait", "readback")     # one is checked while the other comes in
    t[0] += 4
    c.shift("readback", None)       # and then the phone takes its time with the next one
    t[0] += 2
    c.shift("wait", None)
    t[0] += 30                      # nothing more comes
    r = c.result(2)
    assert r["share"] == {"wait": 13.0, "readback": 2.0, "gap": 1.0} and r["secs"] == 16.0 and r["at_once"] == 2


def test_the_words_name_one_thing_or_none():
    rec = {"id": "a", "at": 0, "files": 999, "bytes": 3_500_000_000, "at_once": 2, "secs": 200.0, "best": 40e6, "pauses": 0,
           "share": {"wait": 140.0, "readback": 40.0, "settle": 20.0}, "after": {"reading": 90.0}}
    w = importclock.words(rec)
    assert w["line"] == "Saved in 3 minutes. Most of that was photos coming in over the Wi-Fi." and w["most"] == "wifi"
    assert sum(r["part"] for r in w["rows"]) == 100 and [r["secs"] for r in w["after"]] == [90]
    w = importclock.words({**rec, "share": {"gap": 90.0, "wait": 60.0, "readback": 50.0}})
    assert w["line"].endswith("The biggest part was waiting for the phone to hand over the next photo.")
    w = importclock.words({**rec, "share": {"gap": 70.0, "wait": 66.0, "readback": 64.0}})
    assert w["line"].endswith("No single thing held it up.")
    assert importclock.words(None) is None


def test_the_last_ones_are_kept_without_names(setup):  # noqa: F811
    for i in range(importclock.KEEP + 3):
        importclock.keep({"id": f"i{i}", "at": i, "files": 1, "bytes": 1, "at_once": 1, "secs": 1.0, "best": 1, "pauses": 0, "share": {"wait": 1.0}})
    importclock.later("i12", sorting=3.21)
    importclock.later("gone", sorting=1)
    got = importclock.last()
    assert [r["id"] for r in got] == [f"i{i}" for i in range(3, 13)] and got[-1]["after"] == {"sorting": 3.2}
    paths.write_json(importclock._path(), {"not": "a list"})
    assert importclock.last() == [] and importclock.report_lines() == []


def test_a_real_batch_is_timed(wifi, tmp_path):  # noqa: F811
    _, rx = wifi
    app = App(rx)
    _say(rx)
    _, got = app.prepare(_photos(tmp_path, 3))
    assert [app.upload(got, f"id{i}")[0] for i in range(3)] == [200] * 3
    _until(lambda: rx.timed and importclock.find(rx.timed)["files"] == 3)
    r = importclock.find(rx.timed)
    assert r["bytes"] == sum(os.path.getsize(p) for p in app.files.values()) and r["at_once"] == 1
    assert "IMG_" not in importclock.report_lines()[0] and "iPhone" not in importclock.report_lines()[0]
    assert rx.status()["timing"] is None or rx.status()["timing"]["line"]
    assert importclock.current() is None


def test_steps_outside_an_import_do_nothing():
    done = []
    threading.Thread(target=lambda: (importclock.step("place"), importclock.got(5), importclock.end(), done.append(1))).start()
    _until(lambda: done)
