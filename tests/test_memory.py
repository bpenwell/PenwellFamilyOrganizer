"""Memory: work that reads ahead stays bounded, and long jobs back off when memory is tight."""
import json
import subprocess
import sys
import threading
import time

import pytest

from familyphotos import faces, jobs, thumbcache
from familyphotos.catalog import Library
from familyphotos.faces import FaceJob

from .test_app import call, env, lib, server  # noqa: F401  (fixtures)
from .test_faces import FakeEngine


@pytest.fixture(autouse=True)
def appdata(tmp_path, monkeypatch):
    monkeypatch.setenv("FAMILYPHOTOS_DATA", str(tmp_path / "appdata"))
    monkeypatch.setattr(jobs, "_limit", None)
    monkeypatch.setattr(jobs, "_mem_limit", None)
    jobs._mem_cache.clear()
    yield
    jobs._mem_cache.clear()
    with jobs._lock:
        jobs._jobs.clear()


def _outstanding(ahead, tight=False, monkeypatch=None):
    """Most items read but not yet used at any moment, with a slow consumer."""
    if tight:
        monkeypatch.setattr(jobs, "memory_tight", lambda: True)
    lock = threading.Lock()
    state = {"live": 0, "peak": 0}

    def read(i):
        with lock:
            state["live"] += 1
            state["peak"] = max(state["peak"], state["live"])
        return i

    got = []
    for i in jobs.prefetch(read, range(40), workers=3, ahead=ahead):
        time.sleep(0.005)  # the slow step (the face detector)
        got.append(i)
        with lock:
            state["live"] -= 1
    assert got == list(range(40)), "results come back in order, like pool.map"
    return state["peak"]


def test_prefetch_reads_only_a_few_ahead(monkeypatch):
    # ThreadPoolExecutor.map would read all 40 before the first one is used
    assert _outstanding(3) <= 3
    assert _outstanding(3, tight=True, monkeypatch=monkeypatch) == 1


def test_face_finding_keeps_few_pictures_in_memory(lib, monkeypatch):
    real = faces.load_for_faces
    lock = threading.Lock()
    state = {"live": 0, "peak": 0}

    class Tracked:
        """Counts decoded pictures that are still open."""

        def __init__(self, img):
            self.img = img
            self.size = img.size

        def close(self):
            with lock:
                state["live"] -= 1
            self.img.close()

        def __getattr__(self, k):
            return getattr(self.img, k)

    def load(lib_, row):
        img, src = real(lib_, row)
        if img is None:
            return img, src
        with lock:
            state["live"] += 1
            state["peak"] = max(state["peak"], state["live"])
        return Tracked(img), src

    class Slow(FakeEngine):
        def analyze(self, img, hint=""):
            time.sleep(0.03)
            return super().analyze(img.img, hint)

    monkeypatch.setattr(faces, "load_for_faces", load)
    job = FaceJob(Library(lib.drive_root, lib.lib_dir), engine_factory=Slow).start()
    job._thread.join(60)
    assert job.state == "done", job.message
    assert job.done >= 8
    assert state["peak"] <= faces.READ_AHEAD + 1
    assert state["live"] == 0, "every decoded picture is let go after its faces are found"


def test_memory_status_and_app_limit(monkeypatch):
    GB = 1024 ** 3
    monkeypatch.setattr(jobs, "_read_system_memory", lambda: (16 * GB, 10 * GB))
    monkeypatch.setattr(jobs, "_rss", lambda pid=None: 2 * GB)
    st = jobs.memory_status()
    assert st["computer_pct"] == 37.5 and not st["tight"]
    assert jobs.set_mem_limit(10) == 10    # 1.6 GB of 16
    st = jobs.memory_status()
    assert st["tight"] and "its memory limit" in st["note"]
    monkeypatch.setattr(jobs, "_mem_limit", None)
    assert jobs.mem_limit() == 10, "the limit is remembered on this computer"
    jobs.set_mem_limit(100)
    assert not jobs.memory_status()["tight"]
    # the computer itself nearly full counts too, whatever the app uses
    monkeypatch.setattr(jobs, "_read_system_memory", lambda: (16 * GB, 1 * GB))
    jobs._mem_cache.clear()
    st = jobs.memory_status()
    assert st["tight"] and "94% full" in st["note"]


