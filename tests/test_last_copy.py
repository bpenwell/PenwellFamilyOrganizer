"""An extra copy can go from anywhere it does no harm; the last copy of a photo takes a second yes."""
import json
import os
import shutil

import pytest

from familyphotos import archive, dupes, safety

from .test_app import call, env, scan  # noqa: F401  (env: fixture)
from .test_manage import base  # noqa: F401  (fixture)
from .test_drive_safety import copies, open_lib, ready  # noqa: F401  (fixtures)

APPLE = "Archive 2020/Old Mac/iPhoto Library.photolibrary/Masters/2010/01.jpg"
PAGE = "Archive 2020/Saved pages/News_files/photo.jpg"
DISC = "Archive 2020/Discs/Tour/VIDEO_TS/cover.jpg"


def pid(lib, path):
    return lib.conn().execute("SELECT id FROM photos WHERE path=?", (path,)).fetchone()[0]


@pytest.fixture()
def lib(copies):  # noqa: F811
    root = copies()
    for i, p in enumerate((APPLE, PAGE, DISC)):  # each of them once more, in a folder of the family's
        shutil.copy2(os.path.join(root, p), os.path.join(root, "Archive 2020", "Pictures", f"again {i}.jpg"))
    lib = open_lib(root)
    scan(lib)
    return lib


@pytest.mark.parametrize("path,n", [(APPLE, 0), (PAGE, 1)])
@pytest.mark.parametrize("act", [dupes.delete_files, archive.archive_files])
def test_an_extra_copy_goes_from_an_apple_library_or_a_saved_page(lib, path, n, act):
    keep = pid(lib, f"Archive 2020/Pictures/again {n}.jpg")
    r = act(lib, [pid(lib, path)], keep_id=keep)
    assert not r["errors"] and not os.path.exists(lib.abs_path(path))
    assert os.path.isfile(lib.abs_path(f"Archive 2020/Pictures/again {n}.jpg"))


def test_an_extra_copy_goes_when_the_one_kept_is_inside_the_apple_library(lib):
    assert dupes.delete_files(lib, [pid(lib, "Archive 2020/Pictures/again 0.jpg")], keep_id=pid(lib, APPLE))["deleted"] == 1
    assert os.path.isfile(lib.abs_path(APPLE))


@pytest.mark.parametrize("act", [dupes.delete_files, archive.archive_files])
def test_a_dvd_keeps_its_files_and_the_message_says_so(lib, act):
    r = act(lib, [pid(lib, DISC)], keep_id=pid(lib, "Archive 2020/Pictures/again 2.jpg"))
    assert "A DVD stops working" in r["errors"][0]["error"] and os.path.isfile(lib.abs_path(DISC))


def test_only_copies_that_can_go_are_ticked_by_the_app(lib):
    safe = {i["path"]: g["safe"] for g in dupes.find_groups(lib, include_similar=False)["groups"] for i in g["items"]}
    assert safe[APPLE] and not safe[PAGE] and not safe[DISC]


def test_the_copy_in_a_folder_of_the_family_is_the_one_to_keep(lib):
    names = {r["id"]: r["path"] for r in lib.conn().execute("SELECT id, path FROM photos")}
    keeps = {names[g["keep"]] for g in dupes.find_groups(lib, include_similar=False)["groups"]}
    assert {f"Archive 2020/Pictures/again {n}.jpg" for n in range(3)} <= keeps


@pytest.mark.parametrize("folder,what", [
    ("PC/MobileSync/Backup/ab", "a phone backup"), ("x/VIDEO_TS", "a DVD"), ("Mac/Tool.app/Contents", "a program"),
    ("Mac/Photos Library.photoslibrary/originals/A", None), ("Saved/News_files", None), ("Photos/my app", None), ("", None),
])
def test_what_stops_working_without_a_file(folder, what):
    assert safety.breaks(folder) == what


def test_the_last_copy_is_counted(lib):
    a, b = pid(lib, APPLE), pid(lib, "Archive 2020/Pictures/again 0.jpg")
    look = lambda *sets: dupes.last_copies(lib, list(sets))  # noqa: E731
    assert look(([a], None)) == {"last": 0, "apple": 1}  # the other copy stays
    assert look(([a, b], None))["last"] == 1  # one picture, both of its files
    assert look(([a], b))["last"] == 0
    assert look(([a], b), ([b], None))["last"] == 1  # the one to keep goes in another set
    os.remove(lib.abs_path("Archive 2020/Pictures/again 0.jpg"))  # tidied up in File Explorer since
    assert look(([a], None))["last"] == 1


def test_the_app_refuses_the_last_copy_without_a_second_yes(base):  # noqa: F811
    items = json.loads(call(base, "/api/photos?limit=500")[1])["items"]
    one = next(i["id"] for i in items if json.loads(call(base, "/api/delete/look", {"sets": [{"ids": [i["id"]]}]})[1])["last"])
    body = {"sets": [{"ids": [one]}], "confirm": True}
    st, r, _ = call(base, "/api/delete", body)
    assert st == 400 and "last copy" in json.loads(r)["error"]
    assert call(base, "/api/duplicates/delete", {"ids": [one]})[0] == 400
    assert call(base, "/api/delete", {**body, "last_ok": True})[0] == 200
