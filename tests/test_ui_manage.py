"""Browser tests for the Manage tab's Duplicates and Blurry photos review pages."""
import os
import shutil
import threading
import time

import pytest

from familyphotos import drives
from familyphotos.catalog import Library

from .test_app import _textured, env, scan  # noqa: F401  (fixture and helpers)
from .manage_boxes import open_checklist, open_tool

if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
    import playwright.sync_api as playwright
else:
    playwright = pytest.importorskip("playwright.sync_api")


@pytest.fixture()
def page(env, monkeypatch):  # noqa: F811
    from familyphotos import server as srv_mod

    monkeypatch.setenv("FAMILYPHOTOS_NO_UPDATE_CHECK", "1")
    monkeypatch.setattr(srv_mod.faces, "support", lambda: {"ok": False, "reason": "Not in these tests."})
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
    open_tool(page, "blurry")
    page.wait_for_selector(".blur-tile")
    page.select_option(".blur-bar select[aria-label='Photos per page']", "24")
    page.wait_for_function("document.querySelectorAll('.blur-tile').length === 24")
    assert "% blurry" in page.locator(".blur-pct").first.inner_text()
    # pick one, then the page; there's no "select all" that reaches photos on other pages (2.3)
    page.locator(".blur-tile .blur-foot").nth(2).click()
    page.wait_for_selector("text=1 picked")
    assert page.locator(".blur-bar button:has-text('Pick all')").count() == 0
    page.click(".blur-bar button:has-text('Pick this page')")
    page.wait_for_function("parseInt(document.querySelector('.blur-bar b').textContent) === 24")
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
    page.wait_for_selector("text=25–40 of")
    assert not page.errors


def test_duplicates_select_all_and_delete_with_progress(page, env):  # noqa: F811
    open_tool(page, "dupes")
    page.wait_for_selector(".dup")
    assert page.locator(".dup-name").first.inner_text().endswith(".jpg")  # the file name is shown on its own
    page.locator(".dup", has_text="IMG_1001 copy.jpg").locator(".pick").check()
    page.wait_for_selector(".sticky-bar b:has-text('1 photo picked to remove')")
    page.click(".sticky-bar button.danger")
    # one question for a few photos: archive or delete
    page.wait_for_selector(".modal:has-text('Archive or delete 1 file?')")
    page.click(".modal button.danger:text-is('Delete for good')")
    page.wait_for_selector("#toast:has-text('Deleted 1 file')")
    assert not os.path.exists(os.path.join(env, "Copies", "IMG_1001 copy.jpg"))
    assert os.path.exists(os.path.join(env, "Pictures", "Maine", "IMG_1001.jpg"))
    assert not page.errors


def test_marking_fine_in_the_viewer_drops_it_from_the_list(page):
    open_tool(page, "blurry")
    page.wait_for_selector(".blur-tile")
    page.select_option(".blur-bar select[aria-label='Photos per page']", "24")
    page.wait_for_function("document.querySelectorAll('.blur-tile').length === 24")
    page.locator(".blur-img img").first.click()
    page.wait_for_selector(".viewer :text('24 left on this page')")
    first = page.evaluate("location.hash")
    page.keyboard.press("f")
    page.wait_for_selector(".viewer :text('23 left on this page')")
    assert page.evaluate("location.hash") != first  # moved on to the next photo
    # stepping back doesn't land on the photo marked fine
    page.keyboard.press("ArrowLeft")
    page.wait_for_timeout(300)
    assert page.evaluate("location.hash") != first
    page.keyboard.press("Escape")
    page.wait_for_selector(".viewer", state="detached")
    page.wait_for_function("document.querySelectorAll('.blur-tile').length === 24")
    assert not page.errors


def test_viewer_similar_photos_and_rotate(page, env):  # noqa: F811
    open_tool(page, "blurry")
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
    page.wait_for_selector(".rotate-tools button:has-text('Save the turn')")
    page.click(".rotate-tools button:has-text('Save the turn')")
    page.wait_for_selector("#toast:has-text('The turn is saved')")
    page.wait_for_selector(".viewer :text('Turned in the app')")
    assert not page.errors


