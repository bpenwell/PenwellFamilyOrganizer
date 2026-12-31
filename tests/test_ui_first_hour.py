"""The first hour in the browser: small windows, a drive pulled out, files that can't be shown, dialogs."""
import os

import pytest

from familyphotos import drives

from .test_app import env  # noqa: F401
from .test_ui import app_url, page, playwright, settle  # noqa: F401


def goto(pg, route):
    pg.goto(pg.url.split("#")[0] + route)
    settle(pg)


def test_nothing_is_pushed_off_a_narrow_window(page):  # noqa: F811
    for w in (400, 700, 1000, 1110, 1190, 1366):
        page.set_viewport_size({"width": w, "height": 760})
        for route in ("#/photos", "#/photos?mode=gallery", "#/videos", "#/manage", "#/people"):
            goto(page, route)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (w, route)
    page.set_viewport_size({"width": 700, "height": 760})
    goto(page, "#/photos?mode=gallery")
    b = page.locator("header.top .theme-switch").bounding_box()
    assert b["x"] + b["width"] <= 700


def test_info_bubbles_open_inside_the_window(page):  # noqa: F811
    tip = page.locator("#chips .info-tip")
    tip.hover()
    assert page.evaluate("getComputedStyle(document.querySelector('#chips .info-tip'), '::after').display") == "block"
    assert "below" in tip.get_attribute("class")  # above it the bubble was cut off by the top of the window
    assert "[object" not in tip.get_attribute("aria-label")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_shortcuts_list_opens_at_the_top(page):  # noqa: F811
    page.set_viewport_size({"width": 1100, "height": 600})
    page.keyboard.press("?")
    page.wait_for_selector(".modal.keys-help")
    assert page.evaluate("[...document.querySelectorAll('.modal-bg, .modal.keys-help, .modal.keys-help *')].every((e) => e.scrollTop === 0)")


def test_drive_pulled_out(page, env):  # noqa: F811
    calls = []
    page.on("request", lambda r: calls.append(r.url) if r.url.endswith("/api/vault") else None)
    page.evaluate("VAULT.status = null")
    os.rename(env, env + "-gone")
    try:
        page.locator(".cell").first.click()
        page.wait_for_selector(".viewer .info:has-text(\"couldn't be loaded\")")  # was "Loading…" for ever
        page.keyboard.press("Escape")
        page.click("[data-tab=manage]")
        page.wait_for_timeout(1500)
        assert len(calls) <= 3, len(calls)  # asked again and again as fast as it could
        page.goto(page.url.split("#")[0])
        page.reload()
        page.wait_for_selector('#drives:has-text("isn\'t plugged in")')
    finally:
        os.rename(env + "-gone", env)


def test_damaged_photo_says_so(page):  # noqa: F811
    goto(page, "#/photos?q=broken.jpg")
    page.locator(".cell").first.click()
    page.wait_for_selector(".viewer .vcant")
    page.wait_for_selector(".viewer .info:has-text('The file is damaged')")  # the details come in after the picture
    info = page.inner_text(".viewer .info")
    assert "The file is damaged" in info and "Error" not in info
    assert page.locator(".viewer button:text-is('Crop…'), .rotate-tools").count() == 0


def test_dates_of_several_photos_are_typed_in_words(page):  # noqa: F811
    cells = page.locator(".cell")
    cells.nth(0).click(modifiers=["Control"])
    cells.nth(1).click(modifiers=["Control"])
    page.click(".actionbar button:text-is('Fix date')")
    page.wait_for_selector(".modal h2:text-is('Fix the date of 2 photos')")
    page.fill(".modal input[aria-label=Date]", "Summer 1998")
    page.wait_for_selector(".fd-says:has-text('July 1998')")
    page.click(".modal button:text-is('Save typed date')")
    page.wait_for_selector("#toast:has-text('Date fixed for 2 photos')")
    goto(page, "#/photos?mode=gallery&year=1998")
    assert page.locator(".cell").count() == 2


def test_this_is_needs_a_name_and_reads_right(page):  # noqa: F811
    page.locator(".cell").first.click()
    page.click(".viewer button:text-is('This is…')")
    page.wait_for_selector(".modal h2:text-is('This photo is…')")
    page.click(".modal button:text-is('Save')")
    page.wait_for_selector("#toast:has-text('Type a name first.')")
    assert page.locator("#toast button").count() == 0  # nothing went wrong, so nothing to report
    page.fill(".modal input >> nth=0", "Lake cabin")
    page.click(".modal button:text-is('Save')")
    page.wait_for_selector("#toast:has-text('Tagged 1 photo as Lake cabin.')")


def test_crop_box_can_be_drawn_across_the_photo(page):  # noqa: F811
    goto(page, "#/photos?q=DSC0002")
    page.locator(".cell").first.click()
    page.click(".viewer button[aria-label='Crop…']")
    page.wait_for_function("document.querySelector('.crop-img') && document.querySelector('.crop-img').naturalWidth > 0")
    b = page.locator(".crop-stage").bounding_box()

    def drag(x0, y0, x1, y1):
        page.mouse.move(b["x"] + b["width"] * x0, b["y"] + b["height"] * y0)
        page.mouse.down()
        page.mouse.move(b["x"] + b["width"] * x1, b["y"] + b["height"] * y1, steps=4)
        page.mouse.up()

    def left():
        return page.evaluate("parseFloat(document.querySelector('.crop-rect').style.left)")

    drag(.3, .3, .7, .7)
    assert abs(left() - 30) < 2 and abs(page.evaluate("parseFloat(document.querySelector('.crop-rect').style.width)") - 40) < 2
    drag(.5, .5, .6, .5)  # now a drag inside moves the box
    assert abs(left() - 40) < 2


def test_lucky_drops_a_choice_nothing_fits(page):  # noqa: F811
    page.evaluate("localStorage.setItem('fp.lucky', JSON.stringify({ who: 'Nobody Here', fav: true }))")
    page.evaluate("openLucky()")
    page.wait_for_selector(".lucky .lk-img.on")  # was stuck on "No photos fit" without a way to clear the choice
    page.keyboard.press("Escape")


def test_empty_drive_says_what_to_do(tmp_path, monkeypatch):
    if not playwright:
        pytest.skip("no browser")
    import threading

    from familyphotos import server as srv_mod
    from familyphotos.catalog import Library

    from .test_app import scan

    root = tmp_path / "empty"
    (root / "Some folder").mkdir(parents=True)
    monkeypatch.setenv("FAMILYPHOTOS_ROOTS", str(root))
    monkeypatch.setenv("FAMILYPHOTOS_DATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("FAMILYPHOTOS_NO_UPDATE_CHECK", "1")
    d = drives.list_drives()[0]
    scan(Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive"))
    srv_mod.STATE.__init__()
    srv_mod.open_library(d["volume_id"])
    srv = srv_mod.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with playwright.sync_playwright() as p:
            exe = "/usr/bin/google-chrome"
            b = p.chromium.launch(executable_path=exe) if os.path.exists(exe) else p.chromium.launch()
            pg = b.new_page()
            pg.goto(f"http://127.0.0.1:{srv.server_address[1]}/#/photos")
            pg.wait_for_selector(".hero-sub:has-text('Nothing here yet')")
            pg.click("text=choose another drive")
            pg.wait_for_selector("#drives .drive")
            b.close()
    finally:
        srv.shutdown()
        srv.server_close()
