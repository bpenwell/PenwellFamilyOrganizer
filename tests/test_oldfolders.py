"""Manage › Original folders: a set can always be opened by its old name, whatever was sorted, renamed or thrown out as a copy."""
import json

import pytest

from familyphotos import dupes, foldernames, oldfolders, reorganize

from .test_app import call
from .test_drive_safety import copies, open_lib, paths_in, ready, run, sort  # noqa: F401
from .test_labels import lib, say  # noqa: F401

A = "Archive 2020"
PARTY = f"{A}/Pictures/2009 Garden Party"


def sets(lib):  # noqa: F811
    return {f: [(r[0], r[1]) for r in rows] for f, rows in oldfolders.folders(lib).items()}


@pytest.mark.parametrize("layout", list(reorganize.LAYOUTS))
def test_every_folder_opens_as_before_after_a_sort_and_after_the_next_one(copies, layout):  # noqa: F811
    lib = open_lib(copies())  # noqa: F811
    before = sets(lib)
    assert [n for n, _ in before[PARTY]] == ["DSC0001.jpg", "DSC0002.jpg", "DSC0003.jpg"]
    p, _ = sort(lib, layout=layout, names="date", work="move")
    assert p["moves"] and not any(x.startswith(PARTY) for x in paths_in(lib).values())
    assert sets(lib) == before
    p2, _ = sort(lib, layout="year")
    assert sets(lib) == before
    t = oldfolders.tree(lib)
    assert t[PARTY]["moved"] == t[PARTY]["count"] == 3
    got = oldfolders.page(lib, t, PARTY)
    assert [i["first_name"] for i in got["items"]] == ["DSC0001.jpg", "DSC0002.jpg", "DSC0003.jpg"]
    run(lib, p2["run"], undo=True)
    assert sets(lib) == before


def test_a_deleted_copy_is_stood_in_for_by_the_one_that_was_kept(copies):  # noqa: F811
    lib = open_lib(copies())  # noqa: F811
    ids = {p: i for i, p in paths_in(lib).items()}
    keep, gone = ids[f"{A}/Kids/For the calendar/best.jpg"], ids[f"{PARTY}/DSC0003.jpg"]
    assert dupes.delete_files(lib, [gone], keep_id=keep)["deleted"] == 1
    assert sets(lib)[PARTY][2] == ("DSC0003.jpg", keep)
    sort(lib, layout="year")
    assert sets(lib)[PARTY][2] == ("DSC0003.jpg", keep) and sets(lib)[f"{A}/Kids/For the calendar"] == [("best.jpg", keep)]


def test_a_photo_from_two_drives_is_in_both_folders(copies):  # noqa: F811
    lib = open_lib(copies())  # noqa: F811
    assert foldernames.also_in(lib, f"{PARTY}/DSC0001.jpg", "Trips/Lake/a.jpg")
    pid = {p: i for i, p in paths_in(lib).items()}[f"{PARTY}/DSC0001.jpg"]
    assert sets(lib)["Trips/Lake"] == [("a.jpg", pid)] and (("DSC0001.jpg", pid) in sets(lib)[PARTY])


def test_archived_and_left_out_photos_are_not_shown(copies):  # noqa: F811
    lib = open_lib(copies())  # noqa: F811
    c = lib.conn()
    c.execute("UPDATE photos SET status='archived' WHERE path=?", (f"{PARTY}/DSC0001.jpg",))
    c.execute("UPDATE photos SET status='missing' WHERE path=?", (f"{PARTY}/DSC0002.jpg",))
    assert [n for n, _ in sets(lib)[PARTY]] == ["DSC0003.jpg"]


def test_the_page(lib):  # noqa: F811
    get = lambda q: json.loads(call(lib.url, "/api/original-folders?" + q)[1])  # noqa: E731
    top = get("")
    assert [f["name"] for f in top["folders"]] == [A]
    assert top["count"] == lib.conn().execute(f"SELECT COUNT(*) FROM photos p WHERE {oldfolders.LIVE}").fetchone()[0]
    hit = get("q=garden+party")
    assert [f["path"] for f in hit["folders"]] == [PARTY] and hit["folders"][0]["show"]
    assert get("q=" + "zzz")["total"] == 0
    page = get("path=" + PARTY.lower().replace(" ", "%20"))
    assert page["path"] == PARTY and page["own"] == 3 and page["moved"] == 0
    assert call(lib.url, "/api/original-folders?path=Nowhere")[0] == 404
    say(lib, f"{A}/Kids", "private")  # a private folder's name isn't in here either
    assert get("q=calendar")["total"] == 0


def test_a_long_folder_comes_in_pages(copies):  # noqa: F811
    lib = open_lib(copies())  # noqa: F811
    t = oldfolders.tree(lib)
    a, b = oldfolders.page(lib, t, PARTY, 0, 2), oldfolders.page(lib, t, PARTY, 2, 2)
    assert [i["first_name"] for i in a["items"] + b["items"]] == ["DSC0001.jpg", "DSC0002.jpg", "DSC0003.jpg"] and a["own"] == 3


def test_the_photo_says_what_its_folder_said_also_after_a_sort(copies):  # noqa: F811
    from familyphotos import server

    from .sample_drive import _img
    from .test_app import scan

    root = copies()
    for n, f in enumerate(("1970-1980", "2008 - Maybe - Lake", "2008 Lake")):
        _img(f"{root}/Prints/{f}/print {n}.jpg", (200, 20 * n, 90), size=(320, 240))
    lib = open_lib(root)  # noqa: F811
    scan(lib)
    sort(lib, layout="year")
    server.STATE.__init__()
    server.STATE.lib = lib
    try:
        ids = {p.rpartition("/")[2]: i for i, p in paths_in(lib).items()}
        said = [server.photo_detail(ids[f"print {n}.jpg"])["date_said"] for n in range(3)]
    finally:
        server.STATE.__init__()
    assert said == [{"when": "1970-1980", "folder": "1970-1980"}, {"when": "Maybe 2008", "folder": "2008 - Maybe - Lake"}, None]