def test_archive_from_duplicates_then_put_back_from_the_archive_tab(page, env):  # noqa: F811
    copy = os.path.join(env, "Copies", "IMG_1001 copy.jpg")
    open_tool(page, "dupes")
    page.wait_for_selector(".dup")
    page.locator(".dup", has_text="IMG_1001 copy.jpg").locator(".pick").check()
    page.click(".sticky-bar button.danger")
    page.wait_for_selector(".modal:has-text('Archive or delete 1 file?')")
    page.click(".modal button.primary:has-text('Archive it')")
    page.wait_for_selector("#toast:has-text('Archived 1 file')")
    archived = os.path.join(env, drives.LIB_DIR, "Archive", "Copies", "IMG_1001 copy.jpg")
    assert not os.path.exists(copy) and os.path.exists(archived)
    # the Archive tab lists it with the free space, and puts it back
    page.goto(page.url.split("#")[0] + "#/manage")
    open_tool(page, "archive")
    page.wait_for_selector(".archive-tile")
    assert "free of" in page.locator(".archive-space").inner_text()
    assert "Copies/IMG_1001 copy.jpg" in page.locator(".archive-tile").first.inner_text()
    page.locator(".archive-tile .pick").first.check()
    page.click(".sticky-bar button:has-text('Put back 1')")
    page.wait_for_selector("#toast:has-text('Put back 1 file')")
    assert os.path.exists(copy) and not os.path.exists(archived)
    page.wait_for_selector(".archive-view:has-text('Nothing archived')")
    assert not page.errors


def test_photos_tab_multi_select_archive(page, env):  # noqa: F811
    page.goto(page.url.split("#")[0] + "#/photos?mode=gallery")
    page.wait_for_selector(".cell")
    tiles = page.locator(".cell")
    tiles.nth(0).click(modifiers=["Control"])
    tiles.nth(1).click(modifiers=["Control"])
    page.wait_for_selector(".actionbar b:has-text('2 picked')")
    page.click(".actionbar button:has-text('Archive or delete')")
    page.click(".modal button.primary:has-text('Archive 2 files')")
    page.wait_for_selector("#toast:has-text('Archived 2 files')")
    page.goto(page.url.split("#")[0] + "#/manage")
    open_tool(page, "archive")
    page.wait_for_selector(".archive-view:has-text('2 photos set aside')")
    assert not page.errors


def test_working_strip_at_the_bottom(page):
    """A slow request shows a working strip fixed to the bottom of the window that says what is loading."""
    page.evaluate("""() => { const f = window.fetch; window.fetch = (u, o) => String(u).includes('/api/duplicates')
        ? new Promise((r) => setTimeout(r, 1500)).then(() => f(u, o)) : f(u, o); }""")
    before = page.locator("h2.manage-title").bounding_box()
    open_tool(page, "dupes")
    page.wait_for_selector("#workbar.on .wb-text:has-text('Looking for duplicates')")
    # along the bottom edge, once it has slid in
    page.wait_for_function("Math.abs(document.querySelector('#workbar').getBoundingClientRect().bottom - innerHeight) <= 1")
    page.wait_for_selector(".dup")
    page.wait_for_function("!document.querySelector('#workbar .wb-text').textContent.includes('Looking for duplicates')")
    assert before is not None
    assert not page.errors


