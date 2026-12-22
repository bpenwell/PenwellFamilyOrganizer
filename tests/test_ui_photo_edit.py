"""Review page quick look: the panel beside the picture adds a tag, renames one and adds a story, while
K / X keep working (and not while typing)."""
import os

import pytest

from familyphotos import drives
from familyphotos.catalog import Library

from .test_app import env, scan  # noqa: F401  (fixture and helper)


@pytest.fixture()
def lib(env):  # noqa: F811
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    scan(lib)
    return lib


# ---------------------------------------------------------------- in the browser
if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
    import playwright.sync_api as playwright
else:
    playwright = pytest.importorskip("playwright.sync_api")


def test_review_quick_look_adds_a_tag_and_a_story(lib, monkeypatch):
    import threading

    from familyphotos import server as srv_mod

    monkeypatch.setenv("FAMILYPHOTOS_NO_UPDATE_CHECK", "1")
    c = lib.conn()
    pid = c.execute("SELECT id FROM photos WHERE status NOT IN ('missing','archived') AND kind='photo' ORDER BY id").fetchone()[0]
    lib.set_tag(pid, "Things", "picnic", "claude", 0.6, "review")
    lib.set_tag(pid, "Things", "blanket", "claude", 0.9, "ok")
    c.commit()
    srv_mod.STATE.__init__()
    srv_mod.open_library(drives.list_drives()[0]["volume_id"])
    srv = srv_mod.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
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
            pg.goto(f"http://127.0.0.1:{srv.server_address[1]}/#/review")
            card = pg.locator(".rv-group", has_text="picnic").first
            card.locator(".rv-tile .rv-img").first.click()
            panel = pg.locator(".ql-panel")
            panel.locator(".tag", has_text="blanket").wait_for()
            assert "Suggested by AI" in panel.locator(".tag", has_text="blanket").get_attribute("title")
            # add a tag: typing in the box doesn't trigger quick look's K / X keys
            panel.locator("button", has_text="+ Add tag").click()
            panel.locator("select[aria-label='Kind of tag']").select_option("People")
            box = panel.locator("input[aria-label='New tag']")
            box.fill("Kix Tester")
            box.press("Enter")
            panel.locator(".tag", has_text="Kix Tester").wait_for()
            assert pg.locator(".ql-bg").count() == 1
            names = {r[0]: (r[1], r[2]) for r in c.execute(
                "SELECT t.name, pt.source, pt.status FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE pt.photo_id=?", (pid,))}
            assert names["Kix Tester"] == ("user", "ok") and names["picnic"] == ("claude", "review")
            # rename a tag on this photo by clicking it
            panel.locator(".tag", has_text="blanket").click()
            pg.locator(".modal input[type=text]").fill("quilt")
            pg.locator(".modal button", has_text="Save").click()
            panel.locator(".tag", has_text="quilt").wait_for()
            # add a story
            panel.locator("button", has_text="Add a story").click()
            pg.locator(".modal textarea").fill("We spread the quilt under the big tree.")
            pg.locator(".modal button", has_text="Save").click()
            panel.locator(".pe-story", has_text="under the big tree").wait_for()
            assert pg.locator(".ql-bg").count() == 1  # still in quick look
            # the panel folds away with I, and K still keeps the reviewed tag
            pg.keyboard.press("i")
            assert "ql-panel-off" in pg.locator(".ql-bg").get_attribute("class")
            pg.keyboard.press("k")
            pg.wait_for_function("!document.querySelector('.ql-bg')")
            st = {r[0]: r[1] for r in c.execute(
                "SELECT t.name, pt.status FROM photo_tags pt JOIN tags t ON t.id=pt.tag_id WHERE pt.photo_id=?", (pid,))}
            assert st["picnic"] == "ok" and st["quilt"] == "ok" and st["blanket"] == "rejected"
            assert any("under the big tree" in s["body"] for s in lib.stories_for_photo(pid))
            assert not errors, errors
            browser.close()
    finally:
        srv.shutdown()
        srv.server_close()
        for job in (srv_mod.STATE.warmer, srv_mod.STATE.posters, srv_mod.STATE.looks):
            if job:
                job.stop.set()
