"""Manage › Family folders: only family folders are in the library and in what leaves the drive."""
import hashlib
import json
import os
import sqlite3
import threading

import pytest

from familyphotos import clone, drives, labels
from familyphotos.catalog import Library
from familyphotos.scanner import ScanJob, pick_folders, picked_folders

from . import messy_drive
from .test_app import call, scan
from .test_clone import _files, _run
from .sample_drive import _img
from .test_import_drive import _until

A = "Archive 2020"


@pytest.fixture()
def lib(tmp_path, monkeypatch):
    from familyphotos import server as srv_mod

    root, gift = tmp_path / "drive", tmp_path / "gift"
    gift.mkdir()
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", os.pathsep.join([str(root), str(gift)]))
    monkeypatch.setenv("FAMILYPHOTOS_DATA", str(tmp_path / "app"))
    monkeypatch.setenv("FAMILYPHOTOS_NO_UPDATE_CHECK", "1")
    messy_drive.build(str(root))
    d = next(x for x in drives.list_drives() if x["root"] == str(root))
    out = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    out.gift = str(gift)
    scan(out)
    srv_mod.STATE.__init__()
    srv_mod.open_library(d["volume_id"])
    srv = srv_mod.make_server(0)
    import threading

    threading.Thread(target=srv.serve_forever, daemon=True).start()
    out.url = f"http://127.0.0.1:{srv.server_address[1]}"
    out.state = srv_mod.STATE
    yield out
    srv.shutdown()
    srv.server_close()
    for job in (srv_mod.STATE.warmer, srv_mod.STATE.posters, srv_mod.STATE.looks):
        if job:
            job.stop.set()


def live(lib):
    return {r[0] for r in lib.conn().execute("SELECT path FROM photos WHERE status NOT IN ('missing','archived')")}


def say(lib, path, label, status=200):
    st, raw, _ = call(lib.url, "/api/folder-labels", {"path": path, "label": label})
    assert st == status, raw
    if status == 200 and label == "family" and json.loads(raw)["scan"]:  # (nothing to read when it was in the library already)
        _until(lambda: lib.state.scan.state in ("done", "error"))
        assert lib.state.scan.state == "done"


def rescan(lib, **body):
    st, raw, _ = call(lib.url, "/api/scan", {"volume_id": lib.state.drive["volume_id"], **body})
    if st == 200:
        _until(lambda: lib.state.scan.state in ("done", "error"))
    return st


def family_files(root):
    """Every file but the app's own, byte for byte."""
    return {p: hashlib.sha1(open(os.path.join(root, p), "rb").read()).hexdigest() for p in _files(root) if not p.startswith(drives.LIB_DIR)}


def test_a_label_takes_a_folder_out_and_family_brings_it_back(lib):
    before, files = live(lib), family_files(lib.drive_root)
    pid = lib.conn().execute("SELECT id FROM photos WHERE path LIKE '%tower.jpg'").fetchone()[0]
    lib.conn().execute("INSERT INTO tags(grp, name) VALUES ('Things', 'antenna')")
    lib.conn().execute("INSERT INTO photo_tags(photo_id, tag_id, source) SELECT ?, id, 'user' FROM tags WHERE name='antenna'", (pid,))
    lib.conn().commit()
    for label in ("work", "private"):
        say(lib, f"{A}/Acme Radio", label)
        assert live(lib) == {p for p in before if not p.startswith(f"{A}/Acme Radio/")}
        assert rescan(lib) == 200  # Scan for new photos keeps to it
        assert live(lib) == {p for p in before if not p.startswith(f"{A}/Acme Radio/")}
        say(lib, f"{A}/Acme Radio", "family")
        assert live(lib) == before
        r = lib.conn().execute("SELECT id, thumb FROM photos WHERE path LIKE '%tower.jpg'").fetchone()
        assert r["id"] == pid and os.path.isfile(os.path.join(lib.lib_dir, r["thumb"]))
        assert lib.conn().execute("SELECT COUNT(*) FROM photo_tags WHERE photo_id=? AND source='user'", (pid,)).fetchone()[0] == 1
    assert labels.read(lib) == {} and picked_folders(lib) == {"take": [], "skip": []}
    assert family_files(lib.drive_root) == files  # nothing on the drive changed