def test_swipe_review_keep_one_archive_rest_with_undo(page, env):  # noqa: F811
    open_tool(page, "dupes")
    page.wait_for_selector(".dup")
    assert page.locator(".rv-size input").count() == 1  # the picture size slider
    page.click("button.swipe-go")
    page.wait_for_selector(".sw-bg .sw-card")
    rest = page.locator(".sw-card").count() - 1
    assert rest >= 1
    # the rest of a set is archived unless the mode says delete; M switches
    assert "on" in page.locator(".sw-m-archive").get_attribute("class")
    page.keyboard.press("m")
    assert "on" in page.locator(".sw-m-delete").get_attribute("class")
    page.keyboard.press("m")
    page.keyboard.press("1")  # keep photo 1, archive the rest
    page.wait_for_selector(f".sw-t-arc:has-text('{rest} to archive')")
    page.wait_for_selector(".sw-title:has-text('Set 2 of')")
    page.keyboard.press("z")  # one undo takes back the whole set
    page.wait_for_selector(".sw-t-arc:has-text('0 to archive')")
    page.wait_for_selector(".sw-title:has-text('Set 1 of')")
    page.keyboard.press("2")
    page.wait_for_selector(f".sw-t-arc:has-text('{rest} to archive')")
    page.click(".sw-head button.primary:has-text('Done')")
    page.wait_for_selector(".modal:has-text('Go ahead with your choices?')")
    assert "for good" not in page.locator(".modal").inner_text().split("All other photos stay")[0]
    page.click(f".modal button.primary:has-text('Archive {rest}')")
    page.wait_for_selector("#toast:has-text('Archived')")
    assert page.locator(".sw-bg").count() == 0
    assert os.listdir(os.path.join(env, drives.LIB_DIR, "Archive"))
    assert not page.errors


def test_swipe_review_blurry_one_at_a_time(page):
    open_tool(page, "blurry")
    page.wait_for_selector(".blur-tile")
    page.click("button.swipe-go")
    page.wait_for_selector(".sw-bg .sw-card")
    assert page.locator(".sw-card").count() == 1
    first = page.locator(".sw-name").inner_text()
    page.keyboard.press("ArrowLeft")  # delete
    page.wait_for_function(f"document.querySelector('.sw-name') && document.querySelector('.sw-name').textContent !== {first!r}")
    page.keyboard.press("ArrowRight")  # keep
    page.wait_for_selector(".sw-t-del:has-text('1 to delete')")
    page.wait_for_selector(".sw-t-keep:has-text('1 kept')")
    page.keyboard.press("Escape")  # asks before anything happens
    page.wait_for_selector(".modal:has-text('Delete 1 photo for good.')")
    page.click(".modal button:has-text('Forget my choices')")
    page.wait_for_selector(".sw-bg", state="detached")
    assert not page.errors


def _keep_all(page):
    page.click("button.swipe-go")
    page.wait_for_selector(".sw-bg .sw-card")
    n = int(page.inner_text(".sw-title b").split(" of ")[1])
    for i in range(n):
        page.wait_for_selector(f".sw-title:has-text('Set {i + 1} of {n}')")
        page.keyboard.press("ArrowRight")
    page.wait_for_selector(".sw-end")
    page.click(".sw-end button.primary")
    page.wait_for_selector(f".modal:has-text('Keep {n} photo')")
    return n


def test_photos_kept_in_swipe_review_leave_the_blurry_list(page):
    open_tool(page, "blurry")
    page.wait_for_selector(".blur-tile")
    before = page.locator(".blur-tile").count()
    assert _keep_all(page) == before
    # nothing is saved until it's confirmed
    page.click(".modal button:has-text('Forget my choices')")
    page.wait_for_selector(".sw-bg", state="detached")
    assert page.evaluate("api('/api/blurry').then((r) => r.total)") == before
    _keep_all(page)
    page.click(f".modal button.primary:has-text('Keep {before}')")
    page.wait_for_selector(".sw-bg", state="detached")
    page.wait_for_selector("text=No blurry photos found.")
    assert page.evaluate("api('/api/blurry').then((r) => r.total)") == 0
    page.check("label:has-text('Show ones marked fine') input")
    page.wait_for_selector(f"text={before} photo")
    assert page.locator(".blur-tile").count() == before
    assert not page.errors


