"""A photo or video with more than one date: typing them, finding the photo by any of them, and undo."""
import json

import pytest

from familyphotos import datefix, search
from familyphotos.server import on_this_day

from .test_app import call, env, lib  # noqa: F401  (fixtures)
from .test_manage import base  # noqa: F401  (fixture)

SHEET = "11/27/1999, 11/28/1999, 12/25/1999"


@pytest.mark.parametrize("text, want", [
    (SHEET, ["1999-11-27", "1999-11-28", "1999-12-25"]),
    ("July 4, 1987", ["1987-07-04"]),
    ("July 4, 1987, Dec 25, 1987", ["1987-07-04", "1987-12-25"]),
    ("Nov 27 1999; Dec 25 1999", ["1999-11-27", "1999-12-25"]),
    ("7/4/1987 and 1988", ["1987-07-04", "1988"]),
    ("12/25/1999, 12/25/1999", ["1999-12-25"]),
])
def test_typed_dates(text, want):
    assert datefix.parse_typed_dates(text) == want


def test_the_message_names_the_date_with_the_typo():
    with pytest.raises(ValueError, match="12/13/19999"):
        datefix.parse_typed_dates("11/27/1999, 12/13/19999, 12/25/1999")


def _set(base, pid, text):  # noqa: F811
    status, body, _ = call(base, "/api/tags", {"ids": [pid], "date": text})
    assert status == 200, body


def _photo(lib, kind="photo"):  # noqa: F811
    pid = lib.conn().execute("SELECT id FROM photos WHERE kind='photo' AND status='ok' AND thumb IS NOT NULL ORDER BY id").fetchone()[0]
    if kind != "photo":  # (the made-up drive has a video only where ffmpeg is there to make one)
        lib.conn().execute("UPDATE photos SET kind=? WHERE id=?", (kind, pid))
        lib.conn().commit()
    return pid


def _found(lib, q):  # noqa: F811
    where, args = search.build_where(lib, {}, search.parse_query(lib, q))
    return {r[0] for r in lib.conn().execute(f"SELECT p.id FROM photos p WHERE {where}", args)}


@pytest.mark.parametrize("kind", ["photo", "video"])
def test_found_by_every_date_and_undone(lib, base, kind):  # noqa: F811
    pid = _photo(lib, kind)
    was = tuple(lib.conn().execute("SELECT taken_at, date_source FROM photos WHERE id=?", (pid,)).fetchone())
    _set(base, pid, SHEET)
    assert tuple(lib.conn().execute("SELECT taken_at, date_source FROM photos WHERE id=?", (pid,)).fetchone()) == ("1999-11-27T12:00:00", "user")
    assert datefix.other_days(lib.conn(), pid) == ["1999-11-28", "1999-12-25"]
    for q in ("christmas 1999", "thanksgiving 1999", "december 1999", "december 25", "november 1999"):
        assert pid in _found(lib, q), q
    for q in ("halloween 1999", "december 24", "december 1998", "new years 1999"):
        assert pid not in _found(lib, q), q
    groups = on_this_day(lib, {"md": ["12-25"]})["groups"]
    assert pid in {p["id"] for g in groups for p in g["items"]}
    d = json.loads(call(base, f"/api/photo/{pid}")[1])
    assert d["other_dates"] == ["November 28, 1999", "December 25, 1999"]
    # one date typed over it replaces them, and each change can be undone
    _set(base, pid, "7/4/1987")
    assert datefix.other_days(lib.conn(), pid) == [] and pid not in _found(lib, "christmas 1999")
    datefix.forget(lib, [pid])
    now = tuple(lib.conn().execute("SELECT taken_at, date_source FROM photos WHERE id=?", (pid,)).fetchone())
    assert now == was and datefix.other_days(lib.conn(), pid) == []


def test_a_christmas_tag_finds_the_page_with_that_day(lib, base):  # noqa: F811
    pid = _photo(lib)
    lib.tag_id("Events", "Christmas")
    lib.conn().commit()
    _set(base, pid, SHEET)
    assert [c["type"] for c in search.parse_query(lib, "christmas")] == ["tag"]
    assert pid in _found(lib, "christmas")


def test_the_new_years_eve_words(lib, base):  # noqa: F811
    pid = _photo(lib)
    _set(base, pid, "11/27/1999, 12/31/1999")
    assert pid in _found(lib, "new year's eve") and pid in _found(lib, "new years") and pid not in _found(lib, "new year's day")


def test_date_parse_says_them_all(base):  # noqa: F811
    from urllib.parse import quote

    r = json.loads(call(base, "/api/date-parse?q=" + quote("11/27/1999, 12/25/1999"))[1])
    assert (r["label"], r["more"]) == ("November 27, 1999", ["December 25, 1999"])
