"""Random photos (lucky.py, carousel.js, lucky.js): the ones on the search page, the Slideshow with its choices, A day from the past."""
import datetime
import json
import os

import pytest

from familyphotos import lucky, server as srv_mod

from .test_app import env, lib, scan  # noqa: F401  (fixtures and helper)
from .test_ui import app_url, page, settle  # noqa: F401  (fixtures and helper)

TODAY = datetime.date(2026, 12, 21)


def _live_ids(lib):
    return [r[0] for r in lib.conn().execute(
        "SELECT id FROM photos WHERE status NOT IN ('missing','archived') AND kind='photo' AND thumb IS NOT NULL ORDER BY id")]


def test_pick_only_live_photos_and_skips_recent(lib):  # noqa: F811
    ids = _live_ids(lib)
    assert len(ids) >= 3
    c = lib.conn()
    c.execute("UPDATE photos SET status='archived' WHERE id=?", (ids[0],))
    c.commit()
    seen = {lucky.pick(lib, {})["photo"]["id"] for _ in range(60)}
    assert ids[0] not in seen and seen <= set(ids[1:])
    assert len(seen) > 1  # it really is random
    # recently shown ones don't come straight back while there are others
    skip = ids[1:-1]
    for _ in range(10):
        assert lucky.pick(lib, {"skip": ",".join(map(str, skip))})["photo"]["id"] == ids[-1]
    # every photo skipped: still answers with one
    assert lucky.pick(lib, {"skip": ",".join(map(str, ids))})["photo"]["id"] in ids[1:]


def test_never_one_that_is_on_its_way_out(lib):  # noqa: F811
    ids = _live_ids(lib)
    assert {lucky.pick(lib, {"leaving": set(ids[1:])})["photo"]["id"] for _ in range(10)} == {ids[0]}
    assert lucky.pick(lib, {"leaving": set(ids)}) == {"photo": None}
    day = lib.conn().execute("SELECT substr(taken_at, 1, 10) FROM photos WHERE id=?", (ids[0],)).fetchone()[0]
    assert ids[0] not in [x["id"] for x in lucky.day(lib, {"date": day, "leaving": {ids[0]}})["items"]]
    assert lucky.day(lib, {"leaving": set(ids)}) == {"date": None, "items": []}


def test_some_are_different_good_photos_and_new_ones_first(lib):  # noqa: F811
    ids = _live_ids(lib)
    got = lambda **p: [x["photo"]["id"] for x in lucky.some(lib, p)["items"]]  # noqa: E731
    assert sorted(got()) == ids  # each one once
    assert len(set(got(n="3"))) == 3 and got(n="1", skip=",".join(map(str, ids[1:]))) == ids[:1]
    c = lib.conn()
    c.execute("UPDATE photos SET shot=2 WHERE id=?", (ids[0],))
    c.execute("UPDATE photos SET sharpness=1 WHERE id=?", (ids[1],))
    c.execute("UPDATE photos SET priority=-1 WHERE id=?", (ids[2],))
    c.commit()
    assert sorted(got(skip=str(ids[3]))) == ids[3:]  # shown before, but there is nothing else
    c.execute("UPDATE photos SET priority=-1")
    c.commit()
    assert sorted(got()) == ids  # better than an empty page
    c.execute("UPDATE photos SET status='archived'")
    c.commit()
    assert got() == []


def test_low_priority_only_when_nothing_else(lib):  # noqa: F811
    ids = _live_ids(lib)
    c = lib.conn()
    c.execute("UPDATE photos SET priority=-1")
    c.execute("UPDATE photos SET priority=0 WHERE id=?", (ids[1],))
    c.commit()
    assert {lucky.pick(lib, {})["photo"]["id"] for _ in range(20)} == {ids[1]}
    c.execute("UPDATE photos SET priority=-1")
    c.commit()
    assert lucky.pick(lib, {})["photo"]["id"] in ids


