"""A phone's photos get into the library while the drive is being read, also when that is paused; and the app holds back when the drive or
the computer has trouble."""
import errno
import json
import os
import sys
import threading
import time

import pytest

from familyphotos import crashwatch, drives, filing, jobs, scanner
from familyphotos.catalog import Library

from .sample_drive import _img
from .test_app import call, env, scan  # noqa: F401  (fixture and helpers)
from .test_filing import _photo, _send, _start, _state, _until
from .test_phones import _files, base, setup, wifi  # noqa: F401  (fixtures and helpers)

EIO = OSError(errno.EIO, "the drive didn't answer")


def _old_photos(lib, n):
    os.makedirs(lib.abs_path("Old"), exist_ok=True)
    for i in range(n):
        _img(lib.abs_path(f"Old/a{i:02}.jpg"), (i * 9 % 255, 9, 99))


@pytest.fixture()
def slow_scan(base, monkeypatch):  # noqa: F811
    """The drive is being read, and stays at it until `go` is set."""
    from familyphotos import server

    url, lib = base
    _old_photos(lib, 12)
    go, real = threading.Event(), scanner.read_file

    def slow(own, rel, *a, **k):
        ctl = _state().scan.ctl
        if rel.startswith("Old/"):  # held until the scan was told to rest, however late a busy computer gets to that
            _until(lambda: go.is_set() or ctl.paused or ctl.busy())
        return real(own, rel, *a, **k)
    monkeypatch.setattr(scanner, "read_file", slow)
    server.start_scan({"folders": [""]})
    _until(lambda: _state().scan.state == "reading")
    yield url, lib, go
    go.set()
    _state().scan.ctl.resume()
    _until(lambda: not _state().scanning())


def _job(key):
    return next((j for j in jobs.all_status() if j["key"] == key), None)


def test_a_phone_finishes_while_the_scan_of_the_drive_is_paused(slow_scan, tmp_path):
    url, lib, go = slow_scan
    call(url, "/api/jobs/scan/pause", {})
    rx = _start(url)
    _send(rx, tmp_path, "IMG_7001.JPG", (10, 20, 200), exif="2014:06:02 10:00:00")
    _until(lambda: rx.in_library == 1 and not rx.scanning_now)
    assert _state().scan.running() and _job("scan")["state"] == "paused"
    j = _job("phone_wifi")
    assert not j["note"] and not j["detail"]  # nothing that looks like a photo it is stuck on
    assert _photo(lib, "IMG_7001.JPG")["taken_at"].startswith("2014")
    assert filing.pending(lib)  # no file is moved while the drive is read...
    go.set()
    call(url, "/api/jobs/scan/resume", {})
    _until(lambda: not _state().scanning() and not filing.pending(lib))
    assert "2014/June/IMG_7001.JPG" in _files(lib.drive_root, "Photos")  # ...only after
    c = lib.conn()
    assert _state().scan.state == "done", _state().scan.message
    assert c.execute("SELECT COUNT(*) FROM photos WHERE status='missing'").fetchone()[0] == 0
    assert c.execute("SELECT COUNT(*) FROM photos WHERE filename='IMG_7001.JPG'").fetchone()[0] == 1
    assert c.execute("SELECT COUNT(*) FROM photos WHERE folder='Old' AND status='ok'").fetchone()[0] == 12


def test_the_scan_of_the_drive_rests_while_a_phone_sends(slow_scan):
    url, lib, go = slow_scan
    rx = _start(url)
    rx.active["x"] = {"key": "k", "name": "IMG_1.JPG", "size": 9, "done": 1, "device": "iPhone", "at": time.time() + 60, "over": False, "saving": False}
    _until(lambda: (_job("scan") or {}).get("state") == "waiting")
    assert _job("scan")["waiting_for"] == rx.ctl.label
    rx.active["x"]["at"] = time.time() - 60  # the phone went quiet: it isn't waited for
    _until(lambda: _job("scan")["state"] == "working")
    rx.active.clear()


