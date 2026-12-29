"""Browser tests for the search home, gallery mode, collapsible filters, theme switch and the Manage tab.

Run in headless Chromium; skipped when Playwright or a Chromium build isn't installed. CI installs both.
"""
import os
import threading

import pytest

from familyphotos import drives
from familyphotos.catalog import Library

from .test_app import env, scan  # noqa: F401  (fixture and helper)
from .manage_boxes import open_checklist, open_tool

if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
    import playwright.sync_api as playwright
else:
    playwright = pytest.importorskip("playwright.sync_api")


@pytest.fixture()
def app_url(env, monkeypatch):  # noqa: F811
    from familyphotos import server as srv_mod

    monkeypatch.setenv("FAMILYPHOTOS_NO_UPDATE_CHECK", "1")
    # A test before this one may have looked for updates and found one: the Manage tab would glow here.
    monkeypatch.setattr(srv_mod.updater, "UPDATER", srv_mod.updater.Updater())
    d = drives.list_drives()[0]
    lib = Library.create(d["root"], os.path.join(d["root"], drives.LIB_DIR), "Test", d["volume_id"], "drive")
    scan(lib)
    srv_mod.STATE.__init__()
    srv_mod.open_library(d["volume_id"])
    srv = srv_mod.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/"
    srv.shutdown()
    srv.server_close()
    for job in (srv_mod.STATE.warmer, srv_mod.STATE.posters, srv_mod.STATE.looks):
        if job:
            job.stop.set()


@pytest.fixture()
def page(app_url):
    """The app opened with no address after '#', the way the desktop window opens it."""
    with playwright.sync_playwright() as p:
        exe = next((x for x in ("/usr/bin/google-chrome", "/opt/pw-browsers/chromium") if os.path.exists(x)), None)
        try:
            browser = p.chromium.launch(executable_path=exe) if exe and exe.endswith("chrome") else p.chromium.launch()
        except Exception as e:
            if os.environ.get("FAMILYPHOTOS_REQUIRE_UI_TESTS"):
                raise
            pytest.skip(f"no browser: {e}")
        pg = browser.new_page()
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.goto(app_url)
        pg.wait_for_selector(".hero-input")
        pg.errors = errors
        pg.base = app_url
        yield pg
        browser.close()


HEADER_SEARCH = "header.top input[type=search]"


def settle(pg):
    pg.wait_for_load_state("networkidle")
    pg.wait_for_timeout(150)


def on_home(pg) -> bool:
    return pg.locator(".hero-input").count() == 1


def focused_class(pg) -> str:
    return pg.evaluate("document.activeElement && document.activeElement.className || ''")


def css_var(pg, name) -> str:
    return pg.evaluate(f"getComputedStyle(document.documentElement).getPropertyValue('{name}').trim()")


def search_from_home(pg, text="Maine"):
    pg.locator(".hero-input").press_sequentially(text, delay=20)
    pg.wait_for_selector("#chips .total")
    settle(pg)


def test_home_on_start(page):
    assert on_home(page)
    assert "hero-input" in focused_class(page)
    assert not page.locator(HEADER_SEARCH).is_visible()
    assert page.locator("header.top").evaluate("e => e.classList.contains('home')")
    assert page.locator("#tabs button[data-tab=photos]").get_attribute("class") == "on"
    assert not page.errors


def test_typing_on_home_shows_results_in_header_box(page):
    search_from_home(page, "Maine")
    assert not on_home(page)
    top = page.locator(HEADER_SEARCH)
    assert top.is_visible() and top.input_value() == "Maine"
    assert page.evaluate("document.activeElement === document.querySelector('header.top input[type=search]')")
    assert "q=Maine" in page.url
    assert page.locator(".cell").count() >= 1
    # clearing the header box goes back to the home page
    top.fill("")
    page.wait_for_selector(".hero-input")
    settle(page)
    assert on_home(page) and "q=" not in page.url
    assert not page.locator(HEADER_SEARCH).is_visible()
    assert not page.errors


def test_gallery_mode_survives_reload(page):
    page.get_by_role("button", name="See every photo").click()
    page.wait_for_selector(".cell")
    assert "mode=gallery" in page.url
    assert not on_home(page)
    page.reload()
    page.wait_for_selector(".cell")
    assert "mode=gallery" in page.url and not on_home(page)
    assert page.locator("#gtools .seg button.on").inner_text() == "Gallery"
    assert not page.errors