def test_private_stays_private_whatever_happens_around_it(lib):
    tax = f"{A}/Tax"
    say(lib, tax, "private")
    say(lib, A, "work")
    assert not [p for p in live(lib) if p.startswith(A)]
    say(lib, A, "family")
    assert labels.read(lib) == {tax: "private"}
    assert live(lib) and not [p for p in live(lib) if p.startswith(tax)]
    # not through the scan box either, by name or by ticking everything
    assert rescan(lib, folders=[tax]) == 409
    assert rescan(lib, folders=[tax + "/2011"]) == 409
    for body in ({"folders": [], "skip": []}, {"folders": [tax], "skip": []}, {"folders": [tax.upper() + "/2011", A], "skip": []}, {"folders": [A]}):
        rescan(lib, **body)
        assert not [p for p in live(lib) if p.lower().startswith(tax.lower())], body
    # one folder inside it can be opened on purpose, and stays open
    say(lib, tax + "/2011", "family")
    assert [p for p in live(lib) if p.startswith(tax + "/2011/")]
    picked = picked_folders(lib)
    assert rescan(lib, folders=picked["take"], skip=picked["skip"]) == 200
    assert [p for p in live(lib) if p.startswith(tax + "/2011/")]
    say(lib, tax, "private")  # said again of the whole folder: all of it
    assert not [p for p in live(lib) if p.startswith(tax)]


def test_ticking_a_work_folder_makes_it_family(lib):
    work = f"{A}/Acme Radio"
    say(lib, work, "work")
    rescan(lib, folders=[], skip=[])
    assert labels.read(lib) == {} and [p for p in live(lib) if p.startswith(work)]


def test_new_folders_can_wait_for_a_yes(lib):
    before = live(lib)
    st, raw, _ = call(lib.url, "/api/folder-labels", {"wait": True})
    assert st == 200 and json.loads(raw)["wait"] is True
    messy_drive._img(os.path.join(lib.drive_root, "Brand new", "a.jpg"), (1, 200, 3), size=(320, 240))
    rescan(lib)
    assert live(lib) == before
    say(lib, "Brand new", "family")
    assert live(lib) == before | {"Brand new/a.jpg"}
    call(lib.url, "/api/folder-labels", {"wait": False})
    assert picked_folders(lib) == {"take": [], "skip": []}


def test_folders_the_app_fills_count_as_family(lib):
    from familyphotos import phones

    phones.save_options(lib, "From phones")
    pick_folders(lib, [A], [])
    messy_drive._img(os.path.join(lib.drive_root, "From phones", "x", "a.jpg"), (1, 200, 3), size=(320, 240))
    from familyphotos.scanner import ScanJob

    j = ScanJob(Library(lib.drive_root, lib.lib_dir), ["From phones"]).start()
    j._thread.join(60)
    say(lib, f"{A}/Tax", "work")
    rescan(lib, **{"folders": picked_folders(lib)["take"], "skip": picked_folders(lib)["skip"]})
    assert "From phones/x/a.jpg" in live(lib)