def test_filters_who_decade_favorites(lib):  # noqa: F811
    ids = _live_ids(lib)
    c = lib.conn()
    c.execute("UPDATE photos SET taken_at='2012-05-01T10:00:00', date_source='exif'")
    c.execute("UPDATE photos SET taken_at='1994-08-20T09:00:00', date_source='exif' WHERE id=?", (ids[2],))
    c.execute("UPDATE photos SET taken_at='1995-08-20T09:00:00', date_source='folder' WHERE id=?", (ids[3],))  # a guess
    c.execute("UPDATE photos SET priority=1 WHERE id=?", (ids[1],))
    c.execute("INSERT OR IGNORE INTO tags (grp, name) VALUES ('People', 'Robin Test')")
    tid = c.execute("SELECT id FROM tags WHERE grp='People' AND name='Robin Test'").fetchone()[0]
    for pid in ids[:2]:
        c.execute("INSERT OR REPLACE INTO photo_tags (photo_id, tag_id, source) VALUES (?, ?, 'user')", (pid, tid))
    c.execute("INSERT OR REPLACE INTO people (name, birth_date) VALUES ('Robin Test', '2005-06-01')")
    c.commit()
    for _ in range(15):
        assert lucky.pick(lib, {"who": "robin test"})["photo"]["id"] in ids[:2]
        assert lucky.pick(lib, {"decade": "1990"})["photo"]["id"] == ids[2]
        assert lucky.pick(lib, {"theme": "fav"})["photo"]["id"] == ids[1]
    assert lucky.pick(lib, {"decade": "1960"})["photo"] is None
    r = lucky.about(lib, c.execute(f"SELECT {lucky.FIELDS} FROM photos p WHERE id=?", (ids[0],)).fetchone(), TODAY)
    assert r["people"] == [{"name": "Robin Test", "age": 6}]
    assert r["ago"] == 14 and r["sure"] and r["year"] == 2012
    assert r["same_day"] == len(ids) - 2
    guess = lucky.about(lib, c.execute(f"SELECT {lucky.FIELDS} FROM photos p WHERE id=?", (ids[3],)).fetchone(), TODAY)
    assert guess["ago"] is None and not guess["sure"] and guess["year"] == 1995 and guess["same_day"] == 0
    o = lucky.options(lib)
    assert o["people"] == [{"name": "Robin Test", "n": 2}]
    assert o["decades"] == ["1990", "2010"] and o["favorites"] == 1


def test_on_this_day_and_one_event_at_a_time(lib):  # noqa: F811
    ids = _live_ids(lib)
    c = lib.conn()
    c.execute("UPDATE photos SET taken_at='2012-05-01T10:00:00', date_source='exif', event_id=NULL")
    c.execute("UPDATE photos SET taken_at='2003-12-23T09:00:00' WHERE id=?", (ids[0],))
    c.execute("UPDATE photos SET taken_at='2005-12-21T09:00:00', date_source='folder' WHERE id=?", (ids[1],))  # a guess
    c.execute("UPDATE photos SET taken_at='2026-12-21T09:00:00' WHERE id=?", (ids[2],))  # this year isn't the past
    c.commit()
    o = lucky.options(lib, TODAY)  # nothing on December 21 itself: a few days around it, like the home page
    assert (o["this_day"], o["window"]) == (1, 3)
    assert {lucky.pick(lib, {"theme": "day"}, TODAY)["photo"]["id"] for _ in range(10)} == {ids[0]}
    c.execute("UPDATE photos SET date_source='exif' WHERE id=?", (ids[1],))
    c.commit()
    assert (lambda x: (x["this_day"], x["window"]))(lucky.options(lib, TODAY)) == (1, 0)
    assert {lucky.pick(lib, {"theme": "day"}, TODAY)["photo"]["id"] for _ in range(10)} == {ids[1]}
    assert lucky.pick(lib, {"theme": "day"}, datetime.date(2028, 2, 29))["photo"] is None

    a, b, nameless = (c.execute("INSERT INTO events (folder, name) VALUES ('x', ?)", (n,)).lastrowid for n in ("Lake week", "Fair", None))
    for pid, ev in zip(ids, (a, a, b, nameless)):
        c.execute("UPDATE photos SET event_id=? WHERE id=?", (ev, pid))
    c.commit()
    assert lucky.options(lib, TODAY)["events"] == 2
    assert {lucky.pick(lib, {"theme": "event"})["photo"]["id"] for _ in range(60)} == set(ids[:3])
    # another one of the event on screen, and the next event once every photo of it was shown
    for _ in range(5):
        assert lucky.pick(lib, {"theme": "event", "stay": str(a), "skip": str(ids[0])})["photo"]["id"] == ids[1]
        assert lucky.pick(lib, {"theme": "event", "stay": str(a), "skip": f"{ids[0]},{ids[1]}"})["photo"]["id"] == ids[2]
        assert lucky.pick(lib, {"theme": "event", "event": str(b), "skip": str(ids[2])})["photo"]["id"] == ids[2]


