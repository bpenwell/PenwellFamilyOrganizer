"""Browser test for the panel on top of Events: the parts with their photos and dates, Keep together, Split and Undo."""
import pytest

from .test_app import env  # noqa: F401  (fixture)
from .test_ui_organize import page  # noqa: F401  (fixture)
from .test_ui_screenshots import _shot

DAYS = [  # folder, name, the parts: (photos, first day, where the date is from)
    ("Pictures/Phone pics/2016-12", None, [(4, "2016-12-20T10:00:00", "exif"), (2, "2017-01-02T09:00:00", "exif")]),
    ("Pictures/Phone pics/2017-03", None, [(3, "2017-03-04T10:00:00", "exif"), (1, "2017-03-19T10:00:00", "exif")]),
    ("Pictures/Marsh", "2004 family photos by the marsh", [(5, "2004-06-12T10:00:00", "exif"), (3, "2004-01-01T12:00:00", "folder")]),
    ("Pictures/Christmas", "Christmas 2011", [(3, "2011-12-24T08:00:00", "exif"), (1, "2011-12-24T20:30:00", "exif")]),
    ("Pictures/Kids", "Kids at the playground", [(3, "2008-05-01T10:00:00", "exif")] + [(1, f"2008-0{m}-01T10:00:00", "exif") for m in range(6, 10)]),
]


@pytest.fixture()
def mixed(page):  # noqa: F811
    from familyphotos import server

    lib = server.STATE.lib
    c = lib.conn()
    thumbs = [r[0] for r in c.execute("SELECT thumb FROM photos WHERE thumb IS NOT NULL AND kind='photo' ORDER BY id")]
    c.execute("UPDATE events SET status='confirmed'")  # only the made-up ones are offered
    n = 0
    for folder, name, parts in DAYS:
        ev = c.execute("INSERT INTO events(folder, name, status, photo_count) VALUES (?,?,?,1)", (folder, name, "tagged" if name else "untagged")).lastrowid
        for count, day, source in parts:
            for _ in range(count):
                n += 1
                c.execute("INSERT INTO photos(path, folder, filename, ext, kind, size, mtime, taken_at, date_source, thumb, event_id, status)"
                          " VALUES (?,?,?,'.jpg','photo',1,1,?,?,?,?,'ok')", (f"{folder}/{n}.jpg", folder, f"{n}.jpg", day, source, thumbs[n % len(thumbs)], ev))
    c.execute("UPDATE events SET photo_count=(SELECT COUNT(*) FROM photos p WHERE p.event_id=events.id)")
    c.commit()
    return lib


def test_look_keep_split_and_undo(page, mixed):  # noqa: F811
    page.goto(page.url.split("#")[0] + "#/events")
    page.wait_for_selector(".split-ev h3:has-text('5 events hold photos from different times')")
    page.wait_for_selector(".event")
    assert page.locator(".se-list > li").count() == 3
    _shot(page, "panel")
    page.click(".se-all")
    rows = page.locator(".se-list > li")
    assert rows.count() == 5
    assert page.evaluate("document.activeElement.matches('.se-list > li:nth-child(4)')")
    text = page.locator(".split-ev").inner_text()
    for words in ("December 2016", "In the folder Phone pics", "January 2, 2017\n2 photos\nGets its own event", "March 4, 2017", "March 19, 2017\n1 photo\n",
                  "About 2004\n3 photos, date is a guess", "December 24, 2011, 8:30", "and 2 more events"):
        assert words in text.replace("\u202f", " "), words
    _shot(page, "all")
    page.set_viewport_size({"width": 390, "height": 860})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.set_viewport_size({"width": 1280, "height": 900})

    page.click("button[aria-label='Keep Christmas 2011 together']")
    page.wait_for_selector(".split-ev h3:has-text('4 events hold')")
    page.click("#toast .toast-act")
    page.wait_for_selector(".split-ev h3:has-text('5 events hold')")
    page.click("button[aria-label='Keep Christmas 2011 together']")
    page.wait_for_selector(".split-ev h3:has-text('4 events hold')")

    cards = page.locator(".event").count()
    page.locator(".se-split").first.click()
    page.wait_for_selector(".split-ev h3:has-text('4 events split')")
    assert "You have 7 new events without a name." in page.locator(".split-ev").inner_text()
    assert page.evaluate("document.activeElement.id") == "split-ev-title"
    page.wait_for_function("n => document.querySelectorAll('.event').length === n", arg=cards + 7)  # the cards below follow
    _shot(page, "done")
    page.click(".split-ev button:has-text('Undo')")
    page.wait_for_selector(".split-ev h3:has-text('4 events hold')")
    page.wait_for_function("n => document.querySelectorAll('.event').length === n", arg=cards)
    assert not page.errors