def test_a_copy_holds_family_folders_only(lib):
    """Nothing about a work or private folder is on the drive that is handed down: no file, preview, name or word."""
    c = lib.conn()
    work, private = f"{A}/Acme Radio", f"{A}/Kids"
    for path, word in ((f"{work}/Site survey/tower.jpg", "Zebrawork"), (f"{private}/For the calendar/best.jpg", "Zebraprivate")):
        r = c.execute("SELECT id, event_id FROM photos WHERE path=?", (path,)).fetchone()
        c.execute("INSERT INTO stories(target, target_key, body, created_at) VALUES ('photo', ?, ?, '2020')", (path, word + " story"))
        c.execute("INSERT INTO stories(target, target_key, body, created_at) VALUES ('event', ?, ?, '2020')", (r["event_id"], word + " event"))
        c.execute("UPDATE events SET name=? WHERE id=?", (word + " day", r["event_id"]))
        c.execute("INSERT INTO tags(grp, name) VALUES ('Things', ?)", (word + " thing",))
        c.execute("INSERT INTO photo_tags(photo_id, tag_id, source) SELECT ?, id, 'user' FROM tags WHERE name=?", (r["id"], word + " thing"))
        os.makedirs(os.path.join(lib.lib_dir, "transcripts"), exist_ok=True)
        open(os.path.join(lib.lib_dir, "transcripts", f"{word} [{r['id']}].srt"), "w").write(word)
    c.execute("INSERT INTO stories(target, target_key, body, created_at) VALUES ('person', 'Rosa', 'A family story', '2020')")
    c.commit()
    lib.export_stories()
    os.makedirs(os.path.join(lib.lib_dir, "claude-tags"), exist_ok=True)
    json.dump({"photos": [{"path": f"{work}/Site survey/tower.jpg", "tags": ["Zebrawork"]}, {"path": f"{A}/Phone/IMG_7.jpg", "tags": []}]},
              open(os.path.join(lib.lib_dir, "claude-tags", "b1.json"), "w"))
    say(lib, work, "work")
    say(lib, private, "private")
    files = family_files(lib.drive_root)
    st = _run(lib, lib.gift, extras=[A])  # even when the folder around them is ticked
    assert st.ctl.state == "done", st.result
    got = _files(lib.gift)
    assert f"{A}/Mail/old.pst" in got and f"{A}/Phone/IMG_7.jpg" in got  # ticked, and family
    assert not [p for p in got if p.startswith((private, work))]
    assert st.result["left"]["private"] == [work, private]
    copy = Library(lib.gift, os.path.join(lib.gift, drives.LIB_DIR))
    assert {r[0] for r in copy.conn().execute("SELECT path FROM photos")} == live(lib)
    assert json.load(open(os.path.join(copy.lib_dir, "stories.json")))["stories"][0]["body"] == "A family story"
    thumbs = {r[0] for r in copy.conn().execute("SELECT thumb FROM photos WHERE thumb IS NOT NULL")}
    assert {p[len(drives.LIB_DIR) + 1:] for p in got if p.startswith(drives.LIB_DIR + "/thumbs/")} == thumbs
    copy.close()
    for p in _files(lib.gift):
        data = open(os.path.join(lib.gift, p), "rb").read()
        for word in (b"Zebra", b"tower.jpg", b"For the calendar", b"Acme Radio"):
            assert word not in data, (p, word)
    tiles = {r[0].split("|")[0] for r in sqlite3.connect(os.path.join(copy.lib_dir, "tiles.sqlite")).execute("SELECT key FROM tiles")}
    assert tiles <= thumbs
    assert family_files(lib.drive_root) == files


def test_a_picture_read_before_its_photo_left_never_comes_back(lib):
    """The background job that makes the small pictures reads some ahead: one of a photo that just left must not be saved after."""
    from familyphotos import thumbcache

    r = lib.conn().execute("SELECT id, thumb FROM photos WHERE path=?", (f"{A}/Kids/For the calendar/best.jpg",)).fetchone()
    late = [(r["thumb"], b"tile of a private photo")]
    stores = [s for s in (thumbcache.drive_store(lib), thumbcache.local_store(lib), thumbcache.preview_store(lib)) if s]
    say(lib, f"{A}/Kids", "private")
    for s in stores:
        s.put_many(late, lib)
        s.put(r["thumb"] + "|12", b"x", lib)
        assert not [k for k in s.keys() if k.startswith(r["thumb"])]
    keep = lib.conn().execute("SELECT thumb FROM photos WHERE status='ok' AND thumb IS NOT NULL").fetchone()[0]
    for s in stores:
        s.put_many([(keep, b"tile")], lib)
        assert keep in s.keys()


def test_pictures_nobody_should_see_never_reach_a_copy(lib):
    """Whatever older versions left in the files with small pictures, the copy gets the ones of its own photos only."""
    from familyphotos import faces, thumbcache

    thumbcache.drive_store(lib).put("thumbs/00/left-behind.jpg", b"Zebratile" * 50)
    faces.crop_store(lib).put("987654", b"Zebraface" * 50)
    st = _run(lib, lib.gift)
    assert st.ctl.state == "done", st.result
    for name in ("tiles.sqlite", "faces.sqlite"):
        data = open(os.path.join(lib.gift, drives.LIB_DIR, name), "rb").read()
        assert b"Zebra" not in data
    assert "thumbs/00/left-behind.jpg" in thumbcache.drive_store(lib).keys()  # this drive is only read