def test_filters_sidebar_toggles_and_is_remembered(page):
    page.get_by_role("button", name="See every photo").click()
    page.wait_for_selector(".cell")
    layout = page.locator(".layout")
    assert "side-closed" in layout.get_attribute("class")  # closed the first time
    assert not page.locator("#side").is_visible()
    page.click("#filters-btn")
    assert "side-closed" not in layout.get_attribute("class")
    page.wait_for_selector("#side .facet")
    assert page.locator("#side").is_visible()
    page.reload()
    page.wait_for_selector(".cell")
    assert "side-closed" not in page.locator(".layout").get_attribute("class")
    assert "on" in page.locator("#filters-btn").get_attribute("class")
    page.click("#filters-btn")
    assert "side-closed" in page.locator(".layout").get_attribute("class")
    page.reload()
    page.wait_for_selector(".cell")
    assert "side-closed" in page.locator(".layout").get_attribute("class")
    assert not page.errors


def test_theme_switch_three_ways_and_persists(page):
    """The look is one switch with three parts: light on the left, Match Windows in the middle, dark on the right."""
    theme = lambda: page.evaluate("document.documentElement.dataset.theme")  # noqa: E731
    assert theme() == "auto"
    order = page.locator("#theme-switch button").evaluate_all("bs => bs.map(b => b.dataset.theme)")
    assert order == ["light", "auto", "dark"]
    assert page.locator("#theme-switch button.on").get_attribute("data-theme") == "auto"
    seen = {}
    for t in ("light", "dark", "auto"):
        page.click(f"#theme-switch button[data-theme={t}]")
        assert theme() == t
        assert page.locator("#theme-switch button.on").get_attribute("data-theme") == t
        seen[t] = css_var(page, "--bg")
    assert seen["light"] != seen["dark"]
    page.click("#theme-switch button[data-theme=dark]")
    page.reload()
    page.wait_for_selector(".hero-input")
    assert theme() == "dark" and css_var(page, "--bg") == seen["dark"]
    assert page.locator("#theme-switch button[data-theme=dark]").get_attribute("aria-checked") == "true"
    assert not page.errors


def test_top_bar_is_photos_and_manage_without_drives(page):
    """Only the looking tabs are in the top bar; the rest open from Manage, and Switch drive is folded away there."""
    tabs = page.locator("#tabs button").evaluate_all("bs => bs.map(b => b.dataset.tab)")
    assert tabs[0] == "photos" and tabs[-1] == "manage" and set(tabs) <= {"photos", "videos", "documents", "manage"}
    assert page.locator("header.top button:has-text('Drives')").count() == 0
    open_manage(page)
    open_tool(page, "drives")
    page.wait_for_selector("#drives")
    assert not page.errors


def test_manage_puts_waiting_work_first(page):
    open_manage(page)
    page.wait_for_selector(".box-card[data-box=clean] .tool-status:has-text('extra photo')")  # the sample drive has duplicates
    open_checklist(page)
    first = page.locator(".steps .step").first
    assert first.get_attribute("data-tool") == "screenshots"  # the quickest one, and it leaves fewer look-alikes
    page.click(".box-page > .back")
    assert page.locator(".box-card").evaluate_all("cs => cs.map(c => c.dataset.box)") == ["checklist", "tasks", "import", "clean", "folders", "people", "share", "settings"]
    assert "extra photo" in page.inner_text(".box-card[data-box=clean]")
    for place in ("events", "people", "archive", "vault"):
        open_tool(page, place)
        page.wait_for_selector("#tabs button.on[data-tab=manage]")
        assert f"#/{place}" in page.url
        page.click(".crumb .back")  # the checklist's pages go back to Manage, the others to their box
        if page.locator(".box-page").count():
            page.click(".box-page > .back")
        page.wait_for_selector(".box-card")
    assert not page.errors


def open_manage(pg):
    pg.click("#tabs button[data-tab=manage]")
    pg.wait_for_selector(".tool-card")
    settle(pg)


def open_people(pg):
    open_manage(pg)
    open_tool(pg, "people")