def test_copies_and_blurry_come_before_faces_which_can_run_meanwhile(page, monkeypatch):
    from familyphotos import server as srv_mod

    monkeypatch.setattr(srv_mod.faces, "support", lambda: {"ok": True, "models_ready": True})
    page.reload()
    page.wait_for_selector(".next-up .next-faces")
    assert "Duplicates" in page.inner_text(".next-up h3")
    assert "start here" in page.inner_text(".next-kicker").lower()
    open_checklist(page)
    tools = page.locator(".step.tool-card").evaluate_all("cs => cs.map(c => c.dataset.tool)")
    assert tools[:3] == ["screenshots", "dupes", "blurry"] and "faces" not in tools
    steps = page.locator(".step").evaluate_all("cs => cs.map(c => c.dataset.tool || c.dataset.place || c.dataset.step)")
    assert steps[:4] == ["screenshots", "dupes", "blurry", "naming"] and steps.count("naming") == 1  # one People step, not two
    step = page.locator(".step[data-step=naming]")
    assert "People" in step.text_content() and "Faces aren't turned on yet" in step.text_content()
    page.click(".box-page > .back")
    page.click(".next-faces")
    page.wait_for_selector(".manage-guide .guide-title:text-is('People')")
    page.wait_for_selector(".face-status button:text-is('Look for faces')")  # the People page starts it
    assert "#/people" in page.url
    srv_mod.STATE.require_lib().meta_set("faces_enabled", "1")
    page.click(".manage-guide .back")
    page.wait_for_selector(".next-up:not(.counting) h3:has-text('Duplicates')")
    open_checklist(page)
    assert page.locator(".step[data-tool=faces]").count() == 0 and page.locator(".step[data-step=naming]").count() == 1
    assert "Faces aren't turned on yet" not in page.locator(".step[data-step=naming]").text_content()
    assert not page.errors


def test_manage_says_what_is_next_and_keeps_the_place(page):
    """Manage is one guided list: Next up, a checklist with ⓘ explanations, and a guide bar in each step
    with what's left and a Next button. Coming back offers to pick up where you left off."""
    page.wait_for_selector(".next-up:not(.counting) .next-go")
    assert "Duplicates" in page.locator(".next-up h3").inner_text()
    assert page.locator(".next-up .next-progress").count() == 0  # what was done is on Manage > Progress (test_progress.py)
    tip = page.locator(".next-up h3 .info-tip").get_attribute("data-tip")
    assert "Exact copies:" in tip and "Nearly identical:" in tip and "Look-alikes:" in tip
    open_checklist(page)
    steps = page.locator(".steps .step").evaluate_all("cs => cs.map(c => c.dataset.tool || c.dataset.place || c.dataset.step)")
    assert steps == ["screenshots", "dupes", "blurry", "events", "review", "dates"]
    review = page.locator(".step[data-place=review]")  # AI tags were never used: nothing somebody finished
    assert "idle" in review.get_attribute("class") and "Nothing yet" in review.inner_text()
    assert page.inner_text(".manage-count") == "0 done · 2 to do · 4 nothing yet"  # every box is counted
    assert page.locator(".step[data-tool=dupes] .info-tip").get_attribute("data-tip")
    # the explanations of tools sit behind ⓘ, and every tool shows up once
    tools = page.locator(".step.tool-card").evaluate_all("cs => cs.map(c => c.dataset.tool)")
    assert len(tools) == len(set(tools))
    words = page.evaluate("dupesSummary({ dupes: 6, dupes_tiers: { exact: 1, same: 2, similar: 3 } })")
    assert words == "6 extra photos: 1 exact copy + 2 nearly identical + 3 look-alikes"
    page.click(".box-page > .back")
    page.click(".next-go")
    page.wait_for_selector(".manage-guide .guide-title:has-text('Duplicates')")
    assert "Step 2 of" in page.locator(".manage-guide .guide-pos").inner_text()
    assert "exact copies" in page.locator(".manage-guide .guide-left").inner_text()
    page.click(".manage-guide .guide-go:has-text('Blurry')")
    page.wait_for_selector(".blur-tile")
    assert "tool=blurry" in page.url
    page.click(".manage-guide .back")
    page.wait_for_selector(".next-up:not(.counting) .next-go")
    assert "pick up where you left off" in page.locator(".next-kicker").inner_text().lower()
    assert "Blurry" in page.locator(".next-up h3").inner_text()
    page.click(".next-up button:has-text('Skip for now')")
    assert "Duplicates" in page.locator(".next-up h3").inner_text()
    # the Review page gets the guide bar too
    open_checklist(page)
    page.click(".step[data-place=review]")
    page.wait_for_selector(".manage-guide .guide-left:has-text('Nothing yet')")
    assert page.locator(".crumb .back").count() == 1
    assert not page.errors


