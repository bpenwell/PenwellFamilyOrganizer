"""2.3: typed dates, undoing fixed dates, photos turned for viewing, the review page's put back and
archived photos, and previews of the old Deleted folder."""
import io
import json
import os
import threading

import pytest
from PIL import Image

from familyphotos import claude_tags, crop, datefix, drives, dupes
from familyphotos.catalog import Library

from .manage_boxes import open_tool
from .test_app import env, scan  # noqa: F401  (fixture and helper)


@pytest.fixture()
def lib(env):  # noqa: F811
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    scan(lib)
    return lib


def pid_of(lib, rel):
    return lib.conn().execute("SELECT id FROM photos WHERE path=?", (rel,)).fetchone()[0]


def test_dates_typed_the_way_people_say_them():
    p = datefix.parse_typed_date
    assert p("January 1998") == "1998-01"
    assert p("jan 4 1998") == p("January 4th, 1998") == p("4 January 1998") == "1998-01-04"
    assert p("7/4/1998") == p("7/4/98") == p("1998-7-4") == p("4th of July 1998") == "1998-07-04"
    assert p("25/12/1987") == p("Christmas 1987") == "1987-12-25"
    assert p("7/1998") == p("Summer 1998") == "1998-07"
    assert p("1998") == "1998"
    for bad in ("hello", "2/30/1998", "March", "1700"):
        with pytest.raises(ValueError):
            p(bad)
    assert datefix.describe_typed("1998-01") == "January 1998"
    assert datefix.describe_typed("1998-07-04") == "July 4, 1998"


def test_fixed_date_can_be_undone_before_it_is_written(lib):
    rel = "Pictures/Maine/IMG_1001.jpg"
    pid = pid_of(lib, rel)
    c = lib.conn()
    was = tuple(c.execute("SELECT taken_at, date_source FROM photos WHERE id=?", (pid,)).fetchone())
    for when in ("1990-01-01T12:00:00", "1991-02-02T12:00:00"):  # fixed twice: Undo still goes back to the start
        prev = datefix.before(lib, [pid])
        c.execute("UPDATE photos SET taken_at=?, date_source='user' WHERE id=?", (when, pid))
        datefix.remember(lib, [pid], prev)
        c.commit()
    item = datefix.plan(lib)["items"][0]
    assert item["taken_at"].startswith("1991") and item["prev_taken_at"] == was[0] and item["thumb"]
    assert datefix.forget(lib, [pid])["undone"] == 1
    assert tuple(c.execute("SELECT taken_at, date_source FROM photos WHERE id=?", (pid,)).fetchone()) == was
    assert datefix.plan(lib)["count"] == 0


def test_old_fix_without_a_saved_date_goes_back_to_the_files_date(lib):
    rel = "Pictures/Maine/IMG_1001.jpg"
    pid = pid_of(lib, rel)
    c = lib.conn()
    was = tuple(c.execute("SELECT taken_at, date_source FROM photos WHERE id=?", (pid,)).fetchone())
    c.execute("UPDATE photos SET taken_at='1990-01-01T12:00:00', date_source='user' WHERE id=?", (pid,))
    datefix.remember(lib, [pid])  # like a fix made before 2.3
    c.commit()
    datefix.forget(lib, [pid])
    assert tuple(c.execute("SELECT taken_at, date_source FROM photos WHERE id=?", (pid,)).fetchone()) == was


