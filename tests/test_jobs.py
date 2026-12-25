"""Background work: pause, resume, stop, the processor limit, time left, and speech to text."""
import os
import subprocess
import sys
import threading
import time

import pytest

from familyphotos import drives, jobs, search, transcribe
from familyphotos.catalog import Library

from .test_app import env, scan  # noqa: F401  (fixture)


@pytest.fixture(autouse=True)
def appdata(tmp_path, monkeypatch):
    monkeypatch.setenv("FAMILYPHOTOS_DATA", str(tmp_path / "appdata"))
    monkeypatch.setattr(jobs, "_limit", None)
    yield
    # leave no limit or finished jobs behind for other tests
    jobs._limit = None
    with jobs._lock:
        jobs._jobs.clear()


def test_pause_resume_stop_and_time_left():
    job = jobs.register(jobs.Job("t1", "Test"))
    done = []

    def work():
        for i in range(10_000):
            if not job.checkpoint():
                break
            time.sleep(0.002)
            done.append(i)
            job.progress(len(done), 10_000)

    t = threading.Thread(target=work)
    t.start()
    time.sleep(0.5)
    job.pause()
    time.sleep(0.2)
    n = len(done)
    time.sleep(0.4)
    assert len(done) <= n + 1, "a paused job keeps working"
    assert job.status()["state"] == "paused"
    job.resume()
    time.sleep(4)
    assert len(done) > n
    st = job.status()
    assert st["state"] == "working" and st["eta_seconds"] is not None and st["eta_seconds"] > 0
    jobs.action("t1", "stop")
    t.join(5)
    assert not t.is_alive()
    assert any(j["key"] == "t1" for j in jobs.all_status())
    jobs.forget("t1")


def test_processor_limit(monkeypatch):
    monkeypatch.setattr(jobs, "CPUS", 4)
    assert jobs.set_cpu_limit(25) == 25
    assert jobs.share_for(1) == 1.0          # one thread is a quarter of 4 threads
    assert jobs.share_for(2) == 0.5
    assert jobs.threads_for_program() == 1
    assert jobs.set_cpu_limit(5) == 10       # never below 10%
    monkeypatch.setattr(jobs, "_limit", None)
    assert jobs.cpu_limit() == 10, "the limit is remembered on this computer"
    jobs.set_cpu_limit(100)
    assert jobs.threads_for_program() == 4
    # a throttled job naps between pieces of work so it stays under its share
    monkeypatch.setattr(jobs, "CPUS", 1)
    jobs.set_cpu_limit(50)
    job = jobs.Job("t2", "Test")
    job.checkpoint()
    t0 = time.monotonic()
    busy_until = t0 + 0.2
    while time.monotonic() < busy_until:
        pass
    job.checkpoint()
    assert time.monotonic() - t0 >= 0.35


BUSY = "import time\nt=time.time()\nwhile time.time()-t<30: pass\n"


def test_programs_pause_and_stop():
    """A program run for a job is held on pause and killed on stop (Windows: job object with a CPU cap)."""
    job = jobs.Job("t3", "Test")
    jobs.set_cpu_limit(50)
    result = {}

    def go():
        try:
            result["code"] = jobs.run([sys.executable, "-c", BUSY], job)
        except jobs.Stopped:
            result["stopped"] = True

    t = threading.Thread(target=go)
    t.start()
    time.sleep(1.0)
    job.pause()
    time.sleep(0.6)
    if sys.platform.startswith("linux"):
        out = subprocess.run(["ps", "-o", "stat=", "--ppid", str(os.getpid())], capture_output=True, text=True).stdout
        assert "T" in out, out
    jobs.set_cpu_limit(30)  # changing the limit while it runs is fine
    job.resume()
    time.sleep(0.5)
    job.cancel()
    t.join(10)
    assert result.get("stopped") and not t.is_alive()
    assert jobs.run([sys.executable, "-c", "print('hi')"], jobs.Job("t4", "Test")) == 0


# ------------------------------------------------------------------ speech to text
def _video(ff, path, secs):
    subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=duration={secs}:size=160x120:rate=5",
                    "-f", "lavfi", "-i", f"sine=frequency=440:duration={secs}", "-shortest",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", path], check=True)


def _fake_engine(calls, stop_after=None, job_box=None):
    def engine(wav, out_base, prompt, job, on_pct):
        import wave
        with wave.open(wav) as w:
            ms = int(w.getnframes() / w.getframerate() * 1000)
        calls.append((ms, prompt))
        on_pct(0.5)
        if stop_after is not None and len(calls) >= stop_after:
            job.cancel()
        return [(0, ms, f"happy birthday piece {len(calls)}"), (ms - 10, ms, "[BLANK_AUDIO]")][:1]
    return engine


