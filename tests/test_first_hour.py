"""What a new family meets in the first hour: searches typed the way people talk, odd dates, tapes, scan messages."""
import os
from datetime import datetime, timedelta

import pytest

from familyphotos import drives, lucky, metadata, search, transcribe
from familyphotos import server as srv_mod
from familyphotos.scanner import _done_words

from .sample_drive import _img
from .test_app import env, lib, paths_of, scan, server  # noqa: F401
from .test_people import _post


def _names(lib, q):  # noqa: F811
    return [os.path.basename(p) for p in paths_of(lib, q)]


def test_search_keeps_letters_with_accents(lib):  # noqa: F811
    P = os.path.join(lib.drive_root, "Pictures", "Odd")
    _img(f"{P}/été à la mer.jpg", (1, 90, 90))
    _img(f"{P}/写真 one.jpg", (90, 1, 90))
    scan(lib)
    assert _names(lib, "été") == ["été à la mer.jpg"]  # was read as "t" and found nearly everything
    assert _names(lib, "写真") == ["写真 one.jpg"]  # was dropped, so every photo showed
    pid = lib.conn().execute("SELECT id FROM photos WHERE filename='DSC0001.jpg'").fetchone()[0]
    lib.set_tag(pid, "People", "José", "user")
    lib.conn().commit()
    for typed in ("José", "jose", "JOSÉ"):
        assert _names(lib, typed) == ["DSC0001.jpg"], typed
    assert [s["label"] for s in srv_mod.suggest_terms(lib, "jos")] == ["José"]


def test_search_finds_apostrophes_either_way(lib):  # noqa: F811
    P = os.path.join(lib.drive_root, "Pictures", "Odd")
    _img(f"{P}/Grandma's 80th.jpg", (1, 90, 90))
    _img(f"{P}/Grandma’s garden.jpg", (90, 90, 1))
    scan(lib)
    both = ["Grandma's 80th.jpg", "Grandma’s garden.jpg"]
    assert _names(lib, "grandma's") == both
    assert set(both) <= set(_names(lib, "grandmas"))  # and "letter from grandma": a plural finds the one too
    assert not search.parse_query(lib, "' - ;")  # punctuation alone isn't a word


@pytest.mark.parametrize("q", ["july 2005", "July 4 2005", "4th july 2005", "summer 2005"])
def test_search_by_month_day_and_season(lib, q):  # noqa: F811
    found = _names(lib, q)
    assert "DSC0001.jpg" in found
    assert ("DSC0004.jpg" in found) == ("4" not in q)  # taken on July 10
    assert not _names(lib, "january 2005") and not _names(lib, "winter 2005")


def test_a_guessed_date_is_not_a_month(lib):  # noqa: F811
    _img(os.path.join(lib.drive_root, "Pictures", "1998", "print.png"), (9, 9, 9), fmt="PNG")  # saved as January 1, 1998
    scan(lib)
    assert _names(lib, "1998") == ["print.png"] and not _names(lib, "january 1998")


def test_dates_in_the_future_are_not_used(tmp_path):
    p = str(tmp_path / "clock ran ahead.jpg")
    _img(p, (1, 2, 3), exif_date="2099:01:01 10:00:00", make="Canon", model="A75")
    info = metadata.read_metadata(p, "clock ran ahead.jpg")
    assert info["date_source"] == "file" and info["taken_at"][:4] != "2099"
    soon = datetime.now() + timedelta(hours=14)  # a camera on another time zone still counts
    _img(p, (1, 2, 3), exif_date=soon.strftime("%Y:%m:%d %H:%M:%S"), make="Canon", model="A75")
    assert metadata.read_metadata(p, "clock ran ahead.jpg")["date_source"] == "exif"


@pytest.mark.parametrize("name,number", [("Tape 12.mp4", 12), ("tape_03.avi", 3), ("VHS #7 birthday.mov", 7), ("Home movies 12 of 42.mp4", 12),
                                         ("1996 Birthday.mp4", None), ("Tape recorder.mp4", None), ("Tape 1998.mp4", None)])
def test_tape_number_from_common_names(name, number):
    assert transcribe.tape_number(name) == number


def test_home_shows_a_copied_photo_once(lib):  # noqa: F811
    # DSC0001.jpg has an exact copy in Copies/
    d = lucky.day(lib, {}, None)
    for _ in range(40):
        if d["date"] == "2005-07-04":
            break
        d = lucky.day(lib, {}, None)
    assert d["date"] == "2005-07-04" and d["count"] == len(d["items"]) == 2
    r = srv_mod.on_this_day(lib, {"md": ["07-04"], "y": ["2020"]})
    assert [len(g["items"]) for g in r["groups"] if g["year"] == 2005] == [2]


def test_on_this_day_leaves_out_files_without_a_picture(lib):  # noqa: F811
    r = srv_mod.on_this_day(lib, {"md": ["08-02"], "y": ["2020"]})  # a 1994 letter (.txt) is from that day
    assert not any(i["filename"].endswith(".txt") for g in r["groups"] for i in g["items"])


def test_scan_messages_are_sentences():
    assert _done_words(9, 9, 0) == "All done: 9 files added."
    assert _done_words(9, 1, 2) == "All done: 1 file added and 2 files updated."
    assert _done_words(9, 0, 0) == "All done. Nothing new since last time."
    assert _done_words(0, 0, 0) == "No photos or videos were found here."


def test_birth_dates_as_people_write_them(lib, server):  # noqa: F811
    assert _post(server, "/api/open", {"volume_id": drives.list_drives()[0]["volume_id"]})[0] == 200
    for typed, kept in (("July 4 1950", "1950-07-04"), ("3/21/1985", "1985-03-21"), ("1985", "1985"), ("1985-03-21", "1985-03-21")):
        assert _post(server, "/api/people", {"name": "Robin Testperson", "birth_date": typed})[0] == 200
        assert [p["birth_date"] for p in lib.people() if p["name"] == "Robin Testperson"] == [kept]
    status, r = _post(server, "/api/people", {"name": "Robin Testperson", "birth_date": "long ago"})
    assert status == 400 and "March 21 1985" in r["error"]