def test_turn_for_viewing_keeps_the_file_and_turns_the_preview(lib):
    rel = "Pictures/Maine/IMG_1001.jpg"
    pid = pid_of(lib, rel)
    path = lib.abs_path(rel)
    original = open(path, "rb").read()
    before = lib.conn().execute("SELECT * FROM photos WHERE id=?", (pid,)).fetchone()
    r = crop.set_view_turns(lib, pid, 1)
    after = lib.conn().execute("SELECT * FROM photos WHERE id=?", (pid,)).fetchone()
    assert r["view_turns"] == after["view_turns"] == 1 and after["thumb"] != before["thumb"]
    assert open(path, "rb").read() == original  # the photo file is never touched
    assert after["dhash"] == before["dhash"] and after["content_key"] == before["content_key"]
    with Image.open(os.path.join(lib.lib_dir, *after["thumb"].split("/"))) as im:
        assert im.width < im.height  # the landscape sample is now upright-portrait
    big = Image.open(io.BytesIO(crop.render_turned(path, 1)))
    assert big.width < big.height
    assert not os.path.exists(os.path.join(lib.lib_dir, *before["thumb"].split("/")))
    # another program touches the file (same picture): a rescan keeps the turn and turns the fresh preview
    st = os.stat(path)
    os.utime(path, (st.st_atime, st.st_mtime + 60))
    scan(lib)
    again = lib.conn().execute("SELECT * FROM photos WHERE id=?", (pid,)).fetchone()
    assert again["view_turns"] == 1 and again["mtime"] != after["mtime"]
    with Image.open(os.path.join(lib.lib_dir, *again["thumb"].split("/"))) as im:
        assert im.width < im.height
    # saving the rotation to the file makes the file the truth again
    crop.rotate(lib, pid, 1)
    assert lib.conn().execute("SELECT view_turns FROM photos WHERE id=?", (pid,)).fetchone()[0] == 0
    crop.undo(lib, pid)
    assert open(path, "rb").read() == original


def test_review_leaves_out_archived_photos_and_puts_removed_tags_back(lib):
    c = lib.conn()
    a = pid_of(lib, "Pictures/Maine/IMG_1001.jpg")
    b = pid_of(lib, "Pictures/2005 Lake Trip/DSC0001.jpg")
    for pid in (a, b):
        lib.set_tag(pid, "Setting", "home", "claude", 0.7, "review")
        lib.set_tag(pid, "Things", "park", "claude", 0.5, "review")
    c.commit()
    base = claude_tags.review_count(c)
    c.execute("UPDATE photos SET status='archived' WHERE id=?", (b,))
    c.commit()
    assert claude_tags.review_count(c) == base - 2
    groups = claude_tags.review_groups(lib)["groups"]
    home = next(g for g in groups if g["name"] == "home")
    assert [i["photo_id"] for i in home["items"]] == [a] and home["count"] == 1
    assert lib.stats()["review"] == base - 2
    park = next(t for t in home["items"][0]["other_tags"] if t["name"] == "park")
    # removing "park" from the review page keeps it listed as removed, even after reloading the page
    claude_tags.remove_tag(lib, a, park["id"])
    home = next(g for g in claude_tags.review_groups(lib, "Setting")["groups"] if g["name"] == "home")
    assert next(t for t in home["items"][0]["other_tags"] if t["name"] == "park")["status"] == "removed"
    # and putting it back makes it a suggestion to check again, as it was
    assert claude_tags.put_back(lib, a, park["id"])["status"] == "review"
    row = c.execute("SELECT source, status, confidence FROM photo_tags WHERE photo_id=? AND tag_id=?", (a, park["id"])).fetchone()
    assert tuple(row) == ("claude", "review", 0.5)
    # Remove on the card itself can be undone the same way
    claude_tags.review_decide(lib, [{"photo_id": a, "tag_id": home["tag_id"], "accept": False}])
    assert claude_tags.put_back(lib, a, home["tag_id"])["status"] == "review"


def test_old_deleted_folder_has_previews(lib):
    c = lib.conn()
    dupes.ensure_schema(c)
    rel = "Pictures/Maine/IMG_1001.jpg"
    row = dict(c.execute("SELECT * FROM photos WHERE path=?", (rel,)).fetchone())
    trash = os.path.join(lib.lib_dir, "Deleted", "Pictures", "Maine", "IMG_1001.jpg")
    os.makedirs(os.path.dirname(trash))
    os.replace(lib.abs_path(rel), trash)
    c.execute("DELETE FROM photos WHERE id=?", (row["id"],))
    row["thumb"] = None
    row.pop("look", None)
    did = c.execute("INSERT INTO deleted_files (photo_id, orig_path, trash_path, deleted_at, row_json, tags_json)"
                    " VALUES (?,?,?,?,?,?)", (row["id"], rel, "Deleted/Pictures/Maine/IMG_1001.jpg", "2026-01-01T00:00:00",
                                              json.dumps(row), "[]")).lastrowid
    c.commit()
    for large in (False, True):
        data = dupes.deleted_preview(lib, did, large)
        assert data and Image.open(io.BytesIO(data)).format == "JPEG"
    assert dupes.deleted_preview(lib, did + 99) is None