def test_day_from_the_past(lib):  # noqa: F811
    ids = _live_ids(lib)
    c = lib.conn()
    c.execute("UPDATE photos SET taken_at='2001-01-01T10:00:00', date_source='folder'")  # guesses never make a day
    for k, pid in enumerate(ids[:4]):
        c.execute("UPDATE photos SET taken_at=?, date_source='exif' WHERE id=?", (f"2009-06-13T1{k}:00:00", pid))
    c.commit()
    d = lucky.day(lib, {}, TODAY)
    assert d["date"] == "2009-06-13" and d["count"] == 4 and d["ago"] == 17
    assert [i["id"] for i in d["items"]] == ids[:4]
    assert lucky.day(lib, {"skip": "2009-06-13"}, TODAY)["date"] is None
    whole = lucky.day(lib, {"date": "2009-06-13"}, TODAY)
    assert [i["id"] for i in whole["items"]] == ids[:4]
    with pytest.raises(ValueError):
        lucky.day(lib, {"date": "june"})


def test_lucky_over_http(app_url):  # noqa: F811
    from .test_app import call

    base = app_url.rstrip("/")
    st, body, _ = call(base, "/api/lucky")
    assert st == 200 and json.loads(body)["photo"]["id"]
    st, body, _ = call(base, "/api/lucky/options")
    assert st == 200 and "decades" in json.loads(body)
    st, body, _ = call(base, "/api/lucky/some?n=2")
    assert st == 200 and len(json.loads(body)["items"]) == 2
    assert call(base, "/api/lucky/day")[0] == 200
    assert call(base, "/api/lucky/day?date=xx")[0] == 400
    assert srv_mod.STATE.lib is not None


# ---------------------------------------------------------------- in the browser
if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
    import playwright.sync_api  # noqa: F401
else:
    pytest.importorskip("playwright.sync_api")


def home(page):  # noqa: F811
    page.click("header.top .logo-btn")
    page.wait_for_selector(".car:not(.empty) .car-tile.mid")


MID = "document.querySelector('.car-tile.mid')._r.photo.id"


def test_the_slideshow(page):  # noqa: F811
    home(page)
    mid = page.evaluate(MID)
    page.click(".car-play")  # it begins with the photo in the middle, and plays
    page.wait_for_selector(".lucky.playing .lk-img.on")
    assert f"/{mid}?" in page.get_attribute(".lucky .lk-img.on", "src")
    page.keyboard.press("p")
    page.wait_for_selector(".lucky:not(.playing)")
    page.wait_for_selector(".lucky .lk-date")
    first = page.get_attribute(".lucky .lk-img.on", "src")
    page.keyboard.press(" ")
    page.wait_for_function("document.querySelectorAll('.lucky .lk-img.on').length >= 1 && !document.querySelector('.lk-back').disabled")
    page.keyboard.press("ArrowLeft")
    page.wait_for_timeout(100)
    # the same photo: its preview, or the sharp one (whose address is written out in full once it has loaded)
    assert page.get_attribute(".lucky .lk-img.on:last-of-type", "src").split("?")[0].split("/")[-1] \
        == first.split("?")[0].split("/")[-1]
    # f makes it a favorite (not the filter sidebar underneath)
    page.keyboard.press("f")
    page.wait_for_selector(".lucky .lk-fav.on")
    # playing on and off
    page.keyboard.press("p")
    page.wait_for_selector(".lucky.playing")
    page.keyboard.press("p")
    page.wait_for_selector(".lucky:not(.playing)")
    # details open the viewer on top; Escape there goes back to the Slideshow
    page.keyboard.press("i")
    page.wait_for_selector(".viewer")
    page.keyboard.press("Escape")
    page.wait_for_selector(".viewer", state="detached")
    assert page.query_selector(".lucky")
    page.keyboard.press("Escape")
    page.wait_for_selector(".lucky", state="detached")
    assert not page.errors


