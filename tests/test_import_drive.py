"""Bringing in photos from folders picked on another drive, and the names of their old folders staying with them."""
import os
import shutil

import pytest

from familyphotos import drives, foldernames, metadata, phones
from familyphotos.catalog import Library

from .sample_drive import _img
from .test_app import env, scan  # noqa: F401  (fixture and helpers)
from .test_app import call
from .test_filing import _photo, _state, _until
from .test_phones import _files, _get, base, setup  # noqa: F401  (fixtures and helpers)


@pytest.fixture()
def other(base, tmp_path, monkeypatch):  # noqa: F811
    """A second drive full of folders, with work and someone else's pictures in between."""
    url, lib = base
    root = str(tmp_path / "old")
    _img(os.path.join(root, "Pictures", "Fargo trip", "a.jpg"), (10, 20, 200), exif_date="2014:06:02 10:00:00")
    _img(os.path.join(root, "Pictures", "Fargo trip", "day 2", "a.jpg"), (90, 20, 20), exif_date="2014:06:03 10:00:00")
    _img(os.path.join(root, "Pictures", "Shared", "b.jpg"), (10, 200, 20), exif_date="2015:06:02 10:00:00")
    _img(os.path.join(root, "Pictures", "Shared", "Island week", "c.jpg"), (10, 200, 200), exif_date="2016:06:02 10:00:00")
    _img(os.path.join(root, "Work", "d.jpg"), (200, 200, 20), exif_date="2017:06:02 10:00:00")
    shutil.copy2(os.path.join(lib.drive_root, "Pictures", "2005 Lake Trip", "DSC0001.jpg"), os.path.join(root, "Pictures", "Fargo trip", "again.jpg"))
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", os.environ["FAMILYPHOTOS_ROOTS"] + os.pathsep + root)
    vid = next(d for d in drives.list_drives() if d["root"] == os.path.abspath(root))["volume_id"]
    return url, lib, root, vid


def _tags(lib, name):
    return {(r[0], r[1]) for r in lib.conn().execute("SELECT t.grp, t.name FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id JOIN photos p ON p.id=pt.photo_id"
                                                     " WHERE p.filename=? AND pt.note='folder name'", (name,))}


def _listing(root):
    return {os.path.join(d, f): os.stat(os.path.join(d, f)).st_mtime_ns for d, _, fs in os.walk(root) for f in fs}


def _look(url, vid, take, skip=()):
    st, raw, _ = call(url, "/api/phones/pick", {"volume_id": vid, "take": take, "skip": list(skip)})
    assert st == 200, raw
    src = "pick:" + vid
    _until(lambda: _get(url, "/api/phones/preview?source=" + src)["state"] == "ready")
    return src, _get(url, "/api/phones/preview?source=" + src)


def test_folders_open_one_level_at_a_time(other):
    url, _, _, vid = other
    top = _get(url, f"/api/folders?volume_id={vid}")["folders"]
    assert [(f["name"], f["media"], f["more"]) for f in top] == [("Pictures", 0, True), ("Work", 1, False)]
    inside = _get(url, f"/api/folders?volume_id={vid}&path=Pictures")["folders"]
    assert [f["path"] for f in inside] == ["Pictures/Fargo trip", "Pictures/Shared"] and inside[0]["media"] == 2
    assert call(url, f"/api/folders?volume_id={vid}&path=../drive")[0] == 400
    assert call(url, "/api/phones/pick", {"volume_id": vid, "take": ["../drive"]})[0] == 400
    assert call(url, "/api/phones/pick", {"volume_id": vid, "take": []})[0] == 400


def test_only_the_picked_folders_come_in_and_keep_their_names(other):
    url, lib, root, vid = other
    before = _listing(root)
    src, p = _look(url, vid, ["Pictures", "Pictures/Shared/Island week"], ["Pictures/Shared"])
    assert p["new"] == 3 and p["already"] == 1
    assert {f["path"] for f in p["folders"]} == {"Pictures/Fargo trip", "Pictures/Fargo trip/day 2", "Pictures/Shared/Island week"}
    st, raw, _ = call(url, "/api/phones/import", {"source": src})
    assert st == 200, raw
    _until(lambda: _state().phone_import_at and not _state().phone_import.running())
    assert _listing(root) == before  # nothing on that drive changed
    assert {"2014/June/a.jpg", "2016/June/c.jpg"} <= _files(lib.drive_root, "Photos")
    assert not _photo(lib, "b.jpg") and not _photo(lib, "d.jpg")
    assert _tags(lib, "c.jpg") == {("Events", "Island week"), ("Keywords", "Shared")}
    assert ("Events", "Fargo trip") in _tags(lib, "a.jpg")
    # the whole old path is still known after sorting
    o = lib.conn().execute("SELECT o.orig_path FROM origins o JOIN photos p ON p.id=o.photo_id WHERE p.filename='c.jpg'").fetchone()[0]
    assert o.endswith("/Pictures/Shared/Island week/c.jpg") and o.startswith(phones.DRIVE_DEST + "/")
    # the one that was here already isn't copied, and has the other folder's name too
    assert not _photo(lib, "again.jpg")
    _until(lambda: ("Events", "Fargo trip") in _tags(lib, "DSC0001.jpg"))
    assert lib.conn().execute("SELECT COUNT(*) FROM file_changes WHERE reason='also in' AND from_path LIKE '%Fargo trip/again.jpg'").fetchone()[0] == 1
    # looking again: all of it is here
    assert _look(url, vid, ["Pictures/Fargo trip"])[1]["new"] == 0


