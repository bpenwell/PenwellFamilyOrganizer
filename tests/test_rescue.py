"""A damaged or lost catalog (rescue.py): what can still be read comes back, and the scan after it reads only the rest."""
import gc
import json
import os
import shutil
import sqlite3
import time

import pytest

from familyphotos import drives, jobs, rescue, scanner, snapshots, vault
from familyphotos.catalog import Library

from .test_app import env, lib, scan  # noqa: F401
from .test_snapshots import _job, _post, web  # noqa: F401

SOME = 400  # made-up photos in the catalog, so that it has pages to lose


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(jobs, "share_for", lambda n: 1.0)
    snapshots.SUSPECT.clear()


@pytest.fixture()
def reads(monkeypatch):
    """The files a scan really opened."""
    seen, real = [], scanner.read_file
    monkeypatch.setattr(scanner, "read_file", lambda lib, rel, *a: seen.append(rel) or real(lib, rel, *a))
    return seen


def _named(lib):  # noqa: F811
    """Names and tags on the made-up drive, and many more small photos."""
    src = lib.abs_path("Pictures/Maine/IMG_1001.jpg")
    os.makedirs(lib.abs_path("Many"))
    data = open(src, "rb").read()
    for i in range(SOME):
        with open(lib.abs_path(f"Many/m{i:04}.jpg"), "wb") as f:
            f.write(data + i.to_bytes(4, "big"))
    scan(lib)
    c = lib.conn()
    for r in c.execute("SELECT id FROM photos").fetchall():
        lib.set_tag(r[0], "People", "Robin", "user")
    c.commit()
    lib.set_person("Robin", "1980-05-01", "Rob")
    c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    lib.close()


def _paths(lib, where="1"):  # noqa: F811
    c = sqlite3.connect(lib.db_path)
    try:
        return {r[0] for r in c.execute(f"SELECT path FROM photos WHERE {where}")}
    finally:
        c.close()


