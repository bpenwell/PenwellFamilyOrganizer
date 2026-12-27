"""Photos dated before somebody in them was born (tooearly.py): who counts, what is offered instead, and that nothing changes without a yes."""
import os

import pytest

from familyphotos import claude_tags, datefix, printed, tooearly
from familyphotos.metadata import date_from_filename

from .manage_boxes import open_tool
from .sample_drive import _img
from .test_app import call, env, lib, scan  # noqa: F401  (fixtures and helpers)
from .test_filing import _apply, _photo, _state, _until
from .test_phones import base, setup  # noqa: F401  (fixtures)
from .test_ui import app_url, page  # noqa: F401  (fixtures)

BORN = "2003-06-12"


@pytest.fixture()
def put(lib):  # noqa: F811
    return _putter(lib)


def _putter(lib):  # noqa: F811
    n = [0]

    def add(path, taken, *people, source="exif", tag="user", confidence=1.0):
        n[0] += 1
        _img(os.path.join(lib.drive_root, *path.split("/")), (n[0] * 37 % 255, n[0] * 91 % 255, 120))
        scan(lib)
        c = lib.conn()
        pid = c.execute("SELECT id FROM photos WHERE path=?", (path,)).fetchone()[0]
        c.execute("UPDATE photos SET taken_at=?, date_source=? WHERE id=?", (taken if "T" in taken else taken + "T10:20:30", source, pid))
        for p in people:
            lib.set_tag(pid, "People", p, tag, confidence, "ok")
        c.commit()
        return pid
    return add


def listed(lib):  # noqa: F811
    return {r["id"]: r for r in tooearly.listing(lib)["photos"]}


@pytest.mark.parametrize("when, birth, want", [
    ("1959-10-24T00:00:01", BORN, True), ("2003-06-10T08:00:00", BORN, True),
    ("2003-06-11T23:00:00", BORN, False),  # a clock in another time zone
    ("2003-06-12T08:00:00", BORN, False), ("2003-01-01T00:00:00", BORN, False), ("2003-01-01T12:00:00", BORN, False),  # "2003": the whole year
    ("2003-01-01T10:31:07", BORN, True), ("2003-06-01T12:00:00", BORN, False), ("2003-05-01T12:00:00", BORN, True), ("2002", BORN, True), ("2003", BORN, False),
    ("2002-12-20T10:00:00", "2003", True), ("2003-01-02T10:00:00", "2003", False), (None, BORN, False), ("1959-10-24", None, False), ("1959-10-24", "soon", False)])
def test_before_somebody_was_born(when, birth, want):
    assert tooearly.before_birth(when, birth) is want


def test_only_confirmed_people_count(lib, put):  # noqa: F811
    lib.set_person("Theo", BORN, "")
    lib.set_person("Rosa", "", "")
    yes = put("Box/a/a.jpg", "1959-10-24", "Theo", "Rosa")
    named = put("Box/b/b.jpg", "1959-10-24", "Theo", tag="face")
    put("Box/c/c.jpg", "1959-10-24", "Theo", tag="face", confidence=0.8)  # the app only thinks so
    put("Box/d/d.jpg", "1959-10-24", "Theo", tag="claude", confidence=0.9)
    put("Box/e/e.jpg", "1959-10-24", "Rosa")
    put("Box/f/f.jpg", "2010-10-24", "Theo")
    tape = put("Box/g/g.jpg", "1999-10-24", "Theo")  # an album page: another of its days fits
    datefix.set_other_days(lib.conn(), tape, ["2005-01-02"])
    lib.conn().commit()
    archived = put("Box/h/h.jpg", "1959-10-24", "Theo")
    lib.conn().execute("UPDATE photos SET status='archived' WHERE id=?", (archived,))
    lib.conn().commit()
    assert set(listed(lib)) == {yes, named} and tooearly.waiting(lib) == 2
    assert listed(lib)[yes]["people"] == [{"name": "Theo", "born": "June 12, 2003"}]


