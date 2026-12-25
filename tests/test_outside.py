"""What changes files keeps to the folders in the library: a photo outside them is never moved, deleted, dated, cropped or hidden."""
import json
import os
import subprocess

import pytest

from familyphotos import archive, crop, datefix, dupes, labels, reorganize, vault
from familyphotos.catalog import Library
from familyphotos.scanner import ScanJob, pick_folders, picked_folders

from . import messy_drive
from .messy_drive import files_only, fingerprint
from .sample_drive import _img
from .test_app import call
from .test_drive_safety import copies, open_lib, ready, run  # noqa: F401  (fixtures)
from .test_labels import family_files, lib, live, rescan  # noqa: F401  (fixture and helpers)
from .test_labels import _read

A = "Archive 2020"
IN, OUT = f"{A}/Pictures", f"{A}/Phone"


def picture(root, rel, n, date="2009:06:06 10:00:00"):
    _img(os.path.join(root, *rel.split("/")), (n * 9 % 255, 40, 200), size=(320, 240), exif_date=date)


def pid(lib, path):  # noqa: F811
    return lib.conn().execute("SELECT id FROM photos WHERE path=?", (path,)).fetchone()[0]


@pytest.fixture()
def stale(copies):  # noqa: F811
    """Only Pictures is ticked, and the photos of the other folders are still listed."""
    out = open_lib(copies())
    pick_folders(out, [IN], [])
    yield out
    out.close()


# ------------------------------------------------------------------ a photo outside the ticked folders is left alone
def test_a_sort_leaves_it(stale):
    root, before = stale.drive_root, files_only(fingerprint(stale.drive_root))
    p = reorganize.plan(stale, {"dest": "Sorted", "work": "move"})
    assert p["moves"] and all(m["from"].startswith(IN + "/") for m in p["moves"]) and p["left_outside"]
    s = reorganize.summary(p)
    assert s["sources"] == [{"folder": A, "count": len(p["moves"])}] and s["left_outside"] == p["left_outside"]
    job = run(stale, p["run"])
    assert not job.result["errors"], job.result
    after = files_only(fingerprint(root))
    assert {k: v for k, v in before.items() if not k.startswith(IN)}.items() <= after.items()


def test_a_folder_unticked_after_the_preview_stays_too(copies):  # noqa: F811
    lib = open_lib(copies())  # noqa: F811
    p = reorganize.plan(lib, {"dest": "Sorted", "work": "move"})
    pick_folders(lib, [IN], [])
    before = files_only(fingerprint(lib.drive_root))
    job = run(lib, p["run"])
    assert job.result["moved"] and {e["error"] for e in job.result["errors"]} == {labels.OUTSIDE}
    assert {k: v for k, v in before.items() if not k.startswith(IN)}.items() <= files_only(fingerprint(lib.drive_root)).items()


def test_deleting_and_archiving_leave_it(stale):
    out, keep = pid(stale, f"{A}/Kids/For the calendar/best.jpg"), pid(stale, f"{IN}/2009 Garden Party/DSC0003.jpg")
    before = fingerprint(stale.drive_root)
    for do in (dupes.delete_files, archive.archive_files):
        assert [e["error"] for e in do(stale, [out])["errors"]] == [labels.OUTSIDE]
        assert [e["error"] for e in do(stale, [out], keep)["errors"]] == [labels.OUTSIDE]
        assert [e["error"] for e in do(stale, [keep], out)["errors"]] == [labels.KEEPER_OUTSIDE]  # the last copy in the library
    for action in ("delete", "archive"):
        job = dupes.Deleter(open_lib(stale.drive_root), [([out], keep)], action)
        job._run()
        assert [e["error"] for e in job.result["errors"]] == [labels.OUTSIDE]
    assert fingerprint(stale.drive_root) == before


def test_an_archived_photo_can_go_whatever_is_ticked(copies):  # noqa: F811
    lib = open_lib(copies())  # noqa: F811
    p = pid(lib, f"{OUT}/IMG_7.jpg")
    assert archive.archive_files(lib, [p])["archived"] == 1
    pick_folders(lib, [IN], [])
    assert dupes.delete_files(lib, [p])["deleted"] == 1