def _lose_pages(db, table, n):
    """Zero some of a table's own pages, as a repair does."""
    c = sqlite3.connect(db)
    size = c.execute("PRAGMA page_size").fetchone()[0]
    root = c.execute("SELECT rootpage FROM sqlite_master WHERE name=?", (table,)).fetchone()[0]
    c.close()
    with open(db, "r+b") as f:
        f.seek((root - 1) * size)
        b = f.read(size)
        assert b[0] == 5, "the table needs more than one page"
        cells = int.from_bytes(b[3:5], "big")
        at = [int.from_bytes(b[12 + 2 * i:14 + 2 * i], "big") for i in range(cells)]
        kids = [int.from_bytes(b[p:p + 4], "big") for p in at]
        for k in kids[len(kids) // 3:len(kids) // 3 + n]:
            f.seek((k - 1) * size)
            f.write(b"\0" * size)


def _vid():
    return drives.list_drives()[0]["volume_id"]


def _wait(srv_mod):
    if srv_mod.STATE.scan:
        srv_mod.STATE.scan._thread.join(90)
        assert srv_mod.STATE.scan.state == "done", srv_mod.STATE.scan.message


def test_a_damaged_catalog_is_repaired_and_only_the_lost_photos_are_read_again(lib, web, reads):  # noqa: F811
    srv_mod, url = web
    _named(lib)
    before = _paths(lib)
    _lose_pages(lib.db_path, "photos", 3)
    reads.clear()
    snapshots.SUSPECT.add(lib.lib_dir)
    st, r = _post(url, "/api/library/repair", {"volume_id": _vid(), "confirm": True})
    assert st == 200 and r["scanning"] and r["rescued"] > SOME // 2, r
    _wait(srv_mod)
    srv_mod.close_library()
    assert _paths(lib) == before
    assert 0 < len(reads) < SOME // 4, len(reads)
    c = sqlite3.connect(lib.db_path)
    assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok" and not c.execute("PRAGMA foreign_key_check").fetchall()
    assert c.execute("SELECT birth_date FROM people WHERE name='Robin'").fetchone()[0] == "1980-05-01"
    tagged = c.execute("SELECT COUNT(DISTINCT photo_id) FROM photo_tags WHERE source='user'").fetchone()[0]
    assert tagged == len(before) - len(reads)
    c.close()
    assert any(".damaged-" in p for p in snapshots.aside_files(lib.lib_dir))
    assert not os.path.exists(os.path.join(os.environ["FAMILYPHOTOS_DATA"], "rescue.part"))


def test_a_new_photo_never_inherits_the_history_of_a_lost_one(lib):  # noqa: F811
    from familyphotos import crop, lineage

    c = lib.conn()
    crop.ensure_schema(c)
    top = c.execute("SELECT MAX(id) FROM photos").fetchone()[0]
    lineage.record(lib, top, "move", "x.jpg")
    c.execute("INSERT INTO crops(photo_id, path) VALUES (?, 'x.jpg')", (top,))
    c.execute("DELETE FROM photos WHERE id=?", (top,))  # as if its page was lost
    c.commit()
    rescue._tie_up(c)
    assert not c.execute("SELECT 1 FROM crops").fetchone()
    assert not c.execute("SELECT 1 FROM origins WHERE photo_id=?", (top,)).fetchone()
    assert c.execute("SELECT 1 FROM origins WHERE photo_id=?", (-top,)).fetchone()  # still known as a photo that was here


def _patient(do, *a):
    """On Windows a thread of the app that is just ending may still have a file open."""
    for left in range(40, -1, -1):
        try:
            return do(*a)
        except PermissionError:
            if not left:
                raise
            gc.collect()
            time.sleep(0.25)


def _remove(p):
    if os.path.exists(p):
        _patient(os.remove, p)


def _lost(lib, keep_piece):  # noqa: F811
    """What Windows' repair left on a real drive: no catalog, no library.json, no previews; perhaps a piece in FOUND.000."""
    if keep_piece:
        os.makedirs(os.path.join(lib.drive_root, "FOUND.000"))
        _patient(shutil.move, lib.db_path, os.path.join(lib.drive_root, "FOUND.000", "FILE0003.CHK"))
    for n in os.listdir(lib.lib_dir):
        p = os.path.join(lib.lib_dir, n)
        if n.startswith("catalog.sqlite") or n in ("library.json", "known-places.json", "README.txt"):
            _remove(p)


def test_a_piece_the_repair_kept_is_used_when_the_drive_looks_new(lib, web, reads):  # noqa: F811
    srv_mod, url = web
    _named(lib)
    before = _paths(lib)
    _lost(lib, True)
    reads.clear()
    assert _post(url, "/api/open", {"volume_id": _vid()})[1].get("needs_scan")
    assert _post(url, "/api/scan", {"volume_id": _vid()})[0] == 200
    _wait(srv_mod)
    assert _paths(lib, "path LIKE 'Many/%' OR path LIKE 'Pictures/%'") == {p for p in before if p.startswith(("Many/", "Pictures/"))}
    assert not reads
    assert "Robin" in {p["name"] for p in srv_mod.STATE.lib.people()}
    assert os.path.isfile(os.path.join(lib.drive_root, "FOUND.000", "FILE0003.CHK"))  # only read


def test_a_library_that_was_already_started_over_gets_the_old_one_back(lib, web, reads):  # noqa: F811
    """What the version before this one did: a new catalog beside the lost one, with part of the photos read again."""
    srv_mod, url = web
    _named(lib)
    before = _paths(lib)
    _lost(lib, True)
    d = drives.list_drives()[0]
    fresh = Library.create(d["root"], lib.lib_dir, "Family Photos", d["volume_id"], "drive")
    job = scanner.ScanJob(Library(d["root"], lib.lib_dir), ["Pictures"])
    job.start()
    job._thread.join(60)
    job.lib.close()  # what making the job opened in this thread; the app does that in a thread that ends
    some = len(_paths(lib))
    fresh.close()
    reads.clear()
    r = _post(url, "/api/open", {"volume_id": _vid()})[1]
    assert r["opened"] and r["rescued"] == len({p for p in before if not p.startswith("Pictures/")
                                               and os.path.splitext(p)[1].lower() not in (".pdf", ".txt", ".docx")}), (some, r)
    _wait(srv_mod)
    assert not reads and before <= _paths(lib)
    assert "Robin" in {p["name"] for p in srv_mod.STATE.lib.people()}
    srv_mod.close_library()
    assert "rescued" not in _post(url, "/api/open", {"volume_id": _vid()})[1]  # once


def test_nothing_is_replaced_once_somebody_named_someone(lib, web):  # noqa: F811
    _, url = web
    _named(lib)
    _lost(lib, True)
    d = drives.list_drives()[0]
    fresh = Library.create(d["root"], lib.lib_dir, "Family Photos", d["volume_id"], "drive")
    scan(fresh)
    pid = fresh.conn().execute("SELECT id FROM photos").fetchone()[0]
    fresh.set_tag(pid, "People", "Kim", "user")
    fresh.conn().commit()
    fresh.close()
    assert rescue.waiting(lib.drive_root, lib.lib_dir) == []
    assert "rescued" not in _post(url, "/api/open", {"volume_id": _vid()})[1]


@pytest.mark.parametrize("where", ["drive", "computer"])
def test_a_spare_copy_from_before_the_library_was_lost(lib, web, reads, where):  # noqa: F811
    srv_mod, url = web
    _named(lib)
    assert snapshots.take(lib, _job())
    lib.close()
    assert rescue.waiting(lib.drive_root, lib.lib_dir) == []  # its own copies are never "earlier" ones
    if where == "computer":
        shutil.rmtree(snapshots.drive_dir(lib.lib_dir))
    _lost(lib, False)
    time.sleep(1.1)  # copies are told apart by the second
    reads.clear()
    assert _post(url, "/api/scan", {"volume_id": _vid()})[0] == 200
    _wait(srv_mod)
    assert not reads
    assert "Robin" in {p["name"] for p in srv_mod.STATE.lib.people()}


def test_pieces_are_left_alone_when_photos_are_hidden(lib):  # noqa: F811
    _named(lib)
    os.makedirs(os.path.join(lib.drive_root, "FOUND.000"))
    shutil.copy(lib.db_path, os.path.join(lib.drive_root, "FOUND.000", "FILE0000.CHK"))
    assert rescue._found(lib.drive_root, lib.lib_dir)
    vault.set_up(lib, "blue canoe summer")
    assert not rescue._found(lib.drive_root, lib.lib_dir)


@pytest.mark.parametrize("how", ["gone", "zeros"])
def test_a_lost_marker_does_not_make_the_drive_new(lib, web, reads, how):  # noqa: F811
    srv_mod, url = web
    assert _post(url, "/api/open", {"volume_id": _vid()})[1]["opened"]
    srv_mod.close_library()
    marker = os.path.join(lib.lib_dir, "library.json")
    if how == "gone":
        _remove(marker)
    else:
        with open(marker, "wb") as f:
            f.write(b"\0" * 200)
    r = _post(url, "/api/open", {"volume_id": _vid()})[1]
    assert r["opened"] and r["library"]["id"] == lib.info["id"] and not reads
    # a handed-down copy that is only half made isn't a library yet
    srv_mod.close_library()
    _remove(marker)
    with open(os.path.join(lib.lib_dir, "clone-in-progress.json"), "w") as f:
        f.write("{}")
    assert not drives.list_drives()[0]["has_library"]


def test_lost_previews_are_made_again(lib, tmp_path):  # noqa: F811
    c = lib.conn()
    a, b = c.execute("SELECT id, thumb FROM photos WHERE thumb IS NOT NULL LIMIT 2").fetchall()
    os.remove(os.path.join(lib.lib_dir, a["thumb"]))
    size = os.path.getsize(os.path.join(lib.lib_dir, b["thumb"]))
    with open(os.path.join(lib.lib_dir, b["thumb"]), "wb") as f:
        f.write(b"\0" * size)
    rescue._check_previews(c, lib.lib_dir)
    assert {r[0] for r in c.execute("SELECT id FROM photos WHERE thumb IS NULL AND id IN (?, ?)", (a["id"], b["id"]))} == {a["id"], b["id"]}
    assert scan(lib).updated == 2
    assert not c.execute("SELECT 1 FROM photos WHERE thumb IS NULL AND id IN (?, ?)", (a["id"], b["id"])).fetchone()


def test_a_long_scan_is_kept_as_it_goes(lib, monkeypatch):  # noqa: F811
    k = snapshots.Keeper(lib, busy=lambda: True, scanning=lambda: True)
    at = iter(range(10))
    monkeypatch.setattr(snapshots.time, "strftime", lambda f, *a: f.replace("%Y%m%d-%H%M%S", f"20260101-12000{next(at)}"))
    k.run_once()
    first = snapshots._in(snapshots.drive_dir(lib.lib_dir))
    assert len(first) == 1
    lib.set_person("Robin", None, "")
    k.run_once()
    assert snapshots._in(snapshots.drive_dir(lib.lib_dir)) == first  # not every few minutes
    snapshots._save_state(lib.lib_dir, at=time.time() - 2 * snapshots.LONG)
    k.run_once()
    now = snapshots._in(snapshots.drive_dir(lib.lib_dir))
    assert len(now) == 1 and now != first  # in its place, so the daily copies stay
    assert json.load(open(os.path.join(snapshots.drive_dir(lib.lib_dir), "state.json")))["halfway"]


def test_an_import_during_a_scan_makes_no_doubles(lib):  # noqa: F811
    """The photo is on the drive, but the scan hasn't got to it. Its Live clip counts too."""
    from familyphotos import phones

    data = open(lib.abs_path("Pictures/Maine/IMG_1001.jpg"), "rb").read() + b"not in the catalog"
    os.makedirs(lib.abs_path("Later"))
    clip = b"\0\0\0\x14ftypqt  " + os.urandom(5000)
    for name, b in (("IMG_7.JPG", data), ("IMG_7.MOV", clip)):
        with open(lib.abs_path(f"Later/{name}"), "wb") as f:
            f.write(b)
    job = scanner.ScanJob(Library(lib.drive_root, lib.lib_dir))
    job.carry_on = True
    job.workers = 1
    job.ctl.checkpoint = job.cancel  # everything was found, nothing is read yet
    job.start()
    job._thread.join(30)
    assert "Later/IMG_7.JPG" not in _paths(lib)
    placer = phones.Placer(lib, "From phones", "Phone")
    for name, b, want in (("IMG_7.JPG", data, "dupe"), ("IMG_7.MOV", clip, "dupe"), ("IMG_7.JPG", data[:-1] + b"X", "added")):
        staged = os.path.join(lib.drive_root, "staged")
        with open(staged, "wb") as f:
            f.write(b)
        assert placer.place(staged, phones.Item(name, name, len(b)))["outcome"] == want, name
    scan(lib)
    assert "Later/IMG_7.JPG" in _paths(lib)
