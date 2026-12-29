"""Browser test for Manage › Folders › Sort photos: pick how folders look, preview, move, undo."""
import os
import threading

import pytest

from familyphotos import drives
from familyphotos.catalog import Library

from .manage_boxes import open_tool
from .test_app import env, scan  # noqa: F401  (fixture and helpers)

if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
    import playwright.sync_api as playwright
else:
    playwright = pytest.importorskip("playwright.sync_api")


@pytest.fixture()
def page(env, monkeypatch):  # noqa: F811
    from familyphotos import server as srv_mod

    monkeypatch.setenv("FAMILYPHOTOS_NO_UPDATE_CHECK", "1")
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
        pg = browser.new_page(viewport={"width": 1280, "height": 900})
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


def test_organize_preview_move_and_undo(page, env):  # noqa: F811
    page.click(".box-card[data-box=folders]")
    card = page.locator(".box-row[data-tool=organize]")
    card.wait_for()
    assert "Sort photos" in card.inner_text()
    assert "Select how folders look" in card.inner_text()
    card.click()
    page.wait_for_selector(".org-layout")
    assert page.locator(".org-layout").count() == 7
    page.click(".org-layout[data-layout=year]")
    page.click(".org-more > summary")
    page.fill(".org-dest", "Family Photos")
    page.check("input[name=org-scope][value=all]")
    page.click(".org-go")
    page.wait_for_selector(".org-apply")
    assert "Family Photos/2005/DSC0001.jpg" in page.locator(".org-moves").text_content()
    assert page.locator(".org-fcard").count() >= 1  # a card per new folder, photos first
    assert "2005" in page.locator(".org-folders").inner_text()
    assert os.path.exists(os.path.join(env, "Pictures", "2005 Lake Trip", "DSC0001.jpg"))  # preview moved nothing
    # changing an option drops the old preview
    page.click(".org-layout[data-layout=year_month]")
    assert page.locator(".org-apply").count() == 0
    page.click(".org-layout[data-layout=year]")
    page.click(".org-go")
    page.click(".org-apply")
    page.click(".modal .actions button.primary")
    page.wait_for_selector(".org-run")
    assert os.path.exists(os.path.join(env, "Family Photos", "2005", "DSC0001.jpg"))
    assert not os.path.exists(os.path.join(env, "Pictures", "2005 Lake Trip"))
    page.click(".org-run button")
    page.click(".modal .actions button.primary")
    page.wait_for_selector(".org-run :text('Undone')")
    assert os.path.exists(os.path.join(env, "Pictures", "2005 Lake Trip", "DSC0001.jpg"))
    assert not page.errors, page.errors


def test_organize_examples_follow_month_style_and_decades(page):
    open_tool(page, "organize")
    page.wait_for_selector(".org-layout")
    ex = page.locator(".org-layout[data-layout=year_month] .org-example")
    ev = page.locator(".org-layout[data-layout=year_event] .org-example")
    yr = page.locator(".org-layout[data-layout=year] .org-example")
    assert ex.get_attribute("data-path") == "2009/July/IMG_1234.jpg"
    assert ev.get_attribute("data-path") == "2009/July 4 Lake trip/IMG_1234.jpg"
    # the month style only shows for layouts with months
    page.click(".org-layout[data-layout=year_month]")
    assert page.locator(".org-months-row").is_visible()
    page.click(".org-seg-opt:has(input[value=number])")
    assert ex.get_attribute("data-path") == "2009/07/IMG_1234.jpg"
    assert ev.get_attribute("data-path") == "2009/07-04 Lake trip/IMG_1234.jpg"
    page.click(".org-seg-opt:has(input[value=legacy])")
    assert ex.get_attribute("data-path") == "2009/2009-07 July/IMG_1234.jpg"
    # decades add a level above the year
    page.check(".org-decades")
    assert ex.get_attribute("data-path") == "2000s/2009/2009-07 July/IMG_1234.jpg"
    assert yr.get_attribute("data-path") == "2000s/2009/IMG_1234.jpg"
    assert "2000s" in ex.inner_text()
    person = page.locator(".org-layout[data-layout=person] .org-example").get_attribute("data-path")
    assert person.index("2000s/2009") > 0
    page.click(".org-layout[data-layout=year]")
    assert not page.locator(".org-months-row").is_visible()
    # photos and videos together by default, undated into "Date unknown"
    assert page.locator(".org-together").is_checked()
    assert page.locator("input[name=org-undated][value=folder]").is_checked()
    sent = {}
    page.on("request", lambda r: sent.update(r.post_data_json or {}) if r.url.endswith("/api/reorganize/preview") else None)
    page.click(".org-go")
    page.wait_for_selector(".org-apply, .org-none")
    o = sent["options"]
    assert o["months"] == "legacy" and o["decades"] is True and o["videos"] == "together" and o["undated"] == "folder"
    assert not page.errors, page.errors


def test_a_folder_that_was_there_already_is_named_before_files_move_into_it(page, env):  # noqa: F811
    from familyphotos import server as srv_mod
    from familyphotos.scanner import pick_folders

    from .sample_drive import _img

    lib = srv_mod.STATE.lib
    root = lib.drive_root
    _img(os.path.join(root, "Album", "theirs.jpg"), (9, 90, 9), size=(320, 240))
    tops = sorted({r[0].split("/")[0] for r in lib.conn().execute("SELECT path FROM photos WHERE path LIKE '%/%' AND status='ok'")})
    pick_folders(lib, tops, [])
    open_tool(page, "organize")
    page.wait_for_selector(".org-go")
    page.evaluate("document.querySelector('.org-more').open = true")
    page.fill(".org-dest", "Album")
    page.click(".org-go")
    page.wait_for_selector(".org-apply")
    assert "The files come from" in page.inner_text(".org-sources")
    assert "Album already holds 1 file that isn't in your library. It stays as it is" in page.inner_text(".org-preview .org-joins")
    page.click(".org-apply")
    page.wait_for_selector(".modal .org-joins")
    page.click(".modal button.primary")
    page.wait_for_function("() => fetch('/api/reorganize').then(r => r.json()).then(r => r.job && r.job.state === 'done')")
    assert os.path.exists(os.path.join(root, "Album", "theirs.jpg"))
    assert not page.errors