def test_only_the_names_when_everything_is_here(other):
    url, lib, root, vid = other
    d = os.path.join(root, "Reunion")
    os.makedirs(d)
    shutil.copy2(os.path.join(lib.drive_root, "Pictures", "Maine", "IMG_1001.jpg"), os.path.join(d, "x.jpg"))
    src, p = _look(url, vid, ["Reunion"])
    assert p["new"] == 0
    st, raw, _ = call(url, "/api/phones/names", {"source": src})
    assert st == 200 and '"kept": 1' in raw.decode() if isinstance(raw, bytes) else raw
    assert _tags(lib, "IMG_1001.jpg") == {("Events", "Reunion")}


def test_scan_keeps_to_the_picked_folders(base):  # noqa: F811
    url, lib = base
    vid = _state().drive["volume_id"]

    def live():
        return {r[0] for r in lib.conn().execute("SELECT path FROM photos WHERE status NOT IN ('missing','archived')")}

    def rescan(**body):
        st, raw, _ = call(url, "/api/scan", {"volume_id": vid, **body})
        assert st == 200, raw
        _until(lambda: _state().scan.state in ("done", "error"))
        assert _state().scan.state == "done"

    everything = live()
    rescan(folders=["", "Pictures/Maine"], skip=["Pictures"])
    assert live() == {p for p in everything if not p.startswith("Pictures/") or p.startswith("Pictures/Maine/")}
    assert _get(url, f"/api/folders?volume_id={vid}")["picked"] == {"take": ["", "Pictures/Maine"], "skip": ["Pictures"]}
    rescan()  # Scan for new photos: the same folders
    assert not any(p.startswith("Pictures/2005") for p in live())
    rescan(folders=["Pictures/Maine"], skip=[])
    assert live() and all(p.startswith("Pictures/Maine/") for p in live())
    rescan(folders=[], skip=[])
    assert live() == everything


@pytest.mark.parametrize("name,said", [
    ("Fargo trip", "Fargo trip"), ("1994-07 Lake", "Lake"), ("07-04-1994_Parade", "Parade"), ("PEI trip 2018", "PEI trip 2018"), ("BMW", "BMW"),
    ("4th of July", "4th of July"), ("2014", None), ("07 July", None), ("July 2014", None), ("New folder (2)", None), ("My Pictures", None),
    ("100APPLE", None), ("2510", None), ("1980s", None), ("Old photos", None)])
def test_names_that_say_something(name, said):
    assert foldernames.clean(name) == said


def test_a_name_the_family_took_off_stays_off(base):  # noqa: F811
    _, lib = base
    c = lib.conn()
    pid = _photo(lib, "DSC0001.jpg")["id"]
    assert foldernames.tag(lib, pid, "Trips/Fargo trip") == 2
    c.execute("UPDATE photo_tags SET status='rejected', source='user' WHERE photo_id=? AND note='folder name'", (pid,))
    assert foldernames.tag(lib, pid, "Trips/Fargo trip") == 0


@pytest.mark.parametrize("name,when,tag", [
    ("1970-1980", "1970-1980", "1970-1980"), ("1970-1980 Farm", "1970-1980", "1970-1980 Farm"),
    ("2008 - Maybe - Lake", "Maybe 2008", "2008 - Maybe - Lake"), ("2009_maybe_Lake", "Maybe 2009", "2009 maybe Lake"),
    ("Scans 1994 to 1996", "1994 to 1996", "Scans 1994 to 1996"), ("1970s", "1970s", None), ("Maybe 1970s", "Maybe 1970s", "Maybe 1970s"),
    ("2008 Lake", None, "Lake"), ("2014-07 Trip", None, "Trip"), ("Who is this?", None, "Who is this?"),
    ("Scanned 2016", None, None), ("2020-3-9 PC Data", None, None), ("Maybelle 2008", None, "Maybelle 2008"),
])
def test_a_doubt_or_a_range_of_years_stays_as_it_was_written(name, when, tag):
    assert metadata.vague_date(name) == when
    assert foldernames.clean(name) == tag


def test_the_nearest_folder_that_says_when_counts():
    assert metadata.vague_folder("1970-1980/Farm") == ("1970-1980", "1970-1980")
    assert metadata.vague_folder("1970-1980/1975 Farm") is None
    assert metadata.vague_folder("1970s/2020-3-9 PC Data") is None


def test_a_range_of_years_is_a_keyword_and_the_folder_around_it_the_event(base):  # noqa: F811
    _, lib = base
    pid = _photo(lib, "DSC0001.jpg")["id"]
    foldernames.tag(lib, pid, "Farm/1970-1980")
    got = {(t["grp"], t["name"]) for t in lib.photo_tags(pid)}
    assert {("Keywords", "1970-1980"), ("Events", "Farm")} <= got
