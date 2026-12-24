"""Photos while the scan works, what comes after the last AI suggestion, and the ⓘ notes on the Surprise me page."""
import json
import os

from familyphotos import drives, server as srv_mod
from familyphotos.catalog import Library

from .test_app import env, scan  # noqa: F401  (fixture and helper)
from .test_ui import app_url, page, settle  # noqa: F401  (fixtures)


def suggest(*tags):
    """Two photos waiting with each (kind, name)."""
    lib = srv_mod.STATE.lib
    c = lib.conn()
    ids = [r[0] for r in c.execute("SELECT id FROM photos WHERE status='ok' AND thumb IS NOT NULL ORDER BY id LIMIT 2")]
    for grp, name in tags:
        for pid in ids:
            lib.set_tag(pid, grp, name, "claude", 0.6, "review")
    c.commit()


def open_review(pg, query=""):
    pg.goto(pg.url.split("#")[0] + "#/review" + query)
    pg.wait_for_selector(".rv-group")
    settle(pg)


def test_scan_reports_the_photos_it_read(env):  # noqa: F811
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    job = scan(lib)
    recent = job.status()["recent"]
    assert 0 < len(recent) <= 8
    json.dumps(recent)
    for p in recent:
        r = lib.conn().execute("SELECT kind, thumb, taken_at FROM photos WHERE id=?", (p["id"],)).fetchone()
        assert (r["kind"], r["thumb"]) == ("photo", p["thumb"])
        assert p["year"] is None or r["taken_at"].startswith(str(p["year"]))


def test_scan_page_lays_out_photos(page):  # noqa: F811
    lib = srv_mod.STATE.lib
    recent = [{"id": r["id"], "thumb": r["thumb"], "year": 2005} for r in lib.conn().execute(
        "SELECT id, thumb FROM photos WHERE status='ok' AND kind='photo' AND thumb IS NOT NULL LIMIT 4")]
    status = {"state": "reading", "found": 40, "done": 10, "new": 10, "paused": False, "eta_seconds": None,
              "current": "Pictures/secret folder/DSC0001.jpg", "recent": recent}
    page.route("**/api/scan", lambda r: r.fulfill(json=status))
    page.evaluate("showScan(null, 'Test')")
    page.wait_for_function("document.querySelectorAll('.scan-print img').length === 4")  # two at a time
    assert "2005" in page.inner_text(".scan-prints")
    assert "DSC0001" not in page.inner_text("#app")  # no file names or folders
    page.wait_for_timeout(1200)
    assert page.locator(".scan-print").count() == 4  # the same photo isn't laid twice
    assert not page.errors


def test_last_suggestion_leads_to_the_next_step(page):  # noqa: F811
    suggest(("Things", "beach"), ("Things", "picnic"))
    open_review(page)
    assert "4 tags" in page.inner_text(".guide-left")
    page.locator(".rv-group .rv-head .rv-yes").first.click()
    page.wait_for_selector(".guide-left:has-text('2 tags')", timeout=3000)  # right away, not after 15 seconds
    page.wait_for_function("document.querySelectorAll('.rv-group').length === 1")
    page.locator(".rv-group .rv-head .rv-yes").first.click()
    page.wait_for_selector(".rv-done:has-text('All caught up')")
    assert "0 tags" not in page.inner_text("#view")
    assert "All done here" in page.inner_text(".guide-left")
    go = page.locator(".rv-done button.primary")
    go.wait_for()
    assert go.inner_text() == page.inner_text(".guide-go")  # the bar above and the page say the same thing
    go.click()
    page.wait_for_function("!document.querySelector('.rv-done')")
    assert not page.errors


def test_one_kind_done_offers_the_others(page):  # noqa: F811
    suggest(("Things", "beach"), ("Occasions", "Birthday"))
    open_review(page, "?grp=Things")
    assert page.locator(".rv-group").count() == 1
    page.locator(".rv-group .rv-head .rv-no").first.click()
    page.locator(".rv-done button:has-text('Check the other 2 tags')").click()
    page.wait_for_selector(".rv-group:has-text('Birthday')")
    assert not page.errors


def test_lucky_notes_open_on_hover(page):  # noqa: F811
    page.evaluate("openLucky()")
    page.wait_for_selector(".lucky .lk-img.on")
    page.hover(".lucky .info-tip")
    assert page.evaluate("getComputedStyle(document.querySelector('.lucky .info-tip'), '::after').display") == "block"
    assert "random photo" in page.get_attribute(".lucky .info-tip", "data-tip")
    assert not page.errors