def test_archive_and_delete_from_the_slideshow(page):  # noqa: F811
    home(page)
    now = "document.querySelector('.lk-img.on:last-of-type')?.src.split('?')[0].split('/').pop()"
    lib = srv_mod.STATE.lib  # noqa: F811
    status = lambda i: (lib.conn().execute("SELECT status FROM photos WHERE id=?", (i,)).fetchone() or ["gone"])[0]  # noqa: E731
    page.evaluate("window.asked = 0; const f = window.fetch; window.fetch = (u, o) => { if (/api.lucky\\?/.test(u)) window.asked++; return f(u, o); }")
    first = page.evaluate(MID)
    page.click(".car-play")
    page.wait_for_selector(".lucky.playing .lk-img.on")
    page.wait_for_function("asked === 1")
    # it waits while the question is open, and Cancel changes nothing
    page.click(".lk-del")
    page.wait_for_selector(".modal .archive-choice")
    page.wait_for_timeout(7500)
    assert page.evaluate(now) == str(first)
    page.click(".modal button:text-is('Cancel')")
    assert page.query_selector(".lucky.playing") and status(first) == "ok"
    page.mouse.move(200, 200)
    page.mouse.move(260, 240)  # the buttons had gone, like for anybody who doesn't move the mouse
    page.wait_for_selector(".lucky:not(.idle)")
    # archived with the button: the next photo comes, it goes on playing, and the first is gone from Back and from the page behind
    page.click(".lk-del")
    page.click(".modal button.primary:text-is('Archive it')")
    page.wait_for_function(f"{now} && {now} !== '{first}'")
    page.wait_for_selector("#toast:has-text('Archived 1 file')")
    assert status(first) == "archived" and page.query_selector(".lucky.playing") and page.is_disabled(".lk-back")
    assert first not in page.evaluate("[...document.querySelectorAll('.car-tile')].map((t) => t._r.photo.id)")
    # deleted for good with the key, on a photo gone back to: the one after it comes, not the one before
    page.keyboard.press("p")
    seen = [page.evaluate(now)]
    for _ in range(2):
        page.keyboard.press(" ")
        page.wait_for_function(f"{now} !== '{seen[-1]}' && !document.querySelector('.lk-back').disabled")
        page.wait_for_timeout(100)
        seen.append(page.evaluate(now))
    assert len(set(seen)) == 3
    page.keyboard.press("ArrowLeft")
    page.wait_for_function(f"{now} === '{seen[1]}'")
    page.keyboard.press("Delete")
    page.click(".modal button.danger:enabled:text-is('Delete for good')")
    page.wait_for_function(f"{now} === '{seen[2]}'")
    page.wait_for_selector("#toast:has-text('Deleted 1 file')")
    assert status(int(seen[1])) in ("gone", "missing") and page.query_selector(".lucky:not(.playing)")
    page.keyboard.press("ArrowLeft")
    page.wait_for_function(f"{now} === '{seen[0]}'")
    # archived on the photo's own page, opened from here: gone from the Slideshow too
    page.keyboard.press("i")
    page.click(".viewer button:has-text('Archive or delete')")
    page.click(".modal button.primary:text-is('Archive it')")
    page.wait_for_selector(".viewer", state="detached")
    page.wait_for_function(f"{now} === '{seen[2]}'")
    assert page.is_disabled(".lk-back")
    page.keyboard.press("Escape")
    page.wait_for_selector(".lucky", state="detached")
    assert not page.errors


def test_the_last_photo_goes_from_the_slideshow(page):  # noqa: F811
    c = srv_mod.STATE.lib.conn()
    c.execute("UPDATE photos SET status='archived' WHERE id != ?", (_live_ids(srv_mod.STATE.lib)[0],))
    c.commit()
    page.evaluate("openLucky()")
    page.wait_for_selector(".lk-img.on")
    page.keyboard.press("Delete")
    page.click(".modal button.primary:text-is('Archive it')")
    page.wait_for_selector(".lk-empty:has-text('No photos fit')")
    assert page.is_hidden(".lk-del")
    page.keyboard.press("Delete")
    assert not page.query_selector(".modal")
    assert not page.errors


def test_themes_names_and_a_quiet_slideshow(page):  # noqa: F811
    c = srv_mod.STATE.lib.conn()
    ids = _live_ids(srv_mod.STATE.lib)
    ev = c.execute("INSERT INTO events (folder, name) VALUES ('x', 'Lake week')").lastrowid
    c.execute("UPDATE photos SET event_id=NULL")
    c.execute("UPDATE photos SET event_id=? WHERE id IN (?,?)", (ev, *ids[:2]))
    c.execute("INSERT OR IGNORE INTO tags (grp, name) VALUES ('People', 'Robin Test')")
    tid = c.execute("SELECT id FROM tags WHERE grp='People' AND name='Robin Test'").fetchone()[0]
    c.executemany("INSERT OR REPLACE INTO photo_tags (photo_id, tag_id, source) VALUES (?, ?, 'user')", [(i, tid) for i in ids[:2]])
    c.commit()
    page.evaluate("openLucky()")
    page.wait_for_selector(".lk-theme")
    page.select_option(".lk-theme", "event")
    page.wait_for_selector(".lk-bits:has-text('Lake week')")
    page.wait_for_selector(".lk-glow.on")  # it comes on a frame after the words
    # a click on a name and on the event keeps to them
    page.click(".lk-who .lk-link:has-text('Robin Test')")
    page.wait_for_function("document.querySelector('[aria-label=\"Who should be in it\"]').value === 'Robin Test'")
    page.click(".lk-bits .lk-link:has-text('Lake week')")
    page.wait_for_function("document.querySelector('.lk-theme').selectedOptions[0].textContent === 'Lake week'")
    page.keyboard.press("p")
    page.wait_for_selector(".lucky.idle", timeout=6000)  # only the photo and its words are left
    page.mouse.move(200, 200)
    page.mouse.move(260, 240)
    page.wait_for_selector(".lucky.playing:not(.idle)")
    page.keyboard.press("Escape")
    # one event is for now: next time it's anything again, still with that person
    assert page.evaluate("JSON.parse(localStorage.getItem('fp.lucky'))") == {"who": "Robin Test", "theme": ""}
    assert not page.errors