def _slow_compare(srv_mod, monkeypatch):
    """Comparing the photos takes until the returned event is set, as on a drive with 140,000 of them."""
    go, real = threading.Event(), srv_mod.dupes.find_groups

    def slow(lib, similar=True, progress=lambda done, total: None):
        n = 0
        while not go.wait(0.2):
            n += 1
            progress(1000 * n, 140000)
        return real(lib, similar, progress)
    srv_mod.STATE.bestshot.thread.join(30)  # it asks for the same sets when the library opens
    monkeypatch.setattr(srv_mod.dupes, "find_groups", slow)
    srv_mod._cache.clear()
    srv_mod._slow_last.clear()
    srv_mod._counts.clear()
    srv_mod.USER_CHANGES[0] += 1
    return go


def test_never_all_caught_up_while_photos_are_still_compared(page, monkeypatch):
    """A new drive with 140,000 photos said "All caught up" while it was still looking for copies."""
    from familyphotos import server as srv_mod

    with srv_mod.STATE.require_lib().conn() as c:  # nothing else to do: only the copies aren't known yet
        c.execute("UPDATE photos SET blur_ok=1")
    page.wait_for_selector(".next-up .next-go")
    page.evaluate("localStorage.clear(); manageOf = null")  # a drive it never counted before
    go = _slow_compare(srv_mod, monkeypatch)
    try:
        page.evaluate("""() => { window.seen = []; new MutationObserver(() => window.seen.push(document.body.innerText))
            .observe(document.body, { childList: true, subtree: true }); }""")
        page.evaluate("document.querySelector('#tabs button[data-tab=photos]').click()")
        page.wait_for_selector(".cell, .home, main")
        page.evaluate("document.querySelector('#tabs button[data-tab=manage]').click()")
        page.wait_for_selector(".next-up.counting h3:has-text('Comparing your photos to find copies')")
        page.wait_for_selector(".next-left:has-text('of 140,000 photos'):has-text('left')", timeout=20000)  # and how long it takes
        page.wait_for_selector("#workbar.on .wb-text:has-text('Comparing your photos to find copies')")
        assert not page.evaluate("window.seen.some((t) => /all caught up|nothing waiting\\. time/i.test(t))")
        assert not page.evaluate("window.seen.some((t) => /(^|\\n)\\s*Loading…/.test(t))")
        open_checklist(page)
        page.wait_for_selector(".step.still[data-tool=dupes]")  # there the whole time, not hidden while it counts
        page.click(".box-page > .back")
    finally:
        go.set()
    page.wait_for_selector(".next-up .next-go")
    assert "Duplicates" in page.inner_text(".next-up h3")
    assert not page.errors


def test_all_caught_up_once_everything_was_checked(page):
    from familyphotos import server as srv_mod

    page.wait_for_selector(".next-up .next-go")
    keys = page.evaluate("fetch('/api/duplicates?similar=1').then((r) => r.json()).then((d) => d.groups.map((g) => g.key))")
    lib = srv_mod.STATE.require_lib()
    srv_mod.dupes.keep_all(lib, keys)
    with lib.conn() as c:
        c.execute("UPDATE photos SET blur_ok=1")
    page.reload()
    page.wait_for_selector(".next-up.done .next-kicker:has-text('All caught up')")
    assert not page.errors


