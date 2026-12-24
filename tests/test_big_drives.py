"""A very big drive: background work keeps its memory small, says honestly how long it takes, and works things out once."""
import os
import shutil
import threading
import time

import pytest

from familyphotos import bestshot, dupes, jobs
from familyphotos import server as srv_mod

from .test_app import env, lib, scan  # noqa: F401  (fixtures)


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setenv("FAMILYPHOTOS_DATA", str(tmp_path / "appdata"))
    monkeypatch.setattr(jobs, "_limit", None)
    srv_mod._cache.clear()
    srv_mod._slow_last.clear()
    jobs._mem_cache.clear()
    yield
    srv_mod._cache.clear()
    srv_mod._slow_last.clear()
    jobs._mem_cache.clear()


def test_an_answer_replaces_the_old_one(lib):
    """Every save of a background job used to leave another copy of the whole duplicates list in memory."""
    for i in range(8):
        lib.meta_set("bench", i)  # what a background job does all the time
        srv_mod._dupes(lib)
    for kept in (srv_mod._cache, srv_mod._slow_last):  # (a check of the test before may still be finishing its own library)
        assert len([k for k in list(kept) if k[0] == lib.db_path]) == 1


def test_a_slow_answer_is_worked_out_once_for_everyone(lib, monkeypatch):
    monkeypatch.setattr(srv_mod, "_busy_writing", lambda: True)
    calls = []

    def slow():
        calls.append(1)
        lib.meta_set("bench", len(calls))  # a job saves meanwhile
        time.sleep(0.4)
        lib.close()
        return {"groups": []}

    got = []
    threads = [threading.Thread(target=lambda: got.append(srv_mod._cached(lib, "dupes", "u", slow))) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert len(got) == 5 and len(calls) == 1
    assert not srv_mod._working_out


def test_photos_a_scan_brought_show_in_the_duplicates_at_once(env, lib, monkeypatch):  # noqa: F811
    """The checks after a scan keep saving for hours; the list from before the scan must not stand in for the new one."""
    monkeypatch.setattr(srv_mod, "_busy_writing", lambda: True)
    before = srv_mod._dupes(lib)
    lib.meta_set("bench", 1)
    assert srv_mod._dupes(lib) is before  # a job that saves doesn't start it over
    shutil.copy(os.path.join(env, "Pictures", "Maine", "IMG_1001.jpg"), os.path.join(env, "Pictures", "IMG_1001 (2).jpg"))
    scan(lib)
    new = {r["id"] for r in lib.conn().execute("SELECT id FROM photos WHERE path LIKE '%IMG_1001 (2).jpg'")}
    assert new and new <= {i["id"] for g in srv_mod._dupes(lib)["groups"] for i in g["items"]}


def test_a_question_that_fails_does_not_lock_out_the_next(lib):
    with pytest.raises(ZeroDivisionError):
        srv_mod._cached(lib, "dupes", "u", lambda: 1 / 0)
    assert srv_mod._cached(lib, "dupes", "u", lambda: 5) == 5


def _tight(monkeypatch):
    monkeypatch.setattr(jobs, "MEM_WAIT", 0.3)
    monkeypatch.setattr(jobs, "memory_status", lambda: {"tight": True, "note": "full", "computer_pct": 94})


def test_full_memory_does_not_stop_the_work_between_every_two_faces(monkeypatch):
    _tight(monkeypatch)
    emptied = []
    monkeypatch.setattr(jobs, "free_memory", lambda: emptied.append(1))
    job = jobs.Job("t", "T")
    t0 = time.monotonic()
    for _ in range(100):
        assert job.checkpoint()
    assert len(emptied) == 1 and time.monotonic() - t0 < 1.5  # 100 waits would be 30 seconds
    assert job.status()["memory_note"] == "full"


def test_time_left_counts_the_waits_and_grows_when_nothing_moves(monkeypatch):
    _tight(monkeypatch)
    job = jobs.Job("t", "T")
    before = job.active_seconds()
    job.checkpoint()
    assert job.active_seconds() - before >= 0.25  # waiting for memory is part of how long it takes
    clock = [100.0]
    monkeypatch.setattr(job, "active_seconds", lambda: clock[0])
    job.progress(0, 100)
    clock[0] = 110.0
    job.progress(10, 100)
    first = job.eta()
    assert first == pytest.approx(90)
    clock[0] = 150.0  # stuck for 40 seconds
    assert job.eta() == pytest.approx(450)


def test_spread_keeps_order_and_follows_the_limit(monkeypatch):
    monkeypatch.setattr(jobs, "CPUS", 8)
    monkeypatch.setattr(jobs, "memory_tight", lambda: False)
    lock, state = threading.Lock(), {"now": 0, "most": 0}

    def work(i):
        with lock:
            state["now"] += 1
            state["most"] = max(state["most"], state["now"])
        time.sleep(0.01)
        with lock:
            state["now"] -= 1
        return i

    for limit, cores in ((25, 2), (50, 4), (100, 7)):
        monkeypatch.setattr(jobs, "_limit", limit)
        state["most"] = 0
        assert jobs.workers() == cores
        assert list(jobs.spread(work, range(40))) == list(range(40))
        assert 1 < state["most"] <= cores
    monkeypatch.setattr(jobs, "CPUS", 1)
    assert jobs.workers() == 1


def test_only_photos_with_a_copy_are_read_whole(lib, monkeypatch):
    whole = []
    real = dupes._look_alike_sets

    def spy(lib_, by_id, reps, looks=None, load=None, *more):
        out = real(lib_, by_id, reps, looks, load, *more)
        whole.append((len(by_id), len(looks.ids)))
        return out

    monkeypatch.setattr(dupes, "_look_alike_sets", spy)
    heard = []
    dupes.find_groups(lib, progress=lambda done, total: heard.append(done / total))
    assert heard == sorted(heard) and heard[-1] >= 0.8  # how far it is only ever goes up
    n = lib.conn().execute("SELECT COUNT(*) FROM photos WHERE status!='missing' AND kind IN ('photo','video')").fetchone()[0]
    assert 0 < whole[0][0] < n


def test_the_best_shot_check_rates_every_face(lib, monkeypatch):
    c = lib.conn()
    bestshot.ensure_schema(c)
    pids = [r[0] for r in c.execute("SELECT id FROM photos WHERE kind='photo' AND thumb IS NOT NULL LIMIT 4")]
    for pid in pids:
        for k in range(3):
            c.execute("INSERT INTO faces(photo_id, x, y, w, h, score, status) VALUES (?,?,0.2,0.3,0.3,0.9,'ok')", (pid, 0.1 * k))
    c.commit()
    sets = {"groups": [{"tier": "similar", "items": [{"id": p, "kind": "photo"} for p in pids]}]}
    r = bestshot.Rater(lib, sets=lambda _lib: sets).start()
    r.thread.join(60)
    assert r.state == "done" and r.done == r.total == 12
    assert c.execute("SELECT COUNT(*) FROM face_quality").fetchone()[0] == 12


def test_the_counts_are_only_old_while_a_job_is_saving(lib, monkeypatch):
    """A check that waits for its turn saves nothing, so it's no reason to show the counts from before a change."""
    from types import SimpleNamespace

    srv_mod._summary_last.clear()
    monkeypatch.setattr(srv_mod.STATE, "scan", None)
    monkeypatch.setattr(srv_mod.STATE, "faces", None)
    for name in ("posters", "looks", "sharp"):
        monkeypatch.setattr(srv_mod.STATE, name, None)
    monkeypatch.setattr(srv_mod.STATE, "bestshot", SimpleNamespace(state="starting"))
    n = [0]
    monkeypatch.setattr(type(lib), "describe", lambda self: n.__setitem__(0, n[0] + 1) or n[0])
    assert srv_mod.library_summary(lib) == 1
    lib.meta_set("bench", 1)
    assert srv_mod.library_summary(lib) == 2
    srv_mod.STATE.bestshot.state = "working"
    lib.meta_set("bench", 2)
    assert srv_mod.library_summary(lib) == 2  # its own saves don't start the counts over at every look
    with srv_mod._bump_after():
        lib.meta_set("bench", 3)
    assert srv_mod.library_summary(lib) == 3  # the family's own change always shows
    srv_mod._summary_last.clear()