def test_a_reading_from_before_a_new_limit_isnt_kept(monkeypatch):
    """A job was measuring while somebody picked another limit: the next look goes by the new one."""
    GB = 1024 ** 3
    monkeypatch.setattr(jobs, "_rss", lambda pid=None: 2 * GB)

    def meanwhile():
        monkeypatch.setattr(jobs, "_read_system_memory", lambda: (16 * GB, 10 * GB))
        jobs.set_mem_limit(10)
        return 16 * GB, 10 * GB
    monkeypatch.setattr(jobs, "_read_system_memory", meanwhile)
    jobs._measure_again()
    try:
        assert not jobs.memory_status()["tight"]
        assert jobs.memory_status()["tight"]
    finally:
        jobs.set_mem_limit(100)


def test_tight_memory_frees_caches_and_shows_a_note(monkeypatch):
    monkeypatch.setattr(jobs, "MEM_WAIT", 0.3)
    tight = {"on": True}

    def status():
        return {"tight": tight["on"], "note": "This computer's memory is 94% full, so tasks are going slower."
                if tight["on"] else "", "computer_pct": 94 if tight["on"] else 50}

    monkeypatch.setattr(jobs, "memory_status", status)
    thumbcache.MEM.put("x", b"1234")
    job = jobs.Job("memtest", "Test")
    t0 = time.monotonic()
    assert job.checkpoint()
    assert time.monotonic() - t0 >= 0.25, "goes slower while memory is tight"
    assert len(thumbcache.MEM) == 0, "the picture cache gives its memory back"
    assert "94% full" in job.status()["memory_note"]
    tight["on"] = False
    assert job.checkpoint()
    assert job.status()["memory_note"] == ""


def _json(server, path, body=None):
    code, data, _ = call(server, path, body)
    assert code == 200, data
    return json.loads(data)


def test_limits_api(server, monkeypatch):
    st = _json(server, "/api/jobs")
    assert st["memory"]["limit"] == jobs.DEFAULT_MEM_LIMIT
    assert "whole_app" in st
    assert _json(server, "/api/jobs/mem-limit", {"limit": 30})["limit"] == 30
    assert _json(server, "/api/jobs")["memory"]["limit"] == 30


def test_the_app_knows_how_much_memory_it_uses():
    """Always 0 on Windows once: Activity said "0.0 GB" and the memory limit never did anything."""
    assert jobs._rss() > 10 * 1024 ** 2
    child = subprocess.Popen([sys.executable, "-c", "import time; print(1, flush=True); time.sleep(30)"], stdout=subprocess.PIPE)
    try:
        child.stdout.readline()
        assert jobs._rss(child.pid) > 1024 ** 2
    finally:
        child.kill()
        child.wait()
    st = jobs.memory_status()
    assert st["app_bytes"] > 0 and st["app_pct"] is not None


def test_a_reading_stays_whole_while_another_thread_measures_again(monkeypatch):
    """`/api/jobs` failed now and then when a job emptied the reading it was in the middle of (the Activity window stayed empty)."""
    monkeypatch.setattr(jobs, "MEM_WAIT", 0.0)
    monkeypatch.setattr(jobs, "MEM_WAIT_EVERY", 0.0)
    monkeypatch.setattr(jobs, "MEM_HIGH", 0)  # always tight
    monkeypatch.setattr(jobs, "free_memory", lambda: None)
    held, cpu = jobs.memory_status(), jobs.cpu_status()
    was, cpu_was = dict(held), dict(cpu)
    ctl = jobs.Job("t", "t")
    t = threading.Thread(target=lambda: [ctl.ease_memory() for _ in range(20)])
    t.start()
    t.join(20)
    time.sleep(1.1)
    jobs.cpu_status()
    assert held == was and cpu == cpu_was
    assert jobs.memory_status() is not held