def test_saving_dates_leaves_it(stale):
    ids = [pid(stale, f"{OUT}/IMG_7.jpg"), pid(stale, f"{IN}/2009 Garden Party/DSC0001.jpg")]
    c = stale.conn()
    before = datefix.before(stale, ids)
    c.executemany("UPDATE photos SET taken_at='2001-02-03T00:00:00', date_source='user' WHERE id=?", [(i,) for i in ids])
    datefix.remember(stale, ids, before)
    c.commit()
    was = fingerprint(stale.drive_root)
    assert datefix.apply(stale)["done"] == 1
    now = fingerprint(stale.drive_root)
    assert {k: v for k, v in was.items() if k.startswith(OUT)}.items() <= now.items()
    pick_folders(stale, [], [])
    assert [i["id"] for i in datefix.plan(stale)["items"]] == ids[:1]  # remembered for when the folder is back


def test_cropping_turning_and_hiding_leave_it(stale):
    out = pid(stale, f"{OUT}/IMG_7.jpg")
    before = fingerprint(stale.drive_root)
    with pytest.raises(crop.CantCrop, match="isn't part of your library"):
        crop.apply(stale, out, [0.1, 0.1, 0.5, 0.5])
    with pytest.raises(crop.CantCrop, match="isn't part of your library"):
        crop.rotate(stale, out, 1)
    key, _ = vault.set_up(stale, "a long passcode 1")
    with pytest.raises(vault.VaultError, match="isn't part of your library"):
        vault.hide_one(stale, key, out)
    assert fingerprint(stale.drive_root) == before


# ------------------------------------------------------------------ the scan that takes them out was stopped
def test_photos_leave_also_when_the_scan_is_stopped(lib, monkeypatch):  # noqa: F811
    files = family_files(lib.drive_root)
    real = ScanJob.start

    def stopped(self):
        self.cancel()
        return real(self)

    monkeypatch.setattr(ScanJob, "start", stopped)
    st, raw, _ = call(lib.url, "/api/scan", {"volume_id": lib.state.drive["volume_id"], "folders": [IN], "skip": []})
    assert st == 200, raw
    lib.state.scan._thread.join(60)
    assert lib.state.scan.state == "cancelled"
    assert live(lib) and all(p.startswith(IN + "/") for p in live(lib))
    monkeypatch.setattr(ScanJob, "start", real)
    assert rescan(lib) == 200
    assert all(p.startswith(IN + "/") for p in live(lib)) and family_files(lib.drive_root) == files


def test_photos_an_older_version_left_behind_leave_at_the_next_scan(stale):
    j = ScanJob(Library(stale.drive_root, stale.lib_dir), picked_folders(stale)["take"])
    j.skip = labels.left_out(stale)
    _read(j)
    assert all(p.startswith(IN + "/") for p in live(stale))
    assert "left your library" in j.message


def test_unticking_the_folder_photos_are_sorted_into_counts_before_the_scan_ran(copies):  # noqa: F811
    """The app's own folder is family by itself, but not against what somebody just picked."""
    lib = open_lib(copies())  # noqa: F811
    picture(lib.drive_root, "Photos/2014/June/one.jpg", 3)
    _read(ScanJob(open_lib(lib.drive_root), ["Photos"]))
    before = picked_folders(lib)
    pick_folders(lib, [IN], [])
    assert not labels.outside(lib)("Photos/2014/June/one.jpg")
    labels.after_picking(lib, before)
    assert labels.outside(lib)("Photos/2014/June/one.jpg")
    assert labels.tidy(lib)["take"] == [IN]


# ------------------------------------------------------------------ sorting into a folder that is there and isn't ticked
def test_sorting_into_an_unticked_folder_asks_and_keeps_what_was_there_out(lib):  # noqa: F811
    root = lib.drive_root
    theirs = ["Photos/2009/June/theirs.jpg", "Photos/Old/theirs2.jpg"]
    for n, rel in enumerate(theirs):
        picture(root, rel, n)
    assert rescan(lib, folders=[IN], skip=[]) == 200
    st, raw, _ = call(lib.url, "/api/reorganize/preview", {"options": {"dest": "Photos"}})
    p = json.loads(raw)
    assert st == 200 and p["joins"] == [{"folder": "Photos", "files": 3}], p  # (and the file that isn't really a photo)
    before = files_only(fingerprint(root))
    st, raw, _ = call(lib.url, "/api/reorganize/apply", {"run": p["run"], "confirm": True})
    assert st == 409 and b"already holds" in raw and files_only(fingerprint(root)) == before
    st, raw, _ = call(lib.url, "/api/reorganize/apply", {"run": p["run"], "confirm": True, "into_unticked": True})
    assert st == 200, raw
    lib.state.reorganizing.thread.join(60)
    assert lib.state.reorganizing.result["moved"] == p["count"] and not lib.state.reorganizing.result["errors"]
    assert "Photos" in picked_folders(lib)["take"]
    mine = live(lib)
    assert any(m.startswith("Photos/2009/June/") for m in mine)
    for _ in range(2):
        assert rescan(lib) == 200
        assert live(lib) == mine and not mine & set(theirs)
    # the next sort doesn't ask again, and leaves them alone
    p = reorganize.plan(lib, {"dest": "Photos", "layout": "year"})
    assert p["joins"] == [] and not {m["from"] for m in p["moves"]} & set(theirs)
    # a photo put there later is a new photo; a file of theirs that is gone gives its name back
    picture(root, "Photos/2009/June/later.jpg", 9)
    # saying that the folder is family takes in everything
    labels.set_label(lib, "Photos", "work")
    labels.set_label(lib, "Photos", "family")
    assert rescan(lib) == 200
    assert set(theirs) | {"Photos/2009/June/later.jpg"} <= live(lib)