def test_a_better_date(lib, put):  # noqa: F811
    lib.set_person("Theo", BORN, "")
    c = lib.conn()
    for i, day in ((1, "2009-07-04"), (2, "2009-07-04"), (4, "2009-07-04")):
        put(f"Box/lake/IMG_{i}.jpg", day, "Theo")
    for i in range(3):
        put(f"Box/more/{i}.jpg", "2012-03-04", "Theo")  # most of his photos are fine, so his birth date is too
    beside = put("Box/lake/IMG_3.jpg", "1959-10-24", "Theo")
    folder = put("Box/2014/07/29/20140729-071236/x1/DSC_1959.jpg", "1959-10-24", "Theo")
    too_old = put("Box/1994-07 Lake/z.jpg", "1959-10-24", "Theo")  # Theo wasn't there in 1994 either: only the file's own date is left
    os.utime(os.path.join(lib.drive_root, "Box", "1994-07 Lake", "z.jpg"), (1262304000 + 86400 * 40,) * 2)
    nothing = put("Box/n/n.jpg", "1959-10-24", "Theo")
    stamp = put("Box/s/s.jpg", "1959-10-24", "Theo")
    c.execute("INSERT INTO printed_dates(photo_id, date, other, score) VALUES (?,'1998-06-07','2008-07-06',0.95)", (stamp,))
    lib.conn().commit()
    by_hand = put("Box/2015-08/h.jpg", "1959-10-24", "Theo", source="user")
    c.commit()
    r = listed(lib)
    assert (r[beside]["date"], r[beside]["why"], r[beside]["sure"]) == ("2009-07-04", "From the photos next to it", True)
    assert (r[folder]["date"], r[folder]["label"], r[folder]["sure"]) == ("2014-07-29", "July 29, 2014", True)
    assert r[too_old]["why"] == "The day the file was saved" and not r[too_old]["sure"]
    assert r[too_old]["date"] == "2010-02-10" and r[nothing]["date"] is None and r[nothing]["label"] is None  # (that file was only saved today)
    assert r[stamp]["date"] == "2008-07-06" and not r[stamp]["sure"]
    assert r[by_hand]["date"] == "2015-08" and not r[by_hand]["sure"]  # the family set that date: never ticked for them


def test_yes_undo_and_the_date_is_right(lib, put):  # noqa: F811
    lib.set_person("Theo", BORN, "")
    a, b = put("Box/a/a.jpg", "1959-10-24", "Theo"), put("Box/b/b.jpg", "1959-10-24", "Theo")
    was = lambda i: tuple(lib.conn().execute("SELECT taken_at, date_source FROM photos WHERE id=?", (i,)).fetchone())  # noqa: E731
    before = was(a)
    assert tooearly.use(lib, [{"id": a, "date": "2014-07"}]) == [a]
    assert was(a) == ("2014-07-01T12:00:00", "user") and set(listed(lib)) == {b}
    datefix.forget(lib, [a])
    assert was(a) == before and set(listed(lib)) == {a, b}
    assert tooearly.on_page(lib.conn(), b, before[0])
    tooearly.date_is_right(lib, [b])
    assert set(listed(lib)) == {a} and not tooearly.on_page(lib.conn(), b, before[0])
    lib.conn().execute("UPDATE photos SET taken_at='1960-01-05T10:00:00' WHERE id=?", (b,))  # another date: asked again
    assert set(listed(lib)) == {a, b}
    with pytest.raises(ValueError):
        tooearly.use(lib, [{"id": a, "date": "soon"}])


def test_a_birth_date_that_looks_wrong(lib, put):  # noqa: F811
    lib.set_person("Rosa", "1985", "")  # she was born in 1958
    for i in range(6):
        put(f"Box/1970/{i}.jpg", f"1961-02-0{i + 1}", "Rosa")
    r = tooearly.listing(lib)
    assert r["doubt"] == [{"name": "Rosa", "n": 6, "of": 6, "born": "1985"}] and not any(x["sure"] for x in r["photos"])


def test_no_other_part_offers_a_date_before_birth(lib, put):  # noqa: F811
    from familyphotos import server

    lib.set_person("Theo", BORN, "")
    c = lib.conn()
    pid = put("Box/a/a.jpg", "2016-01-02", "Theo", source="file")
    put("Box/a/b.jpg", "1995-05-05")
    ok = put("Box/a/c.jpg", "2009-05-05")
    c.execute("INSERT INTO printed_dates(photo_id, date, score) VALUES (?,'1998-06-22',0.95)", (pid,))
    c.commit()
    row = next(r for r in printed.to_answer(lib) if r["id"] == pid)
    assert row["early"] == ["Theo"] and not row["sure"] and pid not in printed.accept(lib)
    assert claude_tags._apply_date_estimate(lib, [pid], {"date": "1998-06-22", "confidence": 0.9}) == 0
    assert claude_tags._apply_date_estimate(lib, [pid], {"date": "2008-06-22", "confidence": 0.9}) == 1
    server.STATE.__init__()
    server.STATE.lib = lib
    assert [s["id"] for s in server.date_suggestions(pid)["suggestions"]] == [ok]