# ---------------------------------------------------------------- in the browser
if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
    import playwright.sync_api as playwright
else:
    playwright = pytest.importorskip("playwright.sync_api")


@pytest.fixture()
def page(lib, monkeypatch):
    from familyphotos import server as srv_mod

    monkeypatch.setenv("FAMILYPHOTOS_NO_UPDATE_CHECK", "1")
    a = pid_of(lib, "Pictures/Maine/IMG_1001.jpg")
    b = pid_of(lib, "Pictures/2005 Lake Trip/DSC0001.jpg")
    for pid in (a, b):
        lib.set_tag(pid, "Setting", "home", "claude", 0.7, "review")
        lib.set_tag(pid, "Things", "park", "claude", 0.5, "review")
    lib.conn().commit()
    srv_mod.STATE.__init__()
    srv_mod.open_library(drives.list_drives()[0]["volume_id"])
    srv = srv_mod.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    with playwright.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:
            if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
                raise
            pytest.skip(f"no browser: {e}")
        pg = browser.new_page(viewport={"width": 1280, "height": 800})
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.url0 = url
        pg.errors = errors
        yield pg
        browser.close()
    srv.shutdown()
    srv.server_close()
    for job in (srv_mod.STATE.warmer, srv_mod.STATE.posters, srv_mod.STATE.looks):
        if job:
            job.stop.set()


def test_review_card_asks_one_big_question_without_other_tags(page):
    page.goto(page.url0 + "#/review")
    page.wait_for_selector(".rv-tile")
    card = page.locator(".rv-group", has_text="home").first
    card.locator(".rv-ask").first.wait_for()
    assert "Is it home?" in card.locator(".rv-ask").first.inner_text()
    size = float(card.locator(".rv-ask").first.evaluate("e => parseFloat(getComputedStyle(e).fontSize)"))
    assert size >= 18
    # the photo's other tags ("Also tagged") are gone: they confused people about what Keep and Remove do
    assert card.locator(".rv-chip").count() == 0
    assert "Also tagged" not in card.inner_text()
    # a click shows the photo big; K keeps the card's tag and moves on
    card = page.locator(".rv-group", has_text="home").first
    card.locator(".rv-img").first.click()
    page.wait_for_selector(".ql-bg img")
    assert "home" in page.locator(".ql-bar").inner_text()
    page.keyboard.press("k")
    page.wait_for_selector("#toast:has-text('Kept')")
    assert page.locator(".ql-bg .rv-chip").count() == 0
    page.keyboard.press("Escape")
    page.wait_for_function("!document.querySelector('.ql-bg')")
    assert not page.errors


def test_fix_date_shows_an_unreadable_date_right_at_the_box(page):
    page.goto(page.url0 + "#/photos?mode=gallery")
    page.wait_for_selector(".cell")
    page.locator('.cell img[alt="IMG_1001.jpg"]').click()
    page.click(".viewer button:has-text('Wrong date?')")
    page.fill(".modal input[aria-label='Date']", "sometime long ago")
    page.click(".modal button:has-text('Save typed date')")
    page.wait_for_selector(".fd-says.fd-bad")
    assert page.locator(".modal input[aria-label='Date']").get_attribute("aria-invalid") == "true"
    assert page.locator(".modal").count() == 1  # still open, nothing saved
    page.fill(".modal input[aria-label='Date']", "July 1987")
    page.wait_for_selector(".fd-says.ok")
    assert page.locator(".modal input[aria-label='Date']").get_attribute("aria-invalid") is None
    assert not page.errors