@pytest.fixture()
def speech_lib(env, tmp_path, monkeypatch):  # noqa: F811
    from familyphotos.scanner import find_ffmpeg

    ff = find_ffmpeg()
    if not ff:
        pytest.skip("no ffmpeg here")
    vids = os.path.join(env, "Videos", "Tapes")
    os.makedirs(vids, exist_ok=True)
    _video(ff, os.path.join(vids, "Family - 3 of 42 (1997).mp4"), 4)
    _video(ff, os.path.join(vids, "Family - 5 of 42.mp4"), 12)
    script = tmp_path / "PhotoCatalog"
    (script / "transcripts").mkdir(parents=True)
    (script / "transcripts" / "03.csv").write_text('start,end,text\n0,1500," Merry Christmas everyone"\n1500,3000," [BLANK_AUDIO]"\n')
    (script / "transcripts" / "03.done").write_text("")
    monkeypatch.setenv("FAMILYPHOTOS_SCRIPT_DIR", str(script))
    monkeypatch.setattr(transcribe, "CHUNK_SECONDS", 5)
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    scan(lib)
    return lib


def _pid(lib, name):
    return lib.conn().execute("SELECT id FROM photos WHERE filename=?", (name,)).fetchone()[0]


def test_transcribe_resumes_and_imports_the_old_script(speech_lib, monkeypatch):
    lib = speech_lib
    assert transcribe.import_script(lib) == 1
    tape3, tape5 = _pid(lib, "Family - 3 of 42 (1997).mp4"), _pid(lib, "Family - 5 of 42.mp4")
    assert [s["text"] for s in transcribe.segments(lib, tape3)] == ["Merry Christmas everyone"]
    assert transcribe.progress_of(lib, tape3)["source"] == "script"
    assert transcribe.import_script(lib) == 0, "imported once"

    # first run is stopped after one 5-second piece: that piece is kept
    calls = []
    monkeypatch.setattr(transcribe, "ENGINE", _fake_engine(calls, stop_after=1))
    job = transcribe.TranscribeJob(lib).start()
    job.thread.join(60)
    assert job.state == "stopped", job.status()
    assert lib.meta_get("transcribe_state") == "stopped"
    p = transcribe.progress_of(lib, tape5)
    assert p["state"] == "partial" and p["done_ms"] == 5000 and 11_000 < p["duration_ms"] < 13_000
    assert len(transcribe.segments(lib, tape5)) == 1

    # the next run carries on at 5 s, not from the start
    calls.clear()
    monkeypatch.setattr(transcribe, "ENGINE", _fake_engine(calls))
    job = transcribe.TranscribeJob(lib).start()
    job.thread.join(60)
    assert job.state == "done", job.status()
    assert len(calls) == 2 and calls[0][0] == 5000 and calls[1][0] < 3000
    segs = transcribe.segments(lib, tape5)
    assert [s["start_ms"] for s in segs] == [0, 5000, 10000]
    assert all("[BLANK" not in s["text"] for s in segs)
    assert transcribe.progress_of(lib, tape5)["state"] == "done"
    assert job.status()["eta_seconds"] is None and job.done == pytest.approx(job.total, abs=0.6)
    srts = os.listdir(os.path.join(lib.lib_dir, "transcripts"))
    assert len(srts) == 2 and all(f.endswith(".srt") for f in srts)
    with open(os.path.join(lib.lib_dir, "transcripts", next(f for f in srts if "5 of 42" in f)), encoding="utf-8") as f:
        assert "00:00:05,000 -->" in f.read()
    assert lib.meta_get("transcribe_state") == "done"

    # what was said is searchable, and the videos themselves were never touched
    ids = {it["id"] for it in search.find_photos(lib, {"q": ["birthday piece"]})["items"]}
    assert ids == {tape5}
    assert {it["id"] for it in search.find_photos(lib, {"q": ["merry christmas"]})["items"]} == {tape3}
    s = transcribe.summary(lib)
    assert s["done"] == 2 and s["lines"] == 4
    again = transcribe.TranscribeJob(lib).start()
    again.thread.join(30)
    assert again.state == "done" and again.total == 0


def test_transcribe_pause_holds_in_place(speech_lib, monkeypatch):
    lib = speech_lib
    calls = []
    gate = threading.Event()

    def engine(wav, out_base, prompt, job, on_pct):
        calls.append(1)
        job.pause()
        gate.set()
        return [(0, 1000, "hello")]

    monkeypatch.setattr(transcribe, "ENGINE", engine)
    job = transcribe.TranscribeJob(lib).start()
    assert gate.wait(30)
    time.sleep(1.5)
    assert len(calls) == 1 and job.status()["state"] == "paused"
    assert lib.meta_get("transcribe_state") == "paused", "a paused run comes back paused after a restart"
    monkeypatch.setattr(transcribe, "ENGINE", _fake_engine([]))
    job.resume()
    job.thread.join(60)
    assert job.state == "done"


