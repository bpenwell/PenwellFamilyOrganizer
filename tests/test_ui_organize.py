"""Browser test for Manage › Organize folders: pick a layout, preview, move, undo."""
import os
import threading

import pytest

from familyphotos import drives
from familyphotos.catalog import Library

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
    card = page.locator(".tool-card[data-tool=organize]")
    card.wait_for()
    assert "Pick a folder layout" in card.inner_text()
    card.click()
    page.wait_for_selector(".org-layout")
    assert page.locator(".org-layout").count() == 6
    page.click(".org-layout[data-layout=year]")
    page.fill(".org-dest", "Family Photos")
    page.check("input[name=org-scope][value=all]")
    page.click(".org-go")
    page.wait_for_selector(".org-apply")
    assert "Family Photos/2005/DSC0001.jpg" in page.locator(".org-moves").inner_text()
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