def test_a_photo_of_the_library_with_the_name_of_a_file_that_was_there(copies):  # noqa: F811
    lib = open_lib(copies())  # noqa: F811
    picture(lib.drive_root, "Photos/a.jpg", 1)
    pick_folders(lib, [IN], [])
    assert labels.open_for_sorting(lib, ["Photos"]) == 2
    c = lib.conn()
    c.execute("UPDATE photos SET path='Photos/a.jpg' WHERE path=?", (f"{IN}/2009 Garden Party/DSC0001.jpg",))
    c.commit()
    assert labels.kept_out(lib) == {"photos/2009/june/dsc0001.jpg"}


def test_nothing_is_sorted_into_a_work_or_private_folder(copies):  # noqa: F811
    lib = open_lib(copies())  # noqa: F811
    labels.set_label(lib, "Photos", "private")
    with pytest.raises(reorganize.CantReorganize, match="marked Photos as private"):
        reorganize.plan(lib, {"dest": "Photos"})
    assert reorganize.out_of_place(lib) == 0
    labels.set_label(lib, "Photos", "family")
    labels.set_label(lib, "Photos/2009", "work")
    p = reorganize.plan(lib, {"dest": "Photos"})
    assert p["moves"] and not any(m["to"].startswith("Photos/2009/") for m in p["moves"])
    assert any("marked Photos/2009 as work" in s["why"] for s in p["skipped"])


def test_opening_a_folder_keeps_work_and_unticked_folders_inside_it_out(copies):  # noqa: F811
    lib = open_lib(copies())  # noqa: F811
    for n, d in enumerate(("Work", "Kids")):
        picture(lib.drive_root, f"Photos/{d}/x.jpg", n)
    pick_folders(lib, [IN, "Photos/Kids"], [])
    labels._write(lib, {"Photos/Work": "work"})
    labels.open_for_sorting(lib, ["Photos"])
    out = labels.outside(lib)
    assert out("Photos/Work/new.jpg") and not out("Photos/Kids/x.jpg") and not out("Photos/2009/x.jpg")
    assert "photos/kids/x.jpg" not in labels.kept_out(lib)


# ------------------------------------------------------------------ links to other folders
def _link(kind, target, at):
    os.makedirs(os.path.dirname(at), exist_ok=True)
    if kind == "junction":
        if os.name != "nt":
            pytest.skip("junctions are Windows'")
        subprocess.run(["cmd", "/c", "mklink", "/J", at, target], check=True, capture_output=True)
        return
    try:
        os.symlink(target, at, target_is_directory=True)
    except OSError:
        pytest.skip("this computer doesn't let us make links")


@pytest.mark.parametrize("kind", ["junction", "symlink"])
def test_the_scan_walks_past_links_to_other_folders(tmp_path, monkeypatch, kind):
    monkeypatch.setenv("FAMILYPHOTOS_DATA", str(tmp_path / "app"))
    root = messy_drive.build(str(tmp_path / "drive"))
    picture(str(tmp_path), "elsewhere/x.jpg", 5)
    _link(kind, str(tmp_path / "elsewhere"), os.path.join(root, "Family", "link"))
    lib = Library.create(root, os.path.join(root, "_PhotoLibrary"), "Test", "vol-1", "drive")  # noqa: F811
    for folders in (None, ["Family/link"], ["Family"]):
        _read(ScanJob(lib, folders))
        assert not [p for p in live(lib) if p.startswith("Family")]
    assert labels.to_check(lib, "Family") == []