def test_every_tool_is_in_one_box_and_opens(page, monkeypatch):
    # Updates looks for a release: a real one that came out just now would put its bar over the boxes
    monkeypatch.setenv("FAMILYPHOTOS_UPDATE_URL", "http://127.0.0.1:9/")
    open_manage(page)
    assert "#/manage" in page.url
    page.wait_for_selector(".box-card[data-box=clean] .tool-status:has-text('extra photo')")
    assert page.evaluate("strays()") == []
    tools = page.evaluate("TOOLS.filter((t) => !t.available || t.available()).map((t) => t.key)")
    boxed = page.evaluate("BOXES.flatMap((b) => boxItems(b)).filter((i) => !i.id).map((i) => i.tool || i.place)")
    assert len(boxed) == len(set(boxed)) and set(tools) <= set(boxed)
    for tool in tools:
        if tool in ("drives", "deleted"):  # closes the library, tested on its own; only there when it has something
            continue
        open_tool(page, tool)
        settle(page)
        assert f"tool={tool}" in page.url, tool
        page.wait_for_selector(".manage-tool h2, .manage-tool .guide-title")
        page.wait_for_function("document.querySelector('.tool-body').innerText.trim() !== ''")  # some pages ask the drive first
        page.click("#tabs button[data-tab=manage]")
        page.wait_for_selector(".box-card")
        assert "tool=" not in page.url
        assert not page.errors, (tool, page.errors)


def test_import_asks_what_to_bring_in(page):
    """One Import, at the top and on Manage, then a choice: phone, drive, or names and tags."""
    page.click("header.top .phones-btn")
    rows = page.wait_for_selector(".box-list").eval_on_selector_all(".box-row b", "bs => bs.map(b => b.textContent)")
    assert rows == ["Phone photos", "Drive photos", "Names and tags"]
    page.click(".box-row[data-tool=drive]")
    page.click(".ph-this-drive")  # photos put on this drive by hand: the app only has to look
    page.click(".modal:has-text('Refresh') button:text-is('Cancel')")
    page.click(".back:text-is('Import')")
    page.click(".box-row[data-tool=merge]")
    page.wait_for_selector(".tool-body h2")
    page.go_back()
    page.wait_for_selector(".box-row[data-tool=merge]")  # the browser's Back works too
    assert not page.errors


def test_manage_tool_survives_reload_and_back(page):
    open_manage(page)
    open_tool(page, "dupes")
    page.wait_for_selector("h2:has-text('Duplicates')")
    page.reload()
    page.wait_for_selector("h2:has-text('Duplicates')")
    assert "tool=dupes" in page.url
    page.go_back()
    page.wait_for_selector(".tool-card")
    assert not page.errors


@pytest.mark.parametrize("old, tab, sel", [
    ("dupes", "manage", "h2:has-text('Duplicates')"),
    ("blurry", "manage", "h2:has-text('Blurry')"),
    ("library", "manage", "h2:has-text('Library details')"),
    ("places", "manage", "h2:has-text('Known places')"),
])
def test_old_routes_redirect(page, old, tab, sel):
    page.goto(page.base + f"#/{old}")
    page.wait_for_selector(sel)
    assert "on" in page.locator(f"#tabs button[data-tab={tab}]").get_attribute("class").split()  # "shine on" while an update waits
    assert page.locator("#tabs button[data-tab=dupes], #tabs button[data-tab=places]").count() == 0
    assert f"#/{'people' if old == 'places' else tab}" in page.url  # the address shows where the page lives now
    assert not page.errors


def test_people_places_switch(page):
    open_people(page)
    page.wait_for_selector(".seg.sub")
    page.click(".seg.sub button:has-text('Places')")
    page.wait_for_selector("h2:has-text('Known places')")
    assert "sub=places" in page.url
    assert page.locator(".seg.sub button.on").inner_text() == "Places"
    page.reload()
    page.wait_for_selector("h2:has-text('Known places')")
    page.click(".seg.sub button:has-text('People')")
    page.wait_for_selector("h2:has-text('People')")
    assert "sub=" not in page.url
    page.go_back()
    page.wait_for_selector("h2:has-text('Known places')")
    assert not page.errors