def test_a_check_that_fails_is_said_and_can_be_tried_again(page, monkeypatch):
    from familyphotos import server as srv_mod

    with srv_mod.STATE.require_lib().conn() as c:
        c.execute("UPDATE photos SET blur_ok=1")
    real = srv_mod.dupes.find_groups

    def broken(*a, **k):
        raise RuntimeError("no such thing")
    page.wait_for_selector(".next-up .next-go")  # the first comparison is over: broken any earlier, it could be that one that fails
    monkeypatch.setattr(srv_mod.dupes, "find_groups", broken)
    page.evaluate("localStorage.clear()")
    srv_mod._cache.clear()
    srv_mod._slow_last.clear()
    srv_mod._counts.clear()
    page.reload()
    page.wait_for_selector(".next-up.failed .next-again")
    open_checklist(page)
    assert "Couldn't be checked" in page.inner_text(".step[data-tool=dupes]")
    page.click(".box-page > .back")

    def slow(*a, **k):  # on a big library it takes longer than Manage waits for it
        time.sleep(srv_mod.MANAGE_WAIT + 2)
        return real(*a, **k)
    monkeypatch.setattr(srv_mod.dupes, "find_groups", slow)
    page.click(".next-again")
    page.wait_for_selector(".next-up .next-go")
    assert "Duplicates" in page.inner_text(".next-up h3")
    assert not page.errors


def test_the_last_count_shows_at_once_after_the_app_was_closed(page, monkeypatch):
    from familyphotos import server as srv_mod

    page.wait_for_selector(".next-up .next-go")
    go = _slow_compare(srv_mod, monkeypatch)
    try:
        page.reload()
        page.wait_for_selector(".next-up .next-go")
        assert "exact cop" in page.inner_text(".next-left")
    finally:
        go.set()
    assert not page.errors


def test_duplicates_page_says_how_long_and_blurry_doesnt_wait(page, monkeypatch):
    from familyphotos import server as srv_mod

    page.wait_for_selector(".next-up .next-go")
    go = _slow_compare(srv_mod, monkeypatch)
    try:
        open_tool(page, "dupes")
        page.wait_for_selector(".cmp-panel .cmp-how:has-text('of 140,000 photos'):has-text('left')", timeout=20000)
        page.click(".manage-guide .back")
        open_tool(page, "blurry")
        page.wait_for_selector(".blur-tile")
        assert not go.is_set()
        page.click(".manage-guide .back")
        open_tool(page, "dupes")
        page.wait_for_selector(".cmp-panel")
    finally:
        go.set()
    page.wait_for_selector(".dup")
    assert page.locator(".cmp-panel").count() == 0
    assert not page.errors


def test_the_checklist_is_a_box_like_the_others(page):
    page.wait_for_selector(".next-up:not(.counting) .next-go")
    assert page.locator(".box-cards .box-card").first.get_attribute("data-box") == "checklist"
    page.wait_for_selector(".box-card[data-box=checklist]:has-text('2 to do')")
    assert page.locator(".step").count() == 0 and "second copy of this drive" not in page.inner_text("main")
    open_checklist(page)
    assert "tool=box-checklist" in page.url
    page.click(".step[data-tool=blurry]")
    page.wait_for_selector(".blur-tile")
    page.go_back()
    page.wait_for_selector(".checklist .step[data-tool=dupes]")
    page.click(".box-page > .back")
    page.wait_for_selector(".next-up")
    assert not page.errors


def test_steps_keep_their_place_and_number_and_get_one_tick(page):
    from familyphotos import server as srv_mod

    look = """() => [...document.querySelectorAll('.steps .step')].map((c) => [c.dataset.tool || c.dataset.place || c.dataset.step,
        c.querySelector('.step-num').textContent, (c.innerText.match(/✓/g) || []).length])"""
    page.wait_for_selector(".next-up:not(.counting) .next-go")
    open_checklist(page)
    before = page.evaluate(look)
    page.click(".box-page > .back")
    assert [n for _, n, _ in before] == ["1", "2", "3", "4", "5", "6"] and not any(t for *_, t in before)
    assert "step 2 of 6" in page.inner_text(".next-kicker").lower()
    keys = page.evaluate("fetch('/api/duplicates?similar=1').then((r) => r.json()).then((d) => d.groups.map((g) => g.key))")
    srv_mod.dupes.keep_all(srv_mod.STATE.require_lib(), keys)
    page.reload()
    page.wait_for_selector(".next-up:not(.counting) h3:has-text('Blurry')")
    assert "step 3 of 6" in page.inner_text(".next-kicker").lower()
    open_checklist(page)
    page.wait_for_selector(".step.done[data-tool=dupes]")
    after = page.evaluate(look)
    assert [k for k, *_ in after] == [k for k, *_ in before]
    assert [n for _, n, _ in after] == ["1", "✓", "3", "4", "5", "6"]
    assert [t for *_, t in after] == [0, 1, 0, 0, 0, 0]
    assert page.inner_text(".manage-count") == "1 done · 1 to do · 4 nothing yet"
    assert not page.errors