def test_a_private_folder_cant_be_asked_for(lib):
    say(lib, A, "private")
    est = clone._measured(lib, clone.make_plan(lib, look=True))
    assert est["private"] == [A] and A not in {o["name"] for o in est["others"]}
    with pytest.raises(clone.CantClone):
        clone.make_plan(lib, extras=[A])
    p = clone.make_plan(lib, look=True)
    assert not [i for i in p.items if i[1].startswith(A)]


def test_the_page_says_what_each_folder_is(lib):
    say(lib, f"{A}/Tax", "private")
    top = json.loads(call(lib.url, "/api/folder-labels")[1])
    a = next(f for f in top["folders"] if f["name"] == A)
    assert (a["label"], a["inside"]) == ("family", ["private"])
    inside = {f["name"]: f for f in json.loads(call(lib.url, "/api/folder-labels?path=" + A.replace(" ", "%20"))[1])["folders"]}
    assert (inside["Tax"]["label"], inside["Tax"]["own"]) == ("private", True)
    assert (inside["Pictures"]["label"], inside["Pictures"]["own"]) == ("family", False)
    assert call(lib.url, "/api/folder-labels", {"path": "../x", "label": "work"})[0] == 400
    assert call(lib.url, "/api/folder-labels", {"path": "Nowhere", "label": "work"})[0] == 404
    assert call(lib.url, "/api/folder-labels", {"path": A, "label": "secret"})[0] == 400


@pytest.mark.parametrize("seed", range(40))
def test_picks_follow_the_folder_around_them(seed):
    """Any order of ticking: what `picked` saves reads back as the same answer for every folder."""
    import random

    r = random.Random(seed)
    all_ = [a + b + c for a in ("X", "Y") for b in ("", "/p", "/q") for c in ("", "/1") if b or not c]
    p = labels.Picks({"take": [], "skip": []})
    for _ in range(12):
        f, v = r.choice(all_), r.random() < 0.5
        p.set(f, v)
        assert all(p.on(q) == v for q in all_ if q == f or q.startswith(f + "/"))
        want = {q: p.on(q) for q in all_}
        p = labels.Picks(p.picked())
        assert {q: p.on(q) for q in all_} == want


def _read(job):
    job.start()
    job._thread.join(60)
    assert job.state == "done", job.message


def test_imported_photos_stay_when_only_some_folders_are_ticked_and_nothing_was_ever_sorted(lib):
    """An import is sorted into "Photos" without anyone picking a layout. The next scan of the ticked folders keeps them."""
    pick_folders(lib, [A], [])
    for rel in ("Photos/2014/June/one.jpg", "From other drives/Mia/Lake/two.jpg"):  # sorted, and not sorted yet
        _img(os.path.join(lib.drive_root, *rel.split("/")), (10, 20, len(rel) * 5), exif_date="2014:06:02 10:00:00")
        _read(ScanJob(lib, [rel.rpartition("/")[0]]))
    take = labels.tidy(lib)["take"]  # what the scan box shows ticked
    assert labels.states(lib, ["Photos", "From other drives"]) == {f: {"label": "family", "own": True, "inside": []} for f in ("Photos", "From other drives")}
    j = ScanJob(lib, take)
    j.skip, j.repicked = labels.left_out(lib), True
    _read(j)
    assert {r[0]: r[1] for r in lib.conn().execute("SELECT filename, status FROM photos WHERE filename IN ('one.jpg','two.jpg')")} == {"one.jpg": "ok", "two.jpg": "ok"}
    labels.set_label(lib, "Photos", "work")  # and the family's own word still counts
    labels.tidy(lib)
    assert labels.states(lib, ["Photos"])["Photos"]["label"] == "work"