def test_the_width_of_a_small_copy_is_no_date():
    for name, want in {"DSC_1959_1024.jpg": None, "IMG_2014_1024.JPG": None, "DSC_1959_1024 (1).jpg": None, "1959-1024x768.jpg": None,
                       "7-4-1994_1024.jpg": "1994-07-04", "IMG_20090704_1024.jpg": "2009-07-04", "2009-10-24.jpg": "2009-10-24",
                       "IMG_20091024.jpg": "2009-10-24", "20091024_1024.jpg": "2009-10-24", "IMG_2009_0704.jpg": "2009-07-04"}.items():
        assert (date_from_filename(name) or "")[:10] == (want or ""), name


def test_dates_read_from_a_width_are_put_right_after_the_update(base):  # noqa: F811
    url, lib = base  # noqa: F811
    root = lib.drive_root
    _img(os.path.join(root, "Pictures", "Thumbnails", "2014", "07", "29", "20140729-071236", "abc", "DSC_1959_1024.jpg"), (40, 90, 200))
    _img(os.path.join(root, "Pictures", "Party", "20091024_1024.jpg"), (140, 90, 20))
    scan(lib)
    row = _photo(lib, "DSC_1959_1024.jpg")
    assert row["taken_at"][:10] == "2014-07-29" and row["date_source"] == "folder"
    # how the version before left it: dated 1959 and sorted there
    lib.conn().execute("UPDATE photos SET taken_at='1959-10-24T00:00:00', date_source='filename' WHERE id=?", (row["id"],))
    lib.conn().commit()
    _apply(lib)
    assert _photo(lib, "DSC_1959_1024.jpg")["path"] == "Photos/1959/October/DSC_1959_1024.jpg"
    lib.meta_set("names_read", "1")
    st = _state()
    vid = st.drive["volume_id"]
    st.__init__()
    call(url, "/api/open", {"volume_id": vid})
    _until(lambda: _photo(lib, "DSC_1959_1024.jpg")["path"] == "Photos/2014/July/DSC_1959_1024.jpg")
    assert _photo(lib, "DSC_1959_1024.jpg")["taken_at"][:10] == "2014-07-29"
    assert _photo(lib, "20091024_1024.jpg")["taken_at"][:10] == "2009-10-24"


def test_the_dates_page(page):  # noqa: F811
    lib = _state().lib  # noqa: F811
    add = _putter(lib)
    lib.set_person("Theo", BORN, "")
    a = add("Box/2014-07-29/a.jpg", "1959-10-24", "Theo")
    b = add("Box/2015-08-02/b.jpg", "1958-10-24", "Theo")
    page.evaluate("S.view = 'manage'; S.tool = null; renderView()")
    open_tool(page, "dates")
    page.wait_for_selector(".early-panel .pd-tile")
    text = page.inner_text(".early-panel")
    assert "2 photos have a date from before somebody in them was born" in text and "Theo was born June 12, 2003" in text and "July 29, 2014" in text
    page.locator(".early-panel .pd-tile", has_text="August 2, 2015").locator("button:has-text('Date is right')").click()
    page.wait_for_function("document.querySelectorAll('.early-panel .pd-tile').length === 1")
    page.click(".early-panel button:has-text('Use this date')")
    page.wait_for_function("document.querySelector('#toast').textContent.includes('Date fixed for 1 photo')")
    page.wait_for_function("document.querySelector('.early-panel').hidden")
    assert _photo(lib, "a.jpg")["taken_at"] == "2014-07-29T12:00:00" and _photo(lib, "b.jpg")["taken_at"][:4] == "1958"
    page.click("#toast button:has-text('Undo')")
    page.wait_for_selector(".early-panel .pd-tile")
    # the photo's own page says why, and so does Fix the date while typing
    page.click(".early-panel .fd-pic")
    page.wait_for_selector(".viewer .early-line")
    assert "Theo wasn't born until June 12, 2003." in page.inner_text(".viewer .early-line") and "-4" not in page.inner_text(".viewer")
    page.click(".viewer button:has-text('Wrong date?')")
    page.fill(".modal input[aria-label=Date]", "1999")
    page.wait_for_selector(".modal .fd-says .early-line")
    page.fill(".modal input[aria-label=Date]", "2009")
    page.wait_for_function("document.querySelector('.fd-says').textContent.includes('2009') && !document.querySelector('.fd-says .early-line')")
    assert a and b and not page.errors