def test_photos_that_have_to_wait_say_for_what(wifi):  # noqa: F811
    _, rx = wifi
    rx.on_quiet = lambda folders, n: False
    rx.unscanned, rx.waits_for = 1, lambda: "Sorting photos into folders"
    rx._sync_job()
    assert _job("phone_wifi")["note"] == "saved on the drive, waiting for: Sorting photos into folders"
    rx.active["x"] = {"key": "k", "name": "IMG_1.JPG", "size": 9, "done": 9, "device": "iPhone", "at": time.time() - 60, "over": False, "saving": True}
    rx._sync_job()
    assert "isn't answering" in _job("phone_wifi")["note"]
    rx.active.clear()
    rx.unscanned = 0


def _read_with(lib, monkeypatch, fails, **more):
    """Scan "Old" with a drive where `fails(name, nth time)` gives the error of a read."""
    from familyphotos import reading

    seen, real = {}, reading.Reading.__call__

    def read(self, path, size, stop=None):
        name = os.path.basename(path)
        seen[name] = seen.get(name, 0) + 1
        return fails(name, seen[name]) or real(self, path, size, stop)
    monkeypatch.setattr(reading.Reading, "__call__", read)
    monkeypatch.setattr(scanner.ScanJob, "TRY_AGAIN", (0.01, 0.01))
    job = scanner.ScanJob(Library(lib.drive_root, lib.lib_dir), ["Old"])
    job.carry_on = True
    for k, v in more.items():
        setattr(job, k, v)
    job.start()
    job._thread.join(60)
    return job, seen


def test_a_drive_that_stumbles_leaves_no_photo_marked_as_damaged(base, monkeypatch):  # noqa: F811
    _, lib = base
    _old_photos(lib, 6)
    job, seen = _read_with(lib, monkeypatch, lambda name, n: EIO if name == "a02.jpg" and n <= 4 else None)
    assert job.state == "done" and seen["a02.jpg"] > 4  # once more at the end
    assert lib.conn().execute("SELECT COUNT(*) FROM photos WHERE folder='Old' AND status='ok'").fetchone()[0] == 6


def test_a_drive_that_keeps_failing_is_left_alone_and_the_scan_goes_on_another_time(base, monkeypatch):  # noqa: F811
    _, lib = base
    _old_photos(lib, 40)
    job, seen = _read_with(lib, monkeypatch, lambda name, n: EIO)
    assert job.state == "error" and "keeps having trouble" in job.message and len(seen) < 40
    assert lib.conn().execute("SELECT COUNT(*) FROM photos WHERE folder='Old'").fetchone()[0] == 0
    assert scanner.unfinished(lib) == {"folders": ["Old"], "stopped": False}


def test_out_of_memory_says_nothing_about_a_photo(base, monkeypatch):  # noqa: F811
    _, lib = base
    _old_photos(lib, 3)
    real = scanner.metadata.read_metadata
    monkeypatch.setattr(scanner.metadata, "read_metadata", lambda p, rel: {**real(p, rel), **({"error": "MemoryError: "} if rel == "Old/a01.jpg" else {})})
    job, _ = _read_with(lib, monkeypatch, lambda name, n: None)
    assert job.state == "done" and job.errors == 1
    assert [r[0] for r in lib.conn().execute("SELECT filename FROM photos WHERE folder='Old' ORDER BY 1")] == ["a00.jpg", "a02.jpg"]


def test_which_errors_are_the_drive():
    assert drives.is_trouble(EIO) and not drives.is_trouble(FileNotFoundError(2, "gone")) and not drives.is_trouble(None)
    e = OSError(22, "x")
    e.winerror = 1117
    assert drives.is_trouble(e)


def test_only_as_much_at_once_as_the_memory_allows(monkeypatch):
    monkeypatch.setattr(jobs, "CPUS", 16)
    for gb, photos, videos in ((4, 4, 1), (8, 9, 2), (16, 16, 4), (64, 16, 4)):
        monkeypatch.setattr(jobs, "_read_system_memory", lambda gb=gb: (gb * 1024 ** 3, 1024 ** 3))
        assert (jobs.lanes(16), jobs._video_lanes()) == (photos, videos), gb
    monkeypatch.setattr(jobs, "careful", True)
    assert (jobs.lanes(16), jobs._video_lanes()) == (2, 1)