def test_going_through_a_mixed_folder(lib):
    """One folder at a time: every answer is saved at once, and what has no answer waits outside the album."""
    get = lambda p: json.loads(call(lib.url, p)[1])  # noqa: E731
    q = A.replace(" ", "%20")
    files = family_files(lib.drive_root)
    say(lib, f"{A}/Tax", "private")
    left = get("/api/folder-labels/check?path=" + q)["folders"]
    assert f"{A}/Tax" not in left and f"{A}/Kids" in left
    st, raw, _ = call(lib.url, "/api/folder-labels", {"path": A, "hold_back": True})
    assert st == 200 and json.loads(raw)["left"]
    assert not [p for p in live(lib) if p.count("/") > 1 and p.startswith(A)]
    assert get("/api/folder-labels/check?path=" + q)["folders"] == left, "left out isn't an answer"
    look = get(f"/api/folder-labels/look?path={q}/Camera")
    assert look["counts"]["photo"] == 1 and look["pictures"] == [f"{A}/Camera/P100.jpg"] and "P100.nef" in look["names"]
    st, raw, h = call(lib.url, f"/api/folder-labels/picture?path={q}/Camera/P100.jpg")
    assert st == 200 and raw[:2] == b"\xff\xd8"
    for path, label in ((f"{A}/Kids", "family"), (f"{A}/Camera", "family"), (f"{A}/Acme Radio", "work"), (f"{A}/Mail", "private")):
        st, raw, _ = call(lib.url, "/api/folder-labels", {"path": path, "label": label, "later": True})
        assert st == 200, raw
    assert set(left) - set(get("/api/folder-labels/check?path=" + q)["folders"]) == {f"{A}/{x}" for x in ("Kids", "Camera", "Acme Radio", "Mail")}
    st, raw, _ = call(lib.url, "/api/folder-labels", {"scan": [f"{A}/Kids", f"{A}/Camera", f"{A}/Mail"]})
    assert json.loads(raw)["scan"] == [f"{A}/Kids", f"{A}/Camera"]  # never one that isn't family
    _until(lambda: lib.state.scan.state in ("done", "error"))
    assert {p.split("/")[1] for p in live(lib) if p.startswith(A) and p.count("/") > 1} == {"Kids", "Camera"}
    assert family_files(lib.drive_root) == files


def test_a_look_never_opens_a_private_folder(lib):
    q = A.replace(" ", "%20")
    say(lib, f"{A}/Kids", "private")
    assert call(lib.url, f"/api/folder-labels/look?path={q}/Kids")[0] == 404
    assert call(lib.url, f"/api/folder-labels/picture?path={q}/Kids/For%20the%20calendar/best.jpg")[0] == 404
    assert call(lib.url, "/api/folder-labels/picture?path=../secret.jpg")[0] == 400
    assert call(lib.url, f"/api/folder-labels/picture?path={q}/Tax/2011/return.pdf")[0] == 404
    look = labels.peek(lib, A)
    assert not [p for p in look["pictures"] if "/Kids/" in p]


def test_a_yes_is_remembered_in_a_family_folder(lib):
    say(lib, f"{A}/Kids", "family")
    assert f"{A}/Kids" not in labels.to_check(lib, A)
    say(lib, A, "work")
    assert f"{A}/Kids" in labels.to_check(lib, A)


def _slow_walk(monkeypatch):
    go, walk = threading.Event(), ScanJob._walk

    def slow(self, *a, **k):
        assert go.wait(60)
        yield from walk(self, *a, **k)
    monkeypatch.setattr(ScanJob, "_walk", slow)
    return go


def test_a_folder_added_during_a_scan_is_read_after_it(lib, monkeypatch):
    from familyphotos import server as srv

    before, state = live(lib), lambda: json.loads(call(lib.url, "/api/scan")[1])
    for f in ("Kids", "Camera"):
        say(lib, f"{A}/{f}", "work")
    go = _slow_walk(monkeypatch)
    try:
        for f in ("Kids", "Camera"):
            st, raw, _ = call(lib.url, "/api/folder-labels", {"path": f"{A}/{f}", "label": "family"})
            assert st == 200 and json.loads(raw)["scan"], raw
        assert state()["waiting"] and lib.state.scan.folders == [f"{A}/Kids"]
        assert json.loads(lib.meta_get(labels.NEXT)) == [f"{A}/Camera"], "also when the app is closed now"
        assert call(lib.url, "/api/folder-labels", {"path": f"{A}/Mail", "label": "private"})[0] == 409
    finally:
        go.set()
    _until(lambda: not srv._folders_waiting() and lib.state.scan.state == "done")
    assert live(lib) == before and not lib.meta_get(labels.NEXT)


