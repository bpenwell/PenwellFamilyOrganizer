"""Browser tests for the Manage tab's Duplicates and Blurry photos review pages."""
import os
import shutil
import threading

import pytest

from familyphotos import drives
from familyphotos.catalog import Library

from .test_app import _textured, env, scan  # noqa: F401  (fixture and helpers)

if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
    import playwright.sync_api as playwright
else:
    playwright = pytest.importorskip("playwright.sync_api")


@pytest.fixture()
def page(env, monkeypatch):  # noqa: F811
    from familyphotos import server as srv_mod

    monkeypatch.setenv("FAMILYPHOTOS_NO_UPDATE_CHECK", "1")
    os.makedirs(os.path.join(env, "Copies"), exist_ok=True)
    shutil.copy(os.path.join(env, "Pictures", "Maine", "IMG_1001.jpg"), os.path.join(env, "Copies", "IMG_1001 copy.jpg"))
    for i in range(40):  # enough blurry photos to scroll
        _textured(os.path.join(env, "Pictures", "Soft", f"soft{i:02d}.jpg"), blur_radius=6 + i % 5)
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    scan(lib)
    srv_mod.STATE.__init__()
    srv_mod.open_library(d["volume_id"])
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
        pg.goto(url + "#/manage")
        pg.wait_for_selector(".tool-card")
        pg.errors = errors
        yield pg
        browser.close()
    srv.shutdown()
    srv.server_close()
    for job in (srv_mod.STATE.warmer, srv_mod.STATE.posters, srv_mod.STATE.looks):
        if job:
            job.stop.set()


def test_blurry_pages_percent_and_scroll_kept(page):
    page.click(".tool-card[data-tool=blurry]")
    page.wait_for_selector(".blur-tile")
    assert page.locator(".blur-tile").count() == 16  # 16 big previews per page
    assert "% blurry" in page.locator(".blur-pct").first.inner_text()
    # pick one, then the whole list
    page.locator(".blur-tile .blur-foot").nth(2).click()
    page.wait_for_selector("text=1 picked")
    page.click(".blur-bar button:has-text('Select all')")
    page.wait_for_function("parseInt(document.querySelector('.blur-bar b').textContent) >= 40")
    # the action bar stays in view after scrolling down
    page.mouse.wheel(0, 900)
    page.wait_for_timeout(300)
    box = page.locator(".blur-bar").bounding_box()
    assert 0 <= box["y"] < 200
    y = page.evaluate("scrollY")
    assert y > 300
    # opening a photo and closing it with Escape keeps the place on the page
    page.locator(".blur-img img").nth(13).click()
    page.wait_for_selector(".viewer")
    page.keyboard.press("Escape")
    page.wait_for_selector(".viewer", state="detached")
    page.wait_for_timeout(600)
    assert abs(page.evaluate("scrollY") - y) < 5
    # next page
    page.click(".blur-bar button[aria-label='Next page']")
    page.wait_for_selector("text=17–32 of")
    assert not page.errors


def test_duplicates_select_all_and_delete_with_progress(page, env):  # noqa: F811
    page.click(".tool-card[data-tool=dupes]")
    page.wait_for_selector(".dup")
    assert page.locator(".dup-name").first.inner_text().endswith(".jpg")  # the file name is shown on its own
    page.locator(".dup", has_text="IMG_1001 copy.jpg").locator(".pick").check()
    page.wait_for_selector(".sticky-bar b:has-text('1 set picked')")
    page.click(".sticky-bar button.danger")
    page.wait_for_selector(".modal:has-text('for good')")
    page.click(".modal button.danger")
    page.wait_for_selector("#toast:has-text('Deleted 1 file')")
    assert not os.path.exists(os.path.join(env, "Copies", "IMG_1001 copy.jpg"))
    assert os.path.exists(os.path.join(env, "Pictures", "Maine", "IMG_1001.jpg"))
    assert not page.errors


def test_marking_fine_in_the_viewer_drops_it_from_the_list(page):
    page.click(".tool-card[data-tool=blurry]")
    page.wait_for_selector(".blur-tile")
    page.locator(".blur-img img").first.click()
    page.wait_for_selector(".viewer :text('16 left on this page')")
    first = page.evaluate("location.hash")
    page.keyboard.press("f")
    page.wait_for_selector(".viewer :text('15 left on this page')")
    assert page.evaluate("location.hash") != first  # moved on to the next photo
    # stepping back doesn't land on the photo marked fine
    page.keyboard.press("ArrowLeft")
    page.wait_for_timeout(300)
    assert page.evaluate("location.hash") != first
    page.keyboard.press("Escape")
    page.wait_for_selector(".viewer", state="detached")
    page.wait_for_function("document.querySelectorAll('.blur-tile').length === 16")
    assert not page.errors


def test_viewer_similar_photos_and_rotate(page, env):  # noqa: F811
    page.click(".tool-card[data-tool=blurry]")
    page.wait_for_selector(".blur-tile")
    page.locator(".blur-img img").first.click()
    page.wait_for_selector(".viewer .similar-tile")
    assert 1 <= page.locator(".viewer .similar-tile").count() <= 10
    # a similar photo opens in the viewer
    page.locator(".viewer .similar-tile").first.click()
    page.wait_for_timeout(300)
    assert page.locator(".viewer").count() == 1
    page.wait_for_selector(".viewer .rotate-tools")
    # turning only changes the screen until Save
    page.keyboard.press("r")
    page.wait_for_selector(".rotate-tools button:has-text('Save rotation')")
    page.click(".rotate-tools button:has-text('Save rotation')")
    page.wait_for_selector("#toast:has-text('Rotated')")
    page.wait_for_selector(".viewer :text('Rotated in the app')")
    assert not page.errors


def test_working_strip_at_the_bottom(page):
    """A slow request shows a working strip fixed to the bottom of the window that says what is loading."""
    page.evaluate("""() => { const f = window.fetch; window.fetch = (u, o) => String(u).includes('/api/duplicates')
        ? new Promise((r) => setTimeout(r, 1500)).then(() => f(u, o)) : f(u, o); }""")
    before = page.locator("h2.manage-title").bounding_box()
    page.click(".tool-card[data-tool=dupes]")
    page.wait_for_selector("#workbar.on .wb-text:has-text('Looking for duplicates')")
    # along the bottom edge, once it has slid in
    page.wait_for_function("Math.abs(document.querySelector('#workbar').getBoundingClientRect().bottom - innerHeight) <= 1")
    page.wait_for_selector(".dup")
    page.wait_for_function("!document.querySelector('#workbar .wb-text').textContent.includes('Looking for duplicates')")
    assert before is not None
    assert not page.errors