def test_back_forward_home_results_manage(page):
    search_from_home(page, "Maine")
    open_manage(page)
    page.go_back()
    page.wait_for_selector("#chips .total")
    settle(page)
    assert page.locator(HEADER_SEARCH).input_value() == "Maine" and not on_home(page)
    page.go_back()
    page.wait_for_selector(".hero-input")
    settle(page)
    assert on_home(page)
    page.go_forward()
    page.wait_for_selector("#chips .total")
    settle(page)
    assert page.locator(HEADER_SEARCH).input_value() == "Maine"
    page.go_forward()
    page.wait_for_selector(".tool-card")
    assert "#/manage" in page.url
    # the title goes back to the search home from anywhere
    page.click("header.top .title")
    page.wait_for_selector(".hero-input")
    assert on_home(page)
    assert not page.errors


def test_add_a_person_confirms_and_shows_them(page):
    """'Add' on the People tab says it worked, shows the new person, and won't wipe someone already there."""
    open_people(page)
    page.wait_for_selector(".add-person")
    page.get_by_label("Name of the person to add").fill("Robin Testperson")
    page.get_by_label("Birth date of the person to add").fill("1990-05-04")
    page.locator(".add-person button", has_text="Add").click()
    page.wait_for_selector("tr[data-person='Robin Testperson'].just-added")
    page.wait_for_selector("text=Added Robin Testperson.")
    row = page.locator("tr[data-person='Robin Testperson']")
    assert row.locator("input[aria-label^='Birth date']").input_value() == "1990-05-04"
    # the same name again: told it's there, and the birth date is kept
    page.get_by_label("Name of the person to add").fill("robin testperson")
    page.get_by_label("Name of the person to add").press("Enter")
    page.wait_for_selector("text=Robin Testperson is already in the list below.")
    assert page.locator("tr[data-person='Robin Testperson'] input[aria-label^='Birth date']").input_value() == "1990-05-04"
    # nothing typed: says what to do
    page.get_by_label("Name of the person to add").fill("")
    page.locator(".add-person button", has_text="Add").click()
    page.wait_for_selector("text=Type a name first.")
    assert not page.errors


def test_people_tidy_merge_split_delete(page):
    from familyphotos import server as srv_mod

    lib = srv_mod.STATE.lib
    ids = [r[0] for r in lib.conn().execute("SELECT id FROM photos WHERE kind='photo' ORDER BY id LIMIT 3")]
    lib.set_tag(ids[0], "People", "robin", "user")
    lib.set_tag(ids[1], "People", "Robin Sample", "user")
    lib.set_tag(ids[2], "People", "Robin Sample", "user")
    lib.set_tag(ids[0], "People", "Kim and Lee", "user")
    lib.set_tag(ids[0], "People", "Pat Sample", "user")
    lib.conn().commit()
    open_people(page)
    page.wait_for_selector(".tidy")
    # a combined name splits into two people
    page.locator(".tidy button", has_text="Split into Kim, Lee").click()
    page.wait_for_selector("text=Split into Kim, Lee.")
    page.wait_for_selector("tr[data-person='Kim']")
    page.wait_for_selector("tr[data-person='Lee']")
    # first name + full name: merge after a clear confirmation
    page.locator(".tidy button", has_text="Merge into Robin Sample").click()
    page.locator(".modal button", has_text="Merge into Robin Sample").click()
    page.wait_for_selector("text=Merged. robin is now part of Robin Sample.")
    page.wait_for_selector("tr[data-person='robin']", state="detached")
    # renaming onto an existing name asks to merge
    row = page.locator("tr[data-person='Pat Sample']")
    row.locator("td").nth(1).locator("input").fill("Kim")
    row.locator("td").nth(1).locator("input").press("Tab")  # saves by itself on leaving the box
    page.wait_for_selector(".modal h2:has-text('Merge Pat Sample into Kim?')")
    page.locator(".modal button", has_text="Cancel").click()
    assert row.locator("td").nth(1).locator("input").input_value() == "Pat Sample"
    # a name with two people in it is refused
    row.locator("td").nth(1).locator("input").fill("Pat, Kim")
    row.locator("td").nth(1).locator("input").press("Enter")
    page.wait_for_selector("text=looks like 2 people")
    # delete
    page.locator("tr[data-person='Lee'] button", has_text="Delete").click()
    page.locator(".modal button", has_text="Delete Lee").click()
    page.wait_for_selector("text=Deleted Lee.")
    page.wait_for_selector("tr[data-person='Lee']", state="detached")
    assert not page.errors