def test_stop_also_stops_the_folders_that_wait(lib, monkeypatch):
    from familyphotos import scanner
    from familyphotos import server as srv

    for f in ("Kids", "Camera"):
        say(lib, f"{A}/{f}", "work")
    go = _slow_walk(monkeypatch)
    try:
        for f in ("Kids", "Camera"):
            call(lib.url, "/api/folder-labels", {"path": f"{A}/{f}", "label": "family"})
        call(lib.url, "/api/scan/cancel", {})
    finally:
        go.set()
    _until(lambda: not srv._folders_waiting())
    assert lib.state.scan.state == "cancelled" and lib.state.scan.folders == [f"{A}/Kids"]
    assert scanner.unfinished(lib) == {"folders": [f"{A}/Camera", f"{A}/Kids"], "stopped": True}


def test_a_folder_that_is_in_the_library_already_is_not_read_again(lib):
    was = lib.state.scan
    st, raw, _ = call(lib.url, "/api/folder-labels", {"path": f"{A}/Kids", "label": "family"})
    assert st == 200 and json.loads(raw)["scan"] is None and lib.state.scan is was
    st, raw, _ = call(lib.url, "/api/folders/label", {"path": f"{A}/Kids", "tags": ["Property"]})
    assert st == 200 and lib.state.scan is was


def test_a_label_never_opens_a_private_folder_and_a_copy_never_names_it(lib):
    from familyphotos import ownfolders

    say(lib, f"{A}/Tax", "private")
    before = live(lib)
    st, raw, _ = call(lib.url, "/api/folders/label", {"path": f"{A}/Tax", "tags": ["Property"]})
    assert st == 200, raw
    assert labels.states(lib, [f"{A}/Tax"])[f"{A}/Tax"]["label"] == "private" and live(lib) == before
    said = ownfolders.states(lib, [f"{A}/Tax", f"{A}/Kids"])
    assert said[f"{A}/Tax"]["tag"] == "Property" and said[f"{A}/Tax"]["tag_said"] and not said[f"{A}/Kids"]["tag_said"]
    _run(lib, lib.gift)
    c = sqlite3.connect(os.path.join(lib.gift, drives.LIB_DIR, "catalog.sqlite"))
    try:
        assert not c.execute("SELECT 1 FROM own_folders WHERE path LIKE '%Tax%'").fetchone()
    finally:
        c.close()


def test_stop_works_while_new_files_are_compared_with_photos_that_are_gone(lib, monkeypatch):
    """A folder with thousands of new files: each one was read whole before the first was counted, and Stop waited for all of them."""
    from familyphotos import scanner

    gone = next(p for p in sorted(live(lib)) if p.endswith("tower.jpg"))
    os.remove(lib.abs_path(gone))
    for i in range(30):
        _new_photo(lib.abs_path(f"New/{i}.jpg"), i)
    asked, real = [], scanner.quick_hash
    monkeypatch.setattr(scanner, "quick_hash", lambda p, size: asked.append(p) or real(p, size))
    job = ScanJob(Library(lib.drive_root, lib.lib_dir), ["New"])
    monkeypatch.setattr(job, "_both_times", lambda *a: iter(()))  # what comes before the reading itself
    job.start()._thread.join(60)
    assert not [p for p in asked if f"{os.sep}New{os.sep}" in p], "no file is opened to look for one of another size"

    job = ScanJob(Library(lib.drive_root, lib.lib_dir), ["New"])
    walk = job._gone
    monkeypatch.setattr(job, "_gone", lambda paths: (job.cancel(), walk(paths))[1])
    job.start()._thread.join(10)
    assert job.state == "cancelled" and job.done == 0


def _new_photo(path, i):
    from PIL import Image

    os.makedirs(os.path.dirname(path), exist_ok=True)
    Image.effect_noise((200 + i, 150), 60).convert("RGB").save(path, quality=80)