def test_only_a_few_videos_are_opened_at_once(monkeypatch, tmp_path):
    monkeypatch.setattr(jobs, "_video_lanes", lambda: 2)
    code = f"import os,time,uuid; p=os.path.join({str(tmp_path)!r}, uuid.uuid4().hex); open(p,'w').close(); time.sleep(.4); os.remove(p)"
    most, over = [0], threading.Event()

    def count():
        while not over.wait(0.02):
            most[0] = max(most[0], len(os.listdir(tmp_path)))
    threading.Thread(target=count, daemon=True).start()
    ts = [threading.Thread(target=jobs.run_small, args=([sys.executable, "-c", code], 30)) for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    over.set()
    assert 1 <= most[0] <= 2 and jobs._videos_now == [0]
    with pytest.raises(Exception):
        jobs.run_small([sys.executable, "-c", "import time; time.sleep(60)"], 0.3)
    assert jobs._videos_now == [0] and not jobs._programs


EVENT = ("<Event xmlns='http://schemas.microsoft.com/win/2004/08/events/event'><System><Provider Name='Microsoft-Windows-Kernel-Power'/><EventID>41</EventID>"
         "<TimeCreated SystemTime='{at}.1234567Z'/></System><EventData><Data Name='BugcheckCode'>{code}</Data></EventData></Event>")


def test_after_a_crash_of_the_computer_the_app_takes_it_easier(monkeypatch, tmp_path):
    monkeypatch.setattr(crashwatch.paths, "app_data_dir", lambda: str(tmp_path))
    monkeypatch.setattr(jobs, "careful", False)
    now = time.time()
    xml = [""]
    monkeypatch.setattr(crashwatch, "_events", lambda q, secs, most: xml[0] if "Kernel-Power" in q else "")
    note = tmp_path / "running.json"
    note.write_text(json.dumps({"at": now - 600, "doing": ["scan"]}))
    assert crashwatch.look_back() is None and not jobs.careful  # the app was ended, the computer went on
    xml[0] = EVENT.format(at=time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now - 86400)), code=26)
    assert crashwatch.look_back() is None  # a crash from before
    xml[0] = EVENT.format(at=time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now - 60)), code=26) + xml[0]
    got = crashwatch.look_back()
    assert got["code"] == 26 and got["doing"] == ["scan"] and jobs.careful
    monkeypatch.setattr(sys, "platform", "win32")
    assert any("stop code 0x1A" in ln for ln in crashwatch.report_lines())
    monkeypatch.undo()
    monkeypatch.setattr(crashwatch.paths, "app_data_dir", lambda: str(tmp_path))
    monkeypatch.setattr(jobs, "careful", True)
    crashwatch.at_ease()  # somebody chose a speed
    note.unlink()
    assert not jobs.careful and crashwatch.look_back() is None


def test_a_fault_that_ends_the_app_is_written_down(tmp_path):
    """The app ends in the middle of its work with nothing in the log: the next start knows where it was."""
    import os
    import subprocess

    code = ("import faulthandler, json, sys; from familyphotos import crashwatch as c, paths; paths.app_data_dir = lambda: sys.argv[1]; c.note_faults();"
            "print(chr(10).join(c.fault_lines()), flush=True);"
            "paths.write_json(c._file('running.json'), {'at': 1, 'doing': ['printed']});"
            "sys.argv[2] == 'fault' and faulthandler._sigsegv()")

    def run(how):
        return subprocess.run([sys.executable, "-c", code, str(tmp_path), how], capture_output=True, text=True, timeout=60,
                              cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

    first = run("fault")
    assert first.returncode != 0 and first.stdout.strip() == "no"
    again = run("fine")
    assert again.returncode == 0 and "at work: printed" in again.stdout and "most recent call first" in again.stdout
    assert "at work: printed" in run("fine").stdout  # still there for Report problem


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own log and limits")
def test_windows_answers():
    assert isinstance(crashwatch.crashes(), list) and crashwatch.report_lines()
    import subprocess

    code = ("from familyphotos import jobs\nassert jobs.limit_whole_app()\njobs._app_job.most_memory(700_000_000)\n"
            "try:\n    b = bytearray(1_500_000_000)\nexcept MemoryError:\n    print('stopped')\n")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == "stopped", out.stderr
