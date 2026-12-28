"""Progress opens quickly: the catalog is read ahead, the numbers are kept ready lightly (ready.py), and each part of the page comes in by itself."""
import os
import re
import threading
import time

from familyphotos import faces, lineage, progress, ready, server as srv_mod

from .test_app import env, lib  # noqa: F401  (fixtures)
from .test_birthdays import album, playwright  # noqa: F401  (fixture)
from .test_progress import _add, _delete, ids, page  # noqa: F401  (fixture)
from .test_ui import app_url  # noqa: F401  (fixture)


def _busy_library(lib, album):  # noqa: F811
    c = lib.conn()
    progress.begin(lib)
    album("2019-05-01", "Theo", "Sam")
    album("2020-05-01", "Theo", source="user")
    some = ids(lib)
    faces.ensure_schema(c)
    for pid, src in zip(some, ("user", "auto", "suggested", "auto")):
        c.execute("INSERT INTO faces(photo_id, x, y, w, h, person, person_source, status) VALUES (?,0,0,.1,.1,'Theo',?,'ok')", (pid, src))
    _add(lib, "1.jpg")
    _delete(lib, some[4], some[5])
    _delete(lib, some[5], None)
    lineage.record(lib, some[3], f"archive (kept {some[0]})", "x")
    c.execute("UPDATE photos SET status='archived', archived_at='2999-01-01' WHERE id=?", (some[3],))
    c.commit()


def test_the_indexes_change_no_number(lib, album):  # noqa: F811
    _busy_library(lib, album)
    c = lib.conn()
    before = progress.page(lib), progress.people(lib), progress.worked(lib)
    assert before[0]["done"]["faces_app"] == 1 and before[0]["done"]["copies"] == 2 and before[0]["story"]["deleted"] == 2
    progress.make_indexes(c)
    names = {ix.split()[0] for some in progress.INDEXES.values() for ix in some}
    assert names <= {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert (progress.page(lib), progress.people(lib), progress.worked(lib)) == before
    progress.make_indexes(c)  # again: nothing to do


def test_the_numbers_never_read_the_big_tables(lib, album):  # noqa: F811
    """With the indexes, no count goes through a whole table: that is what took a hard disk half a minute."""
    _busy_library(lib, album)
    c = lib.conn()
    progress.make_indexes(c)
    asked = []
    c.set_trace_callback(asked.append)
    progress.page(lib)
    c.set_trace_callback(None)
    plans = [r[3] for sql in asked if sql.startswith("SELECT") for r in c.execute("EXPLAIN QUERY PLAN " + sql)]
    assert any("ix_photos_counts" in p for p in plans) and any("ix_changes_deleted" in p for p in plans)
    big = [p for p in plans if re.match(r"SCAN (photos|p|faces|f|file_changes|origins|o)\b", p) and "COVERING INDEX" not in p]
    assert not big


def test_the_index_is_never_taken_for_a_status(lib):  # noqa: F811
    """Beginning with `status`, it would be used for "status='ok'", and the photos looked up one by one."""
    progress.make_indexes(lib.conn())
    plan = [r[3] for r in lib.conn().execute("EXPLAIN QUERY PLAN SELECT * FROM photos WHERE status='ok' AND kind='photo' ORDER BY taken_at")]
    assert not any("ix_photos_counts" in p for p in plan)


def test_the_catalog_is_read_once_from_front_to_back(lib, monkeypatch):  # noqa: F811
    size = os.path.getsize(lib.db_path)
    assert ready.read_ahead(lib.db_path) == size
    lib.meta_set("x", 1)  # the locks of this process are still there
    monkeypatch.setattr(ready, "_room", lambda: 0)  # no memory to spare
    assert ready.read_ahead(lib.db_path) == 0
    stop = threading.Event()
    stop.set()
    monkeypatch.undo()
    assert ready.read_ahead(lib.db_path, stop) == 0


def _wait(what, seconds=20):
    until = time.monotonic() + seconds
    while not what():
        assert time.monotonic() < until
        time.sleep(0.02)


def test_it_counts_ahead_and_rests(lib, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ready, "BY_ITSELF", True)
    monkeypatch.setattr(ready, "QUIET", 0.0)
    monkeypatch.setattr(ready, "REST", 0.1)
    monkeypatch.setattr(ready, "SHARE", 5)
    ran, busy = [], [True]

    def work(own):
        assert own.db_path == lib.db_path and own is not lib
        ran.append(time.monotonic())
        time.sleep(0.1)
    r = ready.Ready(lib, (work,), busy=lambda: busy[0]).start()
    try:
        time.sleep(0.3)
        assert not ran  # photos are being moved: later
        busy[0] = False
        _wait(lambda: len(ran) >= 3)
        assert min(b - a for a, b in zip(ran, ran[1:])) >= 0.5  # five times as long as it took
    finally:
        r.stop.set()
        r.thread.join(10)
    assert not r.thread.is_alive()


def test_what_was_counted_ahead_is_what_the_page_gets(lib, monkeypatch):  # noqa: F811
    monkeypatch.setattr(srv_mod.STATE, "lib", lib)
    r = ready.Ready(lib, (srv_mod._progress_page, srv_mod._progress_people))
    counted, page_ = [], progress.page
    monkeypatch.setattr(progress, "page", lambda x: counted.append(1) or page_(x))
    r.once()
    r.once()  # nothing was saved since: nothing is counted
    assert srv_mod._progress_page(lib) == page_(lib) and len(counted) == 1
    lib.meta_set("x", time.time())
    r.once()
    assert len(counted) == 2


def test_each_part_of_the_page_comes_by_itself(page):  # noqa: F811
    """The slow answers don't hold up the quick one, and the page is there before any of them."""
    lib = srv_mod.STATE.require_lib()  # noqa: F811
    lib.set_tag(ids(lib)[0], "People", "Theo", "user")
    lib.conn().commit()
    held = {}
    for what in ("**/api/progress", "**/api/progress/people", "**/api/manage"):
        page.route(what, lambda route, _request, what=what: held.__setitem__(what, route))
    page.goto(page.url0 + "#/manage?tool=progress")
    page.wait_for_selector(".prog-story[aria-busy]")
    assert page.locator(".prog [aria-busy]").count() == 5  # every part has its place
    _wait_page(page, lambda: "**/api/progress" in held)
    held["**/api/progress"].continue_()
    page.wait_for_selector(".prog-story:not([aria-busy])")
    assert str(progress.story(lib)["now"]) in page.inner_text(".prog-now")
    assert page.locator(".prog-left[aria-busy]").count() == page.locator(".prog-people[aria-busy]").count() == 1
    _wait_page(page, lambda: "**/api/progress/people" in held)
    held["**/api/progress/people"].continue_()
    page.wait_for_selector(".prog-people .prog-prints img")
    _wait_page(page, lambda: "**/api/manage" in held)
    page.unroute("**/api/manage")
    held["**/api/manage"].continue_()
    page.wait_for_selector(".prog-left li")
    assert not page.locator(".prog [aria-busy]").count() and not page.errors


def _wait_page(page, what):  # noqa: F811
    for _ in range(400):
        if what():
            return
        page.wait_for_timeout(25)
    raise AssertionError("the page never asked")
