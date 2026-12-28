"""Browser tests for gallery.js: picture size control, photo-shaped tiles, sticky month headings, the viewer's details toggle.

Skipped when Playwright or a Chromium build isn't installed. CI installs both.
"""
import os

import pytest

from .test_app import env  # noqa: F401  (fixture)
from .test_ui import app_url  # noqa: F401  (fixture)

if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
    import playwright.sync_api as playwright
else:
    playwright = pytest.importorskip("playwright.sync_api")


@pytest.fixture()
def page(app_url):  # noqa: F811
    with playwright.sync_playwright() as p:
        exe = next((x for x in ("/usr/bin/google-chrome", "/opt/pw-browsers/chromium") if os.path.exists(x)), None)
        try:
            browser = p.chromium.launch(executable_path=exe) if exe and exe.endswith("chrome") else p.chromium.launch()
        except Exception as e:
            if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
                raise
            pytest.skip(f"no browser: {e}")
        pg = browser.new_page(viewport={"width": 1200, "height": 800})
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.goto(app_url + "#/photos?mode=gallery")
        pg.wait_for_selector(".cell")
        pg.errors = errors
        yield pg
        browser.close()


def _tile_width(pg):
    return pg.eval_on_selector(".cell", "c => c.getBoundingClientRect().width")


def _set_size(pg, px):
    pg.eval_on_selector("#tile-size", "(r, v) => { r.value = v; r.dispatchEvent(new Event('input', {bubbles: true})); }", str(px))


def test_tile_size_changes_and_is_remembered(page):
    pg = page
    pg.wait_for_selector("#gtools #tile-size")
    _set_size(pg, 120)
    small = _tile_width(pg)
    _set_size(pg, 480)
    big = _tile_width(pg)
    assert big > small * 1.8, (small, big)
    assert pg.evaluate("localStorage.getItem('fp.tile')") == "480"

    pg.reload()
    pg.wait_for_selector("#gtools #tile-size")
    pg.wait_for_selector(".cell")
    assert pg.eval_on_selector("#tile-size", "r => r.value") == "480"
    assert abs(_tile_width(pg) - big) < 2
    # only one control, even after the view re-renders
    pg.goto(pg.url.split("#")[0] + "#/photos?mode=gallery&q=")
    pg.wait_for_selector(".cell")
    assert pg.locator("#gtools .tile-size").count() == 1
    assert pg.errors == []


def test_month_headings_stick_and_pictures_show(page):
    pg = page
    pos = pg.eval_on_selector("#grid .month", "m => getComputedStyle(m).position")
    assert pos == "sticky"
    # header height matches the sticky offset closely enough that headings don't hide under it
    hh = pg.eval_on_selector("header.top", "e => e.getBoundingClientRect().height")
    assert 40 <= hh <= 60
    pg.wait_for_function("[...document.querySelectorAll('#grid .cell img')].every(i => i.complete)")
    assert pg.locator("#grid .cell img.loading").count() == 0
    assert pg.errors == []


def test_tiles_keep_the_photo_shape_and_fill_the_width(page):
    pg = page
    pg.wait_for_function("[...document.querySelectorAll('#grid .cell img')].every(i => i.complete)")
    shapes = pg.evaluate("""[...document.querySelectorAll('#grid .cell')].map(c => {
        const r = c.getBoundingClientRect(); return [Number(c.style.getPropertyValue('--r')), r.width / r.height]; })""")
    # the sample drive has 800x600 photos: their tiles are wider than tall, not squares
    assert any(abs(r - 4 / 3) < 0.01 for r, _ in shapes), shapes
    for r, seen in shapes:
        assert abs(seen - r) < 0.08, (r, seen)
    # the toolbar is one row: the count and the sort order sit beside Filters
    row = pg.evaluate("""[...document.querySelectorAll('#filters-btn, #chips select')].map(e => Math.round(e.getBoundingClientRect().top))""")
    assert len(row) == 2 and abs(row[0] - row[1]) < 12, row
    assert pg.errors == []


def test_i_key_hides_the_details_until_the_photo_is_closed(page):
    pg = page
    pg.click("#grid .cell img")
    pg.wait_for_selector(".viewer .info h2")
    assert pg.locator(".viewer .vmain button", has_text="details").count() == 0
    pg.keyboard.press("i")
    assert not pg.is_visible(".viewer .info")
    stage = pg.eval_on_selector(".viewer .stage", "s => s.getBoundingClientRect().width")
    assert stage > 1150, stage
    was = pg.text_content(".viewer .vcount")
    pg.keyboard.press("ArrowRight")
    pg.wait_for_function("was => document.querySelector('.viewer .vcount').textContent !== was", arg=was)
    assert not pg.is_visible(".viewer .info")  # the next photo keeps the whole screen too
    pg.keyboard.press("Escape")
    pg.wait_for_selector(".viewer", state="detached")
    pg.evaluate("localStorage.setItem('fp.vinfo', 'false')")  # hidden with the button older versions had
    pg.click("#grid .cell img")
    pg.wait_for_selector(".viewer .info h2")
    assert pg.is_visible(".viewer .info")
    assert pg.errors == []


def test_sort_menu_shuffles_and_keeps_the_order_on_refresh(page):
    pg = page
    sel = "select[aria-label='Sort order']"
    pg.wait_for_selector(sel)
    labels = pg.eval_on_selector(sel, "s => [...s.options].map((o) => o.textContent)")
    assert labels[:3] == ["Newest first", "Oldest first", "Shuffle"] and "This time of year" in labels
    pg.select_option(sel, "shuffle")
    pg.wait_for_selector(".shuffle-again")
    pg.wait_for_function("() => document.querySelector('#grid .month')?.textContent.startsWith('Shuffled')")
    assert pg.locator("#grid .month").count() == 1  # one heading, not a month heading per photo
    pg.wait_for_function("() => location.hash.includes('order=shuffle') && location.hash.includes('seed=')")
    first = pg.eval_on_selector_all(".cell img", "imgs => imgs.map((i) => i.src).join()")
    pg.reload()
    pg.wait_for_selector(".shuffle-again")
    pg.wait_for_selector(".cell img")
    assert pg.eval_on_selector_all(".cell img", "imgs => imgs.map((i) => i.src).join()") == first
    pg.click(".shuffle-again")
    pg.wait_for_function("(a) => [...document.querySelectorAll('.cell img')].map((i) => i.src).join() !== a", arg=first)
    assert not pg.errors