def test_transcribe_api(speech_lib, monkeypatch):
    from familyphotos import server

    lib = speech_lib
    monkeypatch.setattr(transcribe, "ENGINE", _fake_engine([]))
    monkeypatch.setattr(server.STATE, "lib", lib)
    st = server.transcribe_status()
    assert st["setup"]["installed"] and st["summary"]["script_done"] == 1 and st["job"] is None
    r = server.start_transcribe()
    assert r["imported"] == 1
    server.STATE.transcribe.thread.join(60)
    st = server.transcribe_status()
    assert st["job"]["state"] == "done" and st["summary"]["done"] == 2
    seg = transcribe.segments(lib, _pid(lib, "Family - 5 of 42.mp4"))
    assert seg and seg[0]["text"].startswith("happy birthday")
    server.STATE.transcribe = None


def test_script_check_does_not_find_itself(tmp_path, monkeypatch):
    """Nothing is running here, so the check must say so (on Windows it must not count its own query)."""
    monkeypatch.setenv("FAMILYPHOTOS_SCRIPT_DIR", str(tmp_path))
    assert transcribe.script_running() is False


def _stop_usage_reader():
    """A page an earlier test opened may have left the reader asleep for its usual 2 seconds: let it stop first."""
    jobs._usage_seen[0] = float("-inf")
    end = time.monotonic() + 10
    while jobs._usage_thread and time.monotonic() < end:
        time.sleep(0.05)
    assert not jobs._usage_thread


def test_live_processor_use(monkeypatch):
    """The Activity panel's processor reading: the app's share of the whole computer since the last look."""
    _stop_usage_reader()
    monkeypatch.setattr(jobs, "CPUS", 2)
    jobs._cpu_cache.clear()
    clock = iter([10.0, 12.0, 12.5])
    used = iter([1.0, 3.0])
    # every thread shares this clock: one an earlier test left running must not use up its readings
    me, real = threading.get_ident(), time.monotonic
    monkeypatch.setattr(jobs.time, "monotonic", lambda: next(clock) if threading.get_ident() == me else real())
    monkeypatch.setattr(jobs, "app_cpu_seconds", lambda: next(used))
    assert jobs.cpu_status()["app_pct"] is None, "nothing to compare with yet"
    assert jobs.cpu_status()["app_pct"] == 50.0, "2 s of processor time in 2 s on 2 threads is half"
    assert jobs.cpu_status()["app_pct"] == 50.0, "looked at again within a second: the same reading"
    jobs._cpu_cache.clear()


def test_the_browser_is_not_counted_as_the_app(monkeypatch):
    """Everything the app started counted, the browser showing its pages too: 23% in Activity, 11% in Task Manager."""
    class Program:
        pid = 1

        def poll(self):
            return None

    monkeypatch.setattr(jobs, "_programs", {Program()})
    monkeypatch.setattr(jobs, "_proc_cpu_seconds", lambda pid: 100.0)
    monkeypatch.setattr(jobs, "_app_job", object())  # the whole-app job is there, and isn't asked
    assert 100.0 <= jobs.app_cpu_seconds() <= 100.0 + time.process_time()


def test_real_processor_time_counts_up():
    jobs._cpu_cache.clear()
    a = jobs.app_cpu_seconds()
    # Windows counts processor time in 15.6 ms steps, so one short burst of work can read the same:
    # keep working (up to a few seconds) until the count moves on
    import time

    end = time.monotonic() + 5
    while jobs.app_cpu_seconds() <= a and time.monotonic() < end:
        sum(i * i for i in range(300_000))
    assert jobs.app_cpu_seconds() > a
    assert jobs._proc_cpu_seconds(os.getpid()) >= 0


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_usage_readings_start_again_after_one_went_wrong(monkeypatch):
    _stop_usage_reader()
    monkeypatch.setattr(jobs, "USAGE_EVERY", 0.01)
    with monkeypatch.context() as m:
        m.setattr(jobs, "cpu_status", lambda: 1 / 0)
        jobs.usage_history()
        _stop_usage_reader()
    jobs._usage.clear()
    end = time.monotonic() + 10
    while not jobs.usage_history()["cpu"] and time.monotonic() < end:
        time.sleep(0.02)
    assert jobs.usage_history()["cpu"]
    _stop_usage_reader()
    jobs._usage.clear()


def test_usage_history_is_kept_while_looked_at(monkeypatch):
    _stop_usage_reader()
    monkeypatch.setattr(jobs, "USAGE_EVERY", 0.01)
    jobs._usage.clear()
    first = jobs.usage_history()
    assert set(first) == {"every", "ago", "cpu", "memory"}
    time.sleep(0.3)
    h = jobs.usage_history()
    assert 1 <= len(h["cpu"]) <= jobs.USAGE_POINTS and len(h["cpu"]) == len(h["memory"]) == len(h["ago"])
    assert h["ago"] == sorted(h["ago"], reverse=True) and 0 <= h["ago"][-1] <= h["ago"][0] < 30, "how old each reading is, oldest first"
    assert len(jobs._usage_thread) == 1, "one reader, however often the panel asks"
    jobs._usage_seen[0] = float("-inf")  # nobody looking: the reader stops
    time.sleep(0.2)
    assert not jobs._usage_thread
