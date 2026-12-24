"""Manage › Folders you have twice: found by what's in them, read whole before anything can go, and only photos that are the same go."""
import os
import shutil

import pytest

from familyphotos import dupes, labels, oldfolders, samefolders

from .test_app import call, scan
from .test_drive_safety import copies, open_lib, paths_in, ready  # noqa: F401
from .test_labels import lib  # noqa: F401

PICS = "Archive 2020/Pictures"
PARTY = f"{PICS}/2009 Garden Party"
TWIN = "Copies/2009 Garden Party"


def at(root, rel):
    return os.path.join(root, *rel.split("/"))


def write(root, rel, data):
    os.makedirs(os.path.dirname(at(root, rel)), exist_ok=True)
    with open(at(root, rel), "wb") as f:
        f.write(data)


def compare(lib, a, b):  # noqa: F811
    assert samefolders.check_pair(lib, a, b) is None
    job = samefolders.Compare(lib, a, b)
    job._run()
    assert job.ctl.state == "done", job.status()
    return job.result


@pytest.fixture()
def twice(copies):  # noqa: F811
    root = copies()
    shutil.copytree(at(root, PARTY), at(root, TWIN))
    write(root, f"{PARTY}/guest list.doc", b"who came")
    write(root, f"{TWIN}/guest list.doc", b"who came")
    lib = open_lib(root)  # noqa: F811
    scan(lib)
    return lib


def test_the_same_folder_twice_is_found_once_from_its_outermost_name(copies):  # noqa: F811
    root = copies()
    shutil.copytree(at(root, PICS), at(root, "Old PC/Pictures"))
    lib = open_lib(root)  # noqa: F811
    scan(lib)
    assert [(p["a"], p["b"]) for p in samefolders.pairs(lib)][:1] == [(PICS, "Old PC/Pictures")]
    assert not [p for p in samefolders.pairs(lib) if "Garden" in p["a"] + p["b"]]


def test_everything_in_both_is_compared_and_photos_alone_can_go(twice):
    r = compare(twice, PARTY, TWIN)
    ids = {p: i for i, p in paths_in(twice).items()}
    assert sorted(map(tuple, r["sets"])) == sorted((ids[f"{PARTY}/DSC000{n}.jpg"], ids[f"{TWIN}/DSC000{n}.jpg"]) for n in (1, 2, 3))
    assert r["same"] == r["a_files"] == r["b_files"] and not (r["differ"] or r["unread"] or r["only_a"] or r["only_b"])
    assert r["b_stay"] == r["b_files"] - 3


def test_a_file_that_differs_or_is_only_in_one_stays_out_of_it(twice):
    root = twice.drive_root
    with open(at(root, f"{TWIN}/DSC0002.jpg"), "r+b") as f:  # the same size and name, one byte in the middle isn't
        f.seek(os.path.getsize(f.name) // 2)
        b = f.read(1)
        f.seek(-1, os.SEEK_CUR)
        f.write(bytes([b[0] ^ 1]))
    write(root, f"{PARTY}/speech.txt", b"only here")
    write(root, f"{TWIN}/guest list.doc", b"who CAME")
    r = compare(twice, PARTY, TWIN)
    assert r["differ_names"] == ["DSC0002.jpg", "guest list.doc"] and r["only_a_names"] == ["speech.txt"] and r["only_b"] == 0
    assert len(r["sets"]) == 2 and paths_in(twice)[r["sets"][1][0]].endswith("DSC0003.jpg")


def test_taking_the_copies_out_leaves_the_other_folder_and_every_other_file(twice):
    root = twice.drive_root
    r = compare(twice, PARTY, TWIN)
    kept = {n: open(at(root, f"{PARTY}/{n}"), "rb").read() for n in os.listdir(at(root, PARTY))}
    others = {n: open(at(root, f"{TWIN}/{n}"), "rb").read() for n in os.listdir(at(root, TWIN)) if not n.endswith(".jpg")}
    job = dupes.Deleter(twice, [([b], a) for a, b in r["sets"]], "delete")
    job._run()
    assert job.result["deleted"] == 3 and not job.result["errors"]
    assert {n: open(at(root, f"{PARTY}/{n}"), "rb").read() for n in os.listdir(at(root, PARTY))} == kept
    assert {n: open(at(root, f"{TWIN}/{n}"), "rb").read() for n in os.listdir(at(root, TWIN))} == others and "guest list.doc" in others
    assert len(oldfolders.folders(twice)[TWIN]) == 3  # and it still opens under Original folders


def test_a_file_changed_after_the_comparison_is_not_deleted(twice):
    r = compare(twice, PARTY, TWIN)
    a, b = r["sets"][0]
    path = at(twice.drive_root, paths_in(twice)[a])
    with open(path, "r+b") as f:  # the one to keep went bad since
        f.seek(os.path.getsize(path) - 200)
        f.write(b"\0" * 100)
    assert dupes.delete_files(twice, [b], keep_id=a)["deleted"] == 0


def test_a_live_photo_goes_only_when_its_moving_part_is_the_same(twice):
    root = twice.drive_root
    for f, data in ((PARTY, b"moving" * 50), (TWIN, b"MOVING" * 50)):
        write(root, f"{f}/DSC0001.mov", data)
    twice.conn().execute("DELETE FROM photos WHERE path LIKE '%.mov'")
    r = compare(twice, PARTY, TWIN)
    assert r["differ_names"] == ["DSC0001.mov"] and len(r["sets"]) == 2


def test_nothing_is_written_while_comparing(twice):
    def seen():
        return {os.path.join(d, n): os.stat(os.path.join(d, n)).st_mtime_ns for d, _, names in os.walk(twice.drive_root)
                if "_PhotoLibrary" not in d for n in names}
    before = seen()
    compare(twice, PARTY, TWIN)
    assert seen() == before


def test_private_folders_are_not_opened(twice):
    labels.set_label(twice, "Copies", "private")
    assert "Private" in samefolders.check_pair(twice, PARTY, TWIN)
    assert samefolders.check_pair(twice, PARTY, PARTY) and samefolders.check_pair(twice, PICS, PARTY)
    labels.set_label(twice, f"{PARTY}", "family")


def test_the_page_refuses_folders_outside_the_drive(lib):  # noqa: F811
    assert call(lib.url, "/api/same-folders/compare", {"a": "../x", "b": PARTY})[0] == 400
    assert call(lib.url, "/api/same-folders/compare", {"a": "Nowhere", "b": PARTY})[0] == 409
    assert call(lib.url, "/api/same-folders")[0] == 200