def test_people_changes_save_by_themselves(page):
    """No Save button: a birth date, nickname or new name is saved on Tab, Enter or clicking away."""
    from familyphotos import server as srv_mod

    lib = srv_mod.STATE.lib
    pid = lib.conn().execute("SELECT id FROM photos WHERE kind='photo' ORDER BY id LIMIT 1").fetchone()[0]
    lib.set_tag(pid, "People", "Casey Sample", "user")
    lib.conn().commit()
    open_people(page)
    row = page.locator("tr[data-person='Casey Sample']")
    row.wait_for()
    assert not row.locator("button", has_text="Save").count()
    row.locator("input[aria-label^='Birth date']").fill("1984-02-03")
    row.locator("input[aria-label^='Birth date']").press("Tab")  # on to the nicknames box, which keeps focus
    row.locator(".save-state", has_text="Saved").wait_for()
    assert page.evaluate("document.activeElement.placeholder") == "Nana, Grandma Jo"
    page.keyboard.type("Cas")
    page.click("h2, .content", position={"x": 5, "y": 5})  # click away
    page.wait_for_function("""() => fetch('/api/people').then(r => r.json()).then(d =>
        d.people.some(p => p.name === 'Casey Sample' && p.aliases === 'Cas' && p.birth_date === '1984-02-03'))""")
    # a new name redraws the list and keeps the person
    row.locator("td").nth(1).locator("input").fill("Casey Example")
    row.locator("td").nth(1).locator("input").press("Enter")
    page.wait_for_selector("tr[data-person='Casey Example']")
    page.wait_for_selector("text=Saved. Casey Sample is now Casey Example.")
    assert not page.errors


def test_errors_can_be_copied_and_diagnostics_shown(page):
    from familyphotos import server as srv_mod

    real = srv_mod.Handler._post

    def broken(self, path, body):
        if path == "/api/people":
            raise RuntimeError("deliberate test failure")
        return real(self, path, body)

    srv_mod.Handler._post = broken
    try:
        page.evaluate("guard(() => api('/api/people', { name: 'X', add: true }))")
        page.wait_for_selector("#toast.on button.copy-details")
        assert "went wrong" in page.locator("#toast").inner_text()  # plain words; the copied details have the rest
        page.click("#toast button.copy-details")
        # copied to the clipboard, or (no clipboard permission) shown ready for Ctrl+C
        page.wait_for_function("""() => /Copied/.test(document.querySelector('#toast').innerText)
            || (document.querySelector('.diag-text') && /deliberate test failure/.test(document.querySelector('.diag-text').value))""")
    finally:
        srv_mod.Handler._post = real
    page.evaluate("document.querySelectorAll('.modal-bg').forEach((m) => m.remove())")
    open_manage(page)
    open_tool(page, "diagnostics")
    page.locator("button", has_text="Show them").click()
    page.wait_for_function("() => /== Background jobs/.test(document.querySelector('pre.diag-text').textContent)")
    assert "RuntimeError: deliberate test failure" in page.locator("pre.diag-text").inner_text()


def test_viewer_preview_already_has_the_full_size(page):
    """The quick 512 px preview is shown at the full photo's size, so the picture doesn't jump bigger when
    the full photo arrives (the sample photos are 800 px wide)."""
    page.goto(page.base + "#/photos?mode=gallery")
    page.wait_for_selector(".cell img")
    page.route("**/media/*", lambda route: None)  # hold the full photo back: only the preview shows
    page.locator(".cell:not(:has(.vid)):has(img)").first.click()
    page.wait_for_selector(".viewer .stage img.sized")
    box = page.evaluate("""() => { const i = document.querySelector('.viewer .stage img');
      return [i.getBoundingClientRect().width, i.getBoundingClientRect().height, i.getAttribute('src')]; }""")
    assert "/thumb/" in box[2]
    assert box[0] > 600 and box[1] > 450  # 800 x 600 in the default 1280 x 720 window, not the 512 px preview's own size
    page.unroute("**/media/*")
    assert not page.errors