def test_random_photos_on_the_search_page(page):  # noqa: F811
    page.keyboard.press("l")  # from any page, to the random photos
    page.wait_for_selector(".car:not(.empty) .car-tile.mid")
    page.wait_for_selector(".lk-dayhome .home-tile")
    text = page.inner_text("body")
    assert "Surprise me" not in text and "Latest photos" not in text and "Recent" not in text
    assert page.locator(".lucky-btn, .hero-lucky").count() == 0
    # the name is in the middle, over the bottom of the photo
    page.wait_for_timeout(1000)
    r = page.evaluate("""() => { const b = (s) => document.querySelector(s).getBoundingClientRect(), t = b('.hero-title'), m = b('.car-tile.mid'), mid = (x) => (x.left + x.right) / 2;
      return [mid(t) - mid(m), mid(t) - document.documentElement.clientWidth / 2, t.top < m.bottom && t.bottom > m.bottom, m.bottom - t.top < m.height / 4]; }""")
    assert abs(r[0]) < 3 and abs(r[1]) < 3 and r[2] and r[3]
    # the arrows, also from the empty search box
    page.click(".car-next") if page.locator(".car-next").is_enabled() else page.click(".car-prev")
    first = page.evaluate(MID)
    page.focus(".hero-input")
    page.keyboard.press("ArrowLeft")
    assert page.evaluate(MID) != first
    page.fill(".hero-input", "a")
    now = page.evaluate(MID)
    page.keyboard.press("ArrowLeft")
    assert page.evaluate(MID) == now  # it moves in the word
    assert not page.errors


def test_shuffle_and_a_photo_that_goes(page):  # noqa: F811
    home(page)
    shown = "[...document.querySelectorAll('.car-tile')].map((t) => t._r.photo.id)"
    before = page.evaluate(shown)
    page.evaluate("document.activeElement.blur()")
    page.evaluate("window.oldTile = document.querySelector('.car-tile')")
    page.keyboard.press("l")
    page.wait_for_function("!window.oldTile.isConnected && !document.querySelector('.car-track.away')")
    assert page.locator(".car").count() == 1 and set(page.evaluate(shown)) <= set(_live_ids(srv_mod.STATE.lib))
    page.evaluate("renderView()")  # drawn again: the same photos stay
    after = page.evaluate(shown)
    assert after and len(set(before)) == len(before)
    mid = page.evaluate(MID)
    page.wait_for_timeout(1000)
    page.locator(".car-tile.mid img").click(position={"x": 20, "y": 20})
    page.wait_for_selector(".viewer")
    page.evaluate("(id) => viewerGone({ id })", mid)  # archived, deleted or hidden
    assert mid not in page.evaluate(shown) and len(page.evaluate(shown)) >= len(after) - 1
    page.keyboard.press("Escape")
    assert mid not in page.evaluate(shown)
    assert not page.errors


def test_the_photos_move_by_themselves_until_somebody_looks(page):  # noqa: F811
    page.clock.install()
    page.evaluate("S.mode = 'search'; renderView()")
    page.wait_for_function("!!document.querySelector('.car-tile')")
    page.clock.run_for(1500)
    page.wait_for_selector(".car:not(.empty) .car-tile.mid")
    page.evaluate("document.activeElement.blur()")
    page.mouse.move(5, 600)
    was = page.evaluate(MID)
    page.clock.run_for(6500)
    settle(page)
    now = page.evaluate(MID)
    assert now != was
    page.hover(".car-tile.mid", position={"x": 20, "y": 20}, force=True)
    page.clock.run_for(13000)
    assert page.evaluate(MID) == now
    page.mouse.move(5, 600)
    page.clock.run_for(260000)  # nobody there any more: it has stopped
    settle(page)
    now = page.evaluate(MID)
    page.clock.run_for(30000)
    assert page.evaluate(MID) == now
    assert not page.errors