def test_the_last_copy_is_said_and_takes_one_press(page, env):  # noqa: F811
    path = page.evaluate("""async () => {
      for (const x of (await api('/api/photos?limit=500')).items) {
        const sets = [{ ids: [x.id], keep_id: null }];
        if ((await api('/api/delete/look', { sets })).last) { deleteFlow(sets); return x.path; }
      }
    }""")
    page.wait_for_selector(".last-copy:has-text('no copy of this photo will be left on this drive.')")
    assert page.locator(".last-copy input").count() == 0  # one photo: being told is enough
    page.click(".modal button.danger:text-is('Delete for good')")
    page.wait_for_selector("#toast:has-text('Deleted 1 file')")
    assert not os.path.exists(os.path.join(env, *path.split("/")))
    assert not page.errors


def _ask(page, path):
    """Open the question for one photo, as the photo's own page does."""
    pid = page.evaluate("async (p) => (await api('/api/photos?limit=500')).items.find((x) => x.path === p).id", path)
    page.evaluate("(id) => deleteFlow([{ ids: [id], keep_id: null }])", pid)
    page.wait_for_selector(".archive-choice")
    return pid


def test_archiving_offers_undo_and_the_photo_comes_back(page, env):  # noqa: F811
    path = "Pictures/Soft/soft07.jpg"
    page.evaluate("location.hash = '#/photos?folder=Pictures%2FSoft'")
    page.wait_for_selector("#grid .cell")
    pid = _ask(page, path)
    page.click(".modal button.primary:text-is('Archive it')")
    page.wait_for_selector("#toast.on:has-text('Archived 1 file') .toast-act:text-is('Undo')")
    assert not os.path.exists(os.path.join(env, *path.split("/")))
    page.click("#toast .toast-act")
    page.wait_for_selector("#toast:has-text('Put back 1 file')")
    assert page.locator("#toast .toast-act").count() == 0  # nothing to undo about an Undo
    assert os.path.isfile(os.path.join(env, *path.split("/")))
    page.wait_for_function("(id) => S.items.some((x) => x.id === id)", arg=pid)
    assert not page.errors


def test_deleting_for_good_offers_no_undo(page):
    _ask(page, "Pictures/Soft/soft07.jpg")
    page.click(".modal button.danger:text-is('Delete for good')")
    page.wait_for_selector("#toast.on:has-text('Deleted 1 file')")
    assert page.locator("#toast .toast-act").count() == 0


def test_the_question_says_when_a_photo_that_looks_the_same_stays(page):
    _ask(page, "Copies/IMG_1001 copy.jpg")
    page.wait_for_selector(".alike-stays:has-text('An exact copy of this photo stays')")
    page.keyboard.press("Escape")
    page.wait_for_selector(".archive-choice", state="detached")
    alike = page.evaluate("""async () => {
      for (const x of (await api('/api/photos?limit=500')).items) {
        if ((await api('/api/photo/' + x.id)).dupes.length) continue;
        const near = (await api('/api/similar/' + x.id)).items[0];
        if (near && near.closeness >= 95) return x.path;
      }
    }""")
    _ask(page, alike)
    page.wait_for_selector(".alike-stays img")
    assert "looks almost the same and stays in your library" in page.inner_text(".alike-stays")
    assert not page.errors