def test_turned_photo_stays_turned_in_the_grid_and_after_reload(page):
    page.goto(page.url0 + "#/photos?mode=gallery")
    page.wait_for_selector(".cell")
    cell = '.cell img[alt="IMG_1001.jpg"]'
    size = lambda sel: page.evaluate(f"(() => {{ const i = document.querySelector({sel!r}); return [i.naturalWidth, i.naturalHeight]; }})()")
    # the tile's img is in the page before its picture has loaded (naturalWidth is 0 until then)
    page.wait_for_function(f"(() => {{ const i = document.querySelector({cell!r}); return i && i.complete && i.naturalWidth > 0; }})()")
    w, hgt = size(cell)
    assert w > hgt  # a landscape sample
    page.locator(cell).click()
    page.wait_for_selector(".rotate-tools")
    page.click(".rotate-tools button[aria-label='Turn right']")
    page.wait_for_selector(".rotate-note")
    page.keyboard.press("Escape")
    # the tile behind the viewer shows the turned preview at once, without a reload
    page.wait_for_function(f"(() => {{ const i = document.querySelector({cell!r}); return i.complete && i.naturalHeight > i.naturalWidth; }})()")
    page.reload()
    page.wait_for_selector(".cell")
    page.wait_for_function(f"(() => {{ const i = document.querySelector({cell!r}); return i && i.complete && i.naturalHeight > i.naturalWidth; }})()")
    page.locator(cell).click()
    page.wait_for_function("(() => { const i = document.querySelector('.viewer .stage img'); return i && i.src.includes('/media/') && i.naturalHeight > i.naturalWidth; })()")
    # the turn tools come with the photo's details, which can land after the picture has loaded
    page.wait_for_selector(".rotate-note")
    assert page.locator(".rotate-note").count() == 1
    assert not page.errors


def test_fix_date_accepts_month_and_year_then_undo_on_the_dates_page(page):
    page.goto(page.url0 + "#/photos?mode=gallery")
    page.wait_for_selector(".cell")
    page.locator('.cell img[alt="IMG_1001.jpg"]').click()
    page.wait_for_selector(".viewer button:has-text('Wrong date?')")
    page.click(".viewer button:has-text('Wrong date?')")
    page.fill(".modal input[aria-label='Date']", "January 1998")
    page.wait_for_selector(".fd-says:has-text('January 1998')")
    page.click(".modal button:has-text('Save typed date')")
    page.wait_for_selector("#toast:has-text('Date fixed')")
    page.wait_for_selector(".viewer h2:has-text('1998')")
    page.keyboard.press("Escape")
    page.goto(page.url0 + "#/manage")
    open_tool(page, "dates")
    page.wait_for_selector(".fd-plan")
    assert page.locator(".fd-plan .fd-pic img").count() == 1
    assert "1998" in page.locator(".fd-after").first.inner_text()
    page.click(".fd-plan button:has-text('Undo')")
    page.wait_for_selector("text=No dates waiting. When you fix")
    assert not page.errors


def test_photo_opened_from_ai_suggestions_can_be_zoomed(page):
    def zoom():
        return float(page.eval_on_selector(".ql-stage img", "i => i.style.scale || '1'"))

    page.goto(page.url0 + "#/review")
    page.locator(".rv-group", has_text="home").first.locator(".rv-img").first.click()
    page.wait_for_function("() => { const i = document.querySelector('.ql-stage img'); return i && i.src.includes('/media/') && i.naturalWidth; }")
    where = "i => { const r = i.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }"
    x, y = page.eval_on_selector(".ql-stage img", where)
    page.mouse.move(x, y)
    page.mouse.wheel(0, -100)
    page.wait_for_function("document.querySelector('.ql-stage.zoomed')")
    assert zoom() > 1.1
    # a double-click fits it again, another one zooms in, and a drag moves it around without closing it
    page.mouse.dblclick(x, y)
    assert zoom() == 1
    page.mouse.dblclick(x, y)
    assert zoom() == 2.5
    page.mouse.down()
    page.mouse.move(x - 90, y - 60, steps=4)
    page.mouse.up()
    assert page.eval_on_selector(".ql-stage img", "i => i.style.translate") not in ("", "0px 0px", "0px")
    assert page.locator(".ql-bg").count() == 1
    # the buttons under the photo stay in reach
    assert page.evaluate("""() => { const b = document.querySelector('.ql-acts .rv-yes'), r = b.getBoundingClientRect();
      return b.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2)); }""")
    page.keyboard.press("0")
    assert zoom() == 1
    page.keyboard.press("+")
    assert zoom() == 1.25
    page.keyboard.press("-")
    assert zoom() == 1
    # the next photo starts fitted
    page.keyboard.press("+")
    page.keyboard.press("k")
    page.wait_for_function("() => { const i = document.querySelector('.ql-stage img'); return !i || !i.style.scale; }")
    assert not page.errors
